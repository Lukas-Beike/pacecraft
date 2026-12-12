"""The training days the energy model and the macro ranges plan with (#4866).

Planned sessions come read-only from the athlete's Intervals.icu calendar
(athlete decision F2): the events of the local days today to today + 8, read
with the GET-only ``IntervalsClient`` and mapped by
``backend.providers.intervals_calendar``: workouts become planned units, A/B/C
races competition days, every other event is left out. Event text is untrusted
data: only the name is kept, as plain text, never followed.

The mapped window is kept in kv (``intervals_calendar_window``) with its fetch
time. Requests read that copy only; a read starts one background refresh (under
the maintenance gate) when the last attempt is 15 minutes old or older than the
last Garmin refresh. A failed refresh keeps the last good copy, marked
``stale``, and waits as long as a good one. A good refresh keeps the kept
workouts and races of the current week's earlier days (Monday to yesterday).
Without an Intervals.icu API key and athlete id the window is empty.

The rules (athlete decision F4): a long run is a run of at least 90 minutes,
planned or done; a key session is a planned workout of at least 85 %
intensity or a long run; a hard day has such a workout, a completed activity
with at least 10 minutes in heart-rate zones 4 and 5, or a long run.
"""

from __future__ import annotations

import json
import logging
import math
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

from backend.canonical.vocabulary import Sport
from backend.db.key_value import KeyValueService
from backend.providers.intervals_calendar import map_events

KV_KEY: Final = "intervals_calendar_window"
WINDOW_DAYS: Final = 8
REFRESH_AFTER: Final = timedelta(minutes=15)
HARD_INTENSITY_PCT: Final = 85.0
LONG_RUN_S: Final = 90 * 60
HARD_ZONE_S: Final = 10 * 60
EMPTY: Final[Mapping[str, Any]] = {"workouts": [], "races": []}
_LOGGER = logging.getLogger("intervals_coach")


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _instant(value: Any) -> datetime | None:
    """An aware ISO time; a naive one is UTC, anything else None."""
    try:
        moment = datetime.fromisoformat(str(value or ""))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def is_long_run(sport: Any, duration_s: Any) -> bool:
    duration = _number(duration_s)
    return sport == Sport.RUN.value and duration is not None and duration >= LONG_RUN_S


def is_key_workout(workout: Mapping[str, Any]) -> bool:
    """A planned workout of at least 85 % intensity, or a long run."""
    intensity = _number(workout.get("intensity"))
    return (intensity is not None and intensity >= HARD_INTENSITY_PCT) or is_long_run(
        workout.get("sport"), workout.get("duration_s")
    )


def is_hard_activity(session: Mapping[str, Any]) -> bool:
    """A completed activity with at least 10 minutes in heart-rate zones 4 and
    5, or a long run (its moving, else elapsed time)."""
    high = _number(session.get("high_zone_s"))
    duration = _number(session.get("moving_duration_s")) or _number(
        session.get("elapsed_duration_s")
    )
    return (high is not None and high >= HARD_ZONE_S) or is_long_run(
        session.get("sport"), duration
    )


def _in_days(rows: Sequence[Mapping[str, Any]], start: date, end: date) -> list[Any]:
    return [row for row in rows if start.isoformat() <= row["date"] <= end.isoformat()]


def day_workouts(window: Mapping[str, Any], day: date) -> list[Any]:
    """The day's planned workouts as the window keeps them (#4932)."""
    return _in_days(window["workouts"], day, day)


def planned(window: Mapping[str, Any], day: date) -> list[dict[str, Any]]:
    """The day's planned workouts as ``sport`` and ``duration_s``."""
    return [
        {"sport": row["sport"], "duration_s": row["duration_s"]}
        for row in _in_days(window["workouts"], day, day)
    ]


def key_units(window: Mapping[str, Any], start: date, end: date) -> list[Any]:
    """The key sessions of the days ``start`` to ``end``, the longest first."""
    keys = [
        row for row in _in_days(window["workouts"], start, end) if is_key_workout(row)
    ]
    return sorted(keys, key=lambda row: row["duration_s"] or 0.0, reverse=True)


def competition_days(window: Mapping[str, Any], start: date, end: date) -> list[date]:
    return [
        date.fromisoformat(row["date"]) for row in _in_days(window["races"], start, end)
    ]


def a_race_days(window: Mapping[str, Any], start: date, end: date) -> list[date]:
    """The A race days from ``start`` to ``end``: the window's and the past
    ones it kept, so their loading water stays out of the weight line after
    the race left the window (#4913)."""
    kept = [
        day
        for text in window.get("past_a_races") or []
        if start <= (day := date.fromisoformat(text)) <= end
    ]
    return sorted(
        {
            *kept,
            *(
                date.fromisoformat(row["date"])
                for row in _in_days(window["races"], start, end)
                if row["priority"] == "A"
            ),
        }
    )


# The past A race days are kept as long as the longest energy read reaches back
# (12 months, 90 days of weigh-in lookback and the race's 3 water days).
PAST_RACES_KEPT: Final = timedelta(days=365 + 90 + 3)


def _past_a_races(earlier: Mapping[str, Any], today: date) -> list[str]:
    """The A race days before today the last window held or kept."""
    oldest = (today - PAST_RACES_KEPT).isoformat()
    seen = {
        str(text) for text in earlier.get("past_a_races") or [] if isinstance(text, str)
    }
    seen.update(
        str(row.get("date"))
        for row in earlier.get("races") or []
        if isinstance(row, dict)
        and row.get("priority") == "A"
        and str(row.get("date")) < today.isoformat()
    )
    return sorted(day for day in seen if day >= oldest)


