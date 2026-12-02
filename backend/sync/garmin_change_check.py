"""Light Garmin change check through the Personal API (#2303).

With a Personal API key the automatic Garmin refresh no longer runs every hour.
The daily loop asks this check instead: every 10 minutes by day and every 30
minutes at night (athlete-local time) it reads the newest activity ids and,
until last night is stored, today's sleep entry, and compares them read-only
with the local database. Only a new activity or a newly published night makes
the existing refresh due. A full refresh is still guaranteed once per local
day from noon, for the data only the SDK serves, repeated at most hourly.

An unchanged check queues nothing. By day it also reads today's summary and
Body Battery and writes them only when Garmin changed them; the diagnostics
split those reads and name how fresh today's summary is (#4471). A change that a later
successful refresh still did not store is held back for an hour, so data the
refresh does not keep queues at most an hourly refresh, as before. Throttling
and errors back off in memory; a ``Retry-After`` wait is never undercut. A
rejected key or endpoint makes the refresh due at the backoff pace, so its
failure surfaces and the retry hold can stop the schedule. The cadence state
and the counts live in memory: a restart checks at once.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta
from datetime import time as day_time
from typing import Any

from backend.performance.morning_battery_service import MORNING_SLEEP_WAIT_UNTIL_HOUR
from backend.providers.garmin import fetch_daytime_values
from backend.providers.garmin_fields import wellness_end_minute
from backend.providers.garmin_morning import has_night
from backend.providers.garmin_personal import GarminPersonalClient

NIGHT_START_HOUR = 23
NIGHT_END_HOUR = 5
DAY_CHECK_SECONDS = 10 * 60
NIGHT_CHECK_SECONDS = 30 * 60
# Repeated failures double the cadence up to this factor.
MAX_BACKOFF_FACTOR = 8
# The full refresh of a local day is due from this hour without a change.
DAILY_REFRESH_HOUR = MORNING_SLEEP_WAIT_UNTIL_HOUR
# A change a successful refresh did not store returns after this wait.
HOLD_SECONDS = 60 * 60
# Stored activities compared with the newest page: today and yesterday.
ACTIVITY_DAYS = 2
# Daytime reads in a row that another Garmin read kept from storing, from
# which each one is logged (#4471): 30 minutes by day.
BUSY_STREAK_LOG = 3
# A pass during an active refresh older than this (two 5-minute loop passes)
# no longer counts as one running now (#4507).
REFRESH_PASS_STALE = timedelta(minutes=10)


def check_seconds(local: datetime) -> int:
    """The cadence at this athlete-local time."""
    night = local.hour >= NIGHT_START_HOUR or local.hour < NIGHT_END_HOUR
    return NIGHT_CHECK_SECONDS if night else DAY_CHECK_SECONDS


class GarminChangeCheck:
    """Decide whether the automatic Garmin refresh is due."""

    def __init__(
        self,
        *,
        personal: Callable[[], GarminPersonalClient | None],
        known_activity_ids: Callable[[int], Iterable[str]],
        stored_sleep: Callable[[date], Any],
        last_refresh: Callable[[], datetime | None],
        local_now: Callable[[], datetime],
        logger: logging.Logger,
        monotonic: Callable[[], float] = time.monotonic,
        store_daytime: Callable[[date, dict[str, Any]], list[str] | None] | None = None,
    ) -> None:
        self._store_daytime = store_daytime
        self._personal = personal
        self._known_activity_ids = known_activity_ids
        self._stored_sleep = stored_sleep
        self._last_refresh = last_refresh
        self._local_now = local_now
        self._logger = logger
        self._monotonic = monotonic
        self._lock = threading.Lock()
        self._next_check_at: float | None = None
        self._failures = 0
        # The changes the last due answer named, and when; what a later
        # successful refresh still did not store is held back for an hour, so
        # it cannot make the refresh due every check.
        self._awaiting: tuple[frozenset[str], datetime] | None = None
        self._held: dict[str, float] = {}
        # ``daytime`` counts the stored daytime reads; the others split the
        # rest: unchanged, busy (another Garmin read held the store) and failed
        # (#4471).
        # ``active_refresh_passes`` counts the scheduler passes a running
        # Garmin refresh kept from the check (#4507).
        self.counts = dict.fromkeys(
            ("checks", "changes", "daily", "daytime", "daytime_unchanged",
             "daytime_busy", "daytime_failed", "throttled", "failed",
             "active_refresh_passes"),
            0,
        )  # fmt: skip
        self._busy_streak = 0
        # Athlete-local times of the first and the latest pass of the current
        # run of passes during an active refresh; None once a pass found none
        # (#4507).
        self._refresh_active_since: datetime | None = None
        self._refresh_pass_at: datetime | None = None
        # Athlete-local times of the last stored or unchanged daytime read and
        # of the wellness end it named (#4471).
        self._daytime_read_at: datetime | None = None
        self._wellness_end_at: datetime | None = None
        # The first local time this process saw: the daytime reads run from
        # then on (#4471); taken lazily, so construction reads no clock.
        self._started_at: datetime | None = None
        # Athlete-local times of the last read and the last due answer.
        self._last_check_at: datetime | None = None
        self._last_due_at: datetime | None = None

    def active(self) -> bool:
        """The check replaces the hourly refresh only with a Personal API key."""
        return self._personal() is not None

    def status(self) -> dict[str, Any]:
        """Counts and times for the diagnostics; no provider payload or id.

        Read without the lock, so a slow check never delays the report.
        """
        next_check_at = self._next_check_at
        local = self._local_now()
        self._started_at = self._started_at or local
        try:
            refreshed = self._last_local(local)
        except Exception:  # noqa: BLE001 - a failed marker read keeps the counts
            refreshed = None
        day = check_seconds(local) == DAY_CHECK_SECONDS
        day_start = datetime.combine(
            local.date(), day_time(NIGHT_END_HOUR), tzinfo=local.tzinfo
        )
        read_at = max(
            (t for t in (self._daytime_read_at, refreshed) if t is not None),
            default=None,
        )
        return {
            "active": self.active(),
            # Whether the daytime reads run now and for how many minutes (since
            # 05:00 or the process start), and how fresh today's summary and its
            # wellness end are, in minutes, None before any (#4471).
            "day_cadence": day,
            "day_cadence_minutes": _minutes_today(
                max(day_start, self._started_at), local
            )
            if day
            else None,
            "today_summary_fetched_minutes": _minutes_today(read_at, local),
            "today_wellness_end_lag_minutes": _minutes_today(
                self._wellness_end_at, local
            ),
            "daytime_busy_streak": self._busy_streak,
            # Minutes an active Garmin refresh has kept the check aside, None
            # when the last pass found none (#4507).
            "active_refresh_minutes": self._active_refresh_minutes(local),
            **self.counts,
            "failures": self._failures,
            "held": len(self._held),
            "next_check_seconds": None
            if next_check_at is None
            else max(0, round(next_check_at - self._monotonic())),
            "last_check_at": _iso(self._last_check_at),
            "last_due_at": _iso(self._last_due_at),
        }

    def morning_due(self) -> bool:
        """Whether the daily loop runs the morning reading now.

        Without a key the reading keeps its own polling. With one it waits for
        the night the check found stored, or for noon's final attempt.
        """
        if not self.active():
            return True
        local = self._local_now()
        return local.hour >= MORNING_SLEEP_WAIT_UNTIL_HOUR or has_night(
            self._stored_sleep(local.date()), local.date()
        )

    def refresh_due(self, marker_due: Callable[[], bool]) -> bool:
        """Whether a change or the daily guarantee makes the refresh due.

        ``marker_due`` is the hourly attempt marker: the noon guarantee asks
        it, so a refresh that cannot mark today's success repeats hourly.
        """
        local = self._local_now()
        self._started_at = self._started_at or local
        self._refresh_active_since = None
        today = local.date()
        if (
            local.hour >= DAILY_REFRESH_HOUR
            and not self._refreshed_today(local)
            and marker_due()
        ):
            self.counts["daily"] += 1
            self._last_due_at = local
            return True
        with self._lock:
            now = self._monotonic()
            if self._next_check_at is not None and now < self._next_check_at:
                return False
            delay: float = check_seconds(local)
            # Local reads stay outside the remote error handling, so a
            # maintenance or busy database is never counted as a Garmin failure.
            stored_night = has_night(self._stored_sleep(today), today)
            self.counts["checks"] += 1
            self._last_check_at = local
            try:
                newest, night = self._read(today, stored_night=stored_night)
            except Exception as error:  # noqa: BLE001 - a failed check must not stop the loop
                self._next_check_at = now + self._failed(delay, error)
                # A rejected key or endpoint queues the refresh at the backoff
                # pace, so its error shows and the retry hold can apply.
                return getattr(error, "status", None) in {401, 403}
            self._next_check_at = now + delay
            changes = set(newest) - set(self._known_activity_ids(ACTIVITY_DAYS))
            if night:
                changes.add(f"night:{today.isoformat()}")
            changes = self._settle(changes, now)
            if not changes:
                return self._refresh_daytime(local, now)
            self._failures = 0
            self._awaiting = (frozenset(changes), local)
            self.counts["changes"] += 1
            self._last_due_at = local
            self._log(
                "garmin_change_found",
                activities=sum(not key.startswith("night:") for key in changes),
                nights=sum(key.startswith("night:") for key in changes),
            )
            return True

    def during_refresh(self) -> None:
        """A Garmin refresh job is active: today's daytime values keep their cadence.

        The scheduler asks no change while a refresh runs, so the day's summary
        and steps would wait for its end (#4507). This pass reads them at the
        check's cadence and queues nothing; the store only tries Garmin's lock,
        so a held one counts as busy and never delays the refresh.
        """
        local = self._local_now()
        self._started_at = self._started_at or local
        with self._lock:
            self.counts["active_refresh_passes"] += 1
            # A run whose last pass went stale is over: a later refresh starts
            # its own minutes (Gitar on #4508).
            if self._active_refresh_minutes(local) is None:
                self._refresh_active_since = local
            self._refresh_pass_at = local
            now = self._monotonic()
            if self._next_check_at is not None and now < self._next_check_at:
                return
            self._next_check_at = now + check_seconds(local)
            self._refresh_daytime(local, now)

    def _active_refresh_minutes(self, local: datetime) -> int | None:
        """Minutes the current refresh has kept the check aside; None when no
        pass saw one for over two loop passes, so a pass that never came back
        (a hold or a block after the refresh) does not count on (#4507)."""
        since, latest = self._refresh_active_since, self._refresh_pass_at
        if since is None or latest is None or local - latest > REFRESH_PASS_STALE:
            return None
        return max(0, round((local - since).total_seconds() / 60))

    def _last_local(self, local: datetime) -> datetime | None:
        """The last successful refresh in the athlete's zone."""
        last = self._last_refresh()
        if last is None:
            return None
        if last.tzinfo is None:
            return last.replace(tzinfo=local.tzinfo)
        return last.astimezone(local.tzinfo)

    def _refreshed_today(self, local: datetime) -> bool:
        last = self._last_local(local)
        return last is not None and last.date() == local.date()

    def _read(self, today: date, *, stored_night: bool) -> tuple[list[str], bool]:
        """The newest activity ids and whether Garmin has a night we lack."""
        client = self._personal()
        if client is None:
            return [], False
        newest = client.newest_activity_ids(
            (today - timedelta(days=1)).isoformat(), today.isoformat()
        )
        day = today.isoformat()
        night = not stored_night and has_night(client.get_sleep_daily(day, day), today)
        return newest, night

    def _refresh_daytime(self, local: datetime, now: float) -> bool:
        """By day, store today's summary and Body Battery where Garmin changed them.

        A change makes the full refresh due, which reads them too; at night
        they barely move, so only the day cadence reads them. The backoff
        resets only once this read succeeded too, and a rejected key or
        endpoint makes the refresh due as for the change markers.
        """
        client = self._personal()
        if (
            self._store_daytime is None
            or client is None
            or check_seconds(local) != DAY_CHECK_SECONDS
        ):
            self._failures = 0
            # A busy streak of the evening does not carry into the night.
            self._busy_streak = 0
            return False
        try:
            values = fetch_daytime_values(client, local.date())
        except Exception as error:  # noqa: BLE001 - a failed read must not stop the loop
            self.counts["daytime_failed"] += 1
            self._next_check_at = now + self._failed(DAY_CHECK_SECONDS, error)
            return getattr(error, "status", None) in {401, 403}
        self._failures = 0
        stored = self._store_daytime(local.date(), values)
        if stored is None:
            # Another Garmin read held the store: repeated, it shows (#4471).
            self.counts["daytime_busy"] += 1
            self._busy_streak += 1
            if self._busy_streak >= BUSY_STREAK_LOG:
                self._log("garmin_daytime_busy", streak=self._busy_streak)
            return False
        self._busy_streak = 0
        self._daytime_read_at = local
        self._wellness_end_at = _wellness_end(values, local)
        if stored:
            self.counts["daytime"] += 1
            self._log("garmin_daytime_stored", sections=len(stored))
        else:
            self.counts["daytime_unchanged"] += 1
        return False

    def _settle(self, changes: set[str], now: float) -> set[str]:
        """Hold back for an hour what a successful refresh since its trigger left out.

        A partial refresh may miss a read, so the change comes back hourly, the
        pace of the schedule it replaces, instead of every check.
        """
        if self._awaiting is not None:
            keys, since = self._awaiting
            last = self._last_local(since)
            if last is not None and last > since:
                self._held.update(dict.fromkeys(keys & changes, now))
                self._awaiting = None
        self._held = {
            key: held_at
            for key, held_at in self._held.items()
            if key in changes and now - held_at < HOLD_SECONDS
        }
        return changes - set(self._held)

    def _failed(self, delay: float, error: Exception) -> float:
        self._failures += 1
        factor = min(2**self._failures, MAX_BACKOFF_FACTOR)
        delay *= factor
        retry_after = getattr(error, "retry_after", None)
        if getattr(error, "status", None) == 429:
            self.counts["throttled"] += 1
            if isinstance(retry_after, (int, float)):
                # Garmin named a wait: never check earlier.
                delay = max(delay, float(retry_after))
        else:
            self.counts["failed"] += 1
        self._log(
            "garmin_change_check_failed",
            error_class=type(error).__name__,
            next_check_seconds=round(delay),
        )
        return delay

    def _log(self, event: str, **context: Any) -> None:
        """Log counts only; no provider payload or id leaves the check."""
        self._logger.info(
            "Garmin change check",
            extra={"event": event, "context": {**context, **self.counts}},
        )


def _wellness_end(values: dict[str, Any], local: datetime) -> datetime | None:
    """The local time today's summary says its wellness data ends, if any."""
    day = local.date()
    for row in values.get("daily_stats") or []:
        if local.tzinfo is not None and isinstance(row, dict):
            minute = wellness_end_minute(row, day, local.tzinfo)
            if minute is not None:
                midnight = datetime.combine(day, day_time(), tzinfo=local.tzinfo)
                return midnight + timedelta(minutes=minute)
    return None


def _minutes_today(value: datetime | None, local: datetime) -> int | None:
    """Whole minutes from ``value`` to ``local`` when both are today, else None."""
    if value is None or value.date() != local.date():
        return None
    return max(0, round((local - value).total_seconds() / 60))


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat(timespec="seconds")