def next_race(window: Mapping[str, Any], day: date) -> tuple[date, str] | None:
    """The day and name of the next A race from ``day`` on, inside the window."""
    races = [
        (date.fromisoformat(row["date"]), row["name"])
        for row in window["races"]
        if row["priority"] == "A" and row["date"] >= day.isoformat()
    ]
    return min(races, default=None)


def training_day(
    window: Mapping[str, Any], sessions: Sequence[Mapping[str, Any]], day: date
) -> list[dict[str, Any]]:
    """The day's training for the macro ranges: its completed activities
    (``sessions``, the Garmin activity list's) and its planned workouts of a
    sport no completed activity has, each as ``date``, ``duration_s`` and
    ``hard``. A strength session counts its elapsed time (#2317), every other
    its moving time."""
    iso = day.isoformat()
    done = [
        {
            "date": iso,
            "duration_s": _number(
                session.get("elapsed_duration_s")
                if session.get("sport") == Sport.STRENGTH.value
                else session.get("moving_duration_s")
            )
            or _number(session.get("elapsed_duration_s")),
            "hard": is_hard_activity(session),
        }
        for session in sessions
    ]
    sports = {session.get("sport") for session in sessions}
    return done + [
        {"date": iso, "duration_s": row["duration_s"], "hard": is_key_workout(row)}
        for row in _in_days(window["workouts"], day, day)
        if row["sport"] not in sports
    ]


class IntervalsCalendar:
    """The cached, read-only Intervals.icu calendar window."""

    def __init__(
        self,
        *,
        configured: Callable[[], bool],
        fetch: Callable[[str, str], object],
        key_values: KeyValueService,
        today: Callable[[], date],
        maintenance: Callable[[], Any],
        garmin_synced_at: Callable[[], str | None] = lambda: None,
        utc_now: Callable[[], datetime] = lambda: datetime.now(UTC),
        thread_factory: Callable[..., threading.Thread] = threading.Thread,
    ) -> None:
        self._configured = configured
        self._fetch = fetch
        self._key_values = key_values
        self._today = today
        self._maintenance = maintenance
        self._garmin_synced_at = garmin_synced_at
        self._utc_now = utc_now
        self._thread_factory = thread_factory
        self._lock = threading.Lock()
        self._running = False

    def window(self) -> Mapping[str, Any]:
        """The kept window, empty without one; never waits for the network."""
        if not self._configured():
            return EMPTY
        kept = self._kept()
        if self._due(kept):
            self.refresh_soon()
        return kept or EMPTY

    def refresh_soon(self) -> None:
        """Start one background refresh unless one runs."""
        with self._lock:
            if self._running:
                return
            self._running = True
        try:
            self._thread_factory(
                target=self._background, name="intervals-calendar", daemon=True
            ).start()
        except RuntimeError:
            with self._lock:
                self._running = False

    def _background(self) -> None:
        try:
            with self._maintenance().operation():
                self.refresh()
        except Exception as error:  # noqa: BLE001 - a background run never raises
            _LOGGER.warning(
                "Intervals.icu calendar refresh skipped",
                extra={
                    "event": "intervals_calendar_skipped",
                    "context": {"error": type(error).__name__},
                },
            )
        finally:
            with self._lock:
                self._running = False

    def refresh(self) -> Mapping[str, Any]:
        """Read the window now; on failure keep the last good copy as stale."""
        if not self._configured():
            return EMPTY
        today = self._today()
        end = today + timedelta(days=WINDOW_DAYS)
        attempted = self._utc_now().isoformat()
        try:
            events = self._fetch(today.isoformat(), end.isoformat())
        except Exception as error:  # noqa: BLE001 - any failure keeps the last copy
            _LOGGER.warning(
                "Intervals.icu calendar read failed",
                extra={
                    "event": "intervals_calendar_failed",
                    "context": {"error": type(error).__name__},
                },
            )
            kept = dict(self._kept() or {**EMPTY, "start": None})
            kept.update(stale=True, attempted_at=attempted)
            self._store(kept)
            return kept
        mapped = map_events(events, today, end)
        # The read starts today; the week's earlier days keep their sessions and
        # races so their protection and the week's total hold all week.
        monday = (today - timedelta(days=today.weekday())).isoformat()
        earlier = dict(self._kept() or EMPTY)
        window = {
            **{
                name: [
                    row
                    for row in earlier.get(name) or []
                    if isinstance(row, dict)
                    and monday <= str(row.get("date")) < today.isoformat()
                ]
                + mapped[name]
                for name in ("workouts", "races")
            },
            "past_a_races": _past_a_races(earlier, today),
            "start": today.isoformat(),
            "end": end.isoformat(),
            "fetched_at": attempted,
            "attempted_at": attempted,
            "stale": False,
        }
        self._store(window)
        return window

    def _due(self, kept: Mapping[str, Any] | None) -> bool:
        """No copy yet, the last attempt 15 minutes ago, or a Garmin refresh
        since; a failed attempt waits as long as a good one."""
        attempted = _instant(None if kept is None else kept.get("attempted_at"))
        if attempted is None:
            return True
        garmin = _instant(self._garmin_synced_at())
        return self._utc_now() - attempted >= REFRESH_AFTER or (
            garmin is not None and garmin > attempted
        )

    def _kept(self) -> dict[str, Any] | None:
        try:
            value = json.loads(self._key_values.get(KV_KEY) or "null")
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def _store(self, window: Mapping[str, Any]) -> None:
        self._key_values.set(KV_KEY, json.dumps(window, ensure_ascii=False))
