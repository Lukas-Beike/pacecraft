"""Mirror each diary day's totals to the Intervals.icu wellness record (#4867).

The one write the athlete approved for Intervals.icu (2026-12-09), so the AI in
the athlete's client sees intake and training in one place: after a diary
change, the changed day's kcal consumed, carbohydrates, protein and fat (grams)
go to that day's wellness record (``IntervalsClient.put_nutrition_totals``,
exactly those four fields, one endpoint). No single meal and no other wellness
field is ever sent.

The write is idempotent: a PUT replaces the day's four values, so a resend is
harmless. A day whose totals became all zero (its diary emptied) is cleared, all
four fields ``NUTRITION_CLEAR`` (#5175), so no stale totals stay behind; a day
that was never sent and has no totals sends nothing.

The day's link (``remote_links``, entity ``nutrition_day``, local id = ISO day,
remote id = the same day) holds what Intervals.icu holds (``baseline_hash``).
Each diary change, also an undo, marks the day pending inside the diary's own
transaction, so a restart or a failed request never loses it; a save then pushes
after the commit on its own thread. A failure leaves the day pending, and the
five-minute housekeeping tick retries pending days (``RETRY_BATCH`` per tick). A
failing service ends the tick; a day Intervals.icu rejects for good
(``PERMANENT_REJECTIONS``) does not: it stays pending, and the tick sends the
same totals again on the next local day at the earliest (#5175, held in memory,
so a restart or another athlete id allows one more try). A backfill, once per connection, sends the
days with entries or a link of the last ``BACKFILL_DAYS`` days
(``BACKFILL_KEY``; a gap without an API key and athlete id clears it). Nothing is
sent without them. A completed restore marks those days pending again with a
baseline no total matches (``resend_after_restore``, #4876), so the next tick writes the restored diary's totals.

Freshness for the diagnostics (``last_ok_at``): the last time a tick found no
pending day, so a day without diary changes stays fresh; a stuck pending day
stops it, and the production check then fails. Intervals.icu's text never
reaches the logs or the diagnostics: ``COUNTS_KEY`` holds numbers only, failures
by error class.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from backend.canonical.vocabulary import (
    ProviderId,
    RemoteEntityKind,
    RemoteLinkState,
)
from backend.db.remote_links import RemoteLink, RemoteLinkRepository
from backend.db.repositories import KeyValueRepository, NutritionRepository
from backend.errors import AppError, public_error_contract
from backend.providers.intervals import NUTRITION_CLEAR, NUTRITION_WELLNESS_FIELDS
from backend.sync.refresh import PERMANENT_REJECTIONS, sync_job_error_class

INTERVALS: Final = ProviderId.INTERVALS.value
KIND: Final = RemoteEntityKind.NUTRITION_DAY
COUNTS_KEY: Final = "intervals_nutrition_push_counts"
BACKFILL_KEY: Final = "intervals_nutrition_backfill_done"
OK_KEY: Final = "intervals_nutrition_push_ok_at"
BACKFILL_DAYS: Final = 7
# The baseline of a restored day: no totals fingerprint equals it, so the day is
# written once more, also cleared when the restored diary holds nothing.
RESTORED_BASELINE: Final = "restored"
RETRY_BATCH: Final = 5
# The last-ok time is refreshed at most this often, so an idle diary adds one
# small commit an hour, not one per tick.
OK_REFRESH: Final = timedelta(hours=1)
# Outcomes: written, nothing to do, retried later, Intervals.icu not set up.
SENT, UNCHANGED, PENDING, OFF = "sent", "unchanged", "pending", "off"
# Still pending, but rejected for good: only this day waits, not the service.
REJECTED: Final = "rejected"
_LOGGER = logging.getLogger("intervals_coach")
# One push at a time; each reads the day's totals inside the lock, so the last
# push of a day always sends its latest values.
_PUSH_LOCK = threading.Lock()
_ERROR_CLASS: Final = re.compile(r"[a-z][a-z0-9_]{0,39}")
# A draft meal is never pushed until it is confirmed (#4932).
_DAY_SQL: Final = (
    "SELECT meal_date, kcal, carbs_g, protein_g, fat_g FROM nutrition_logs "
    "WHERE meal_date = ? AND planned = 0"
)


def _run_in_background(run: Callable[[], None]) -> None:
    """A save's push on its own thread; server tests replace this so no
    background request or write outlives a test."""
    threading.Thread(target=run, name="intervals-nutrition-push", daemon=True).start()


@dataclass(frozen=True, slots=True)
class DayTotals:
    """What Intervals.icu should hold for one day."""

    kcal: int
    carbs_g: float
    protein_g: float
    fat_g: float

    @staticmethod
    def of(rows: Iterable[Mapping[str, Any]]) -> DayTotals:
        sums = [0.0, 0.0, 0.0, 0.0]
        for row in rows:
            for index, name in enumerate(("kcal", "carbs_g", "protein_g", "fat_g")):
                sums[index] += float(row[name] or 0)
        kcal, carbs, protein, fat = sums
        return DayTotals(round(kcal), round(carbs, 1), round(protein, 1), round(fat, 1))

    @property
    def empty(self) -> bool:
        return not (self.kcal or self.carbs_g or self.protein_g or self.fat_g)

    def fingerprint(self) -> str:
        return f"{self.kcal}|{self.carbs_g}|{self.protein_g}|{self.fat_g}"

    def fields(self) -> dict[str, Any]:
        """The wellness fields of the one allowed write; no totals clear them."""
        if self.empty:
            return dict.fromkeys(sorted(NUTRITION_WELLNESS_FIELDS), NUTRITION_CLEAR)
        return {
            "kcalConsumed": self.kcal,
            "carbohydrates": self.carbs_g,
            "protein": self.protein_g,
            "fatTotal": self.fat_g,
        }


class IntervalsNutritionPush:
    """Bring Intervals.icu's wellness totals of one diary day in line."""

    def __init__(
        self,
        database_manager: Callable[[], Any],
        client: Callable[[], Any],
        configured: Callable[[], bool],
        now: Callable[[], datetime],
        start: Callable[[Callable[[], None]], None] | None = None,
        athlete_id: Callable[[], str] = str,
    ) -> None:
        # The live database: a restore replaces the manager.
        self._database = database_manager
        self._client = client
        self._configured = configured
        self._now = now
        self._start = start or (lambda run: _run_in_background(run))
        self._athlete_id = athlete_id
        # Day -> the attempt (``_attempt``) Intervals.icu last rejected for good.
        self._rejected: dict[str, tuple[str, str, str]] = {}
        self._links = RemoteLinkRepository()
        self._entries = NutritionRepository(lambda: self._now().isoformat())
        self._key_values = KeyValueRepository(lambda: self._now().isoformat())

    def changed(self, db: Any, days: Iterable[str]) -> str | None:
        """Mark the changed days pending inside the diary's own transaction and
        push them once it commits. Returns the save receipt's state
        (``pending``), None when Intervals.icu is not set up."""
        if not self._configured():
            return None
        marked = sorted({str(day) for day in days})
        for day in marked:
            self._mark_pending(db, day)
        self._database().after_commit(lambda: self._start_push(marked))
        return PENDING

    def _mark_pending(self, db: Any, day: str) -> None:
        link = self._links.get(db, KIND, day, INTERVALS)
        self._links.upsert(
            db,
            RemoteLink(
                KIND,
                day,
                INTERVALS,
                RemoteLinkState.PENDING,
                remote_id=link.remote_id if link else None,
                baseline_hash=link.baseline_hash if link else None,
                last_synced_at=link.last_synced_at if link else None,
            ),
        )

    def _start_push(self, days: list[str]) -> None:
        def run() -> None:
            for day in days:
                self.push(day)

        try:
            self._start(run)
        except Exception:  # noqa: BLE001 - the pending marks stay for the next tick
            _LOGGER.warning(
                "Intervals nutrition push not started",
                extra={"event": "intervals_nutrition_push_error"},
            )

    def push(self, day: str, *, retry: bool = False) -> str:
        """Bring Intervals.icu's totals of ``day`` in line with the diary."""
        try:
            if not self._configured():
                return OFF
            with _PUSH_LOCK:
                return self._push(day, retry)
        except Exception as error:  # noqa: BLE001 - a local fault; text never kept
            _LOGGER.warning(
                "Intervals nutrition push stopped",
                extra={
                    "event": "intervals_nutrition_push_error",
                    "context": {"error_type": type(error).__name__},
                },
            )
            return PENDING

    def _totals(self, db: Any, day: str) -> DayTotals:
        return DayTotals.of(db.execute(_DAY_SQL, (day,)).fetchall())

    def _push(self, day: str, retry: bool) -> str:
        with self._database().reader() as db:
            link = self._links.get(db, KIND, day, INTERVALS)
            wanted = self._totals(db, day)
        fingerprint = wanted.fingerprint()
        sent = link.baseline_hash if link is not None else None
        if sent == fingerprint or (sent is None and wanted.empty):
            # Intervals.icu already holds it, or never had a value to clear.
            self._settle(day, fingerprint if sent == fingerprint else None, None)
            return UNCHANGED
        attempt = self._attempt(wanted)
        try:
            self._client().put_nutrition_totals(day, wanted.fields())
        except Exception as error:  # noqa: BLE001 - provider boundary, text never kept
            if self._count_failure(error, retry) not in PERMANENT_REJECTIONS:
                return PENDING
            self._rejected[day] = attempt
            return REJECTED
        self._rejected.pop(day, None)
        self._settle(day, fingerprint, "retried" if retry else "sent")
        return SENT

    def _settle(self, day: str, sent: str | None, count: str | None) -> None:
        """Store the outcome inside one transaction. A day changed during the
        request stays pending: its totals no longer match what was sent."""
        with self._database().unit_of_work() as db:
            if sent is None:
                self._links.delete(db, KIND, day, INTERVALS)
            else:
                matches = self._totals(db, day).fingerprint() == sent
                self._links.upsert(
                    db,
                    RemoteLink(
                        KIND,
                        day,
                        INTERVALS,
                        RemoteLinkState.SYNCED if matches else RemoteLinkState.PENDING,
                        remote_id=day,
                        baseline_hash=sent,
                        last_synced_at=self._now().isoformat(),
                    ),
                )
            if count is not None:
                self._bump(db, count)

    def _counts(self, db: Any) -> dict[str, Any]:
        try:
            counts = json.loads(self._key_values.get(db, COUNTS_KEY) or "{}")
        except TypeError, ValueError:
            return {}
        return counts if isinstance(counts, dict) else {}

    def _bump(self, db: Any, name: str, error_class: str | None = None) -> None:
        counts = self._counts(db)
        if error_class is None:
            counts[name] = int(counts.get(name) or 0) + 1
        else:
            by_class = counts.get(name)
            by_class = by_class if isinstance(by_class, dict) else {}
            by_class[error_class] = int(by_class.get(error_class) or 0) + 1
            counts[name] = by_class
        self._key_values.set(db, COUNTS_KEY, json.dumps(counts, sort_keys=True))

    def _count_failure(self, error: BaseException, retry: bool) -> str:
        """Log and count a failed push; returns its error class."""
        # An upstream answer by its public class (auth, rate limit, unavailable,
        # rejected, not found); anything else by the job error classes.
        error_class = (
            public_error_contract(error)[1]
            if isinstance(error, AppError)
            else sync_job_error_class(error)
        )
        if not _ERROR_CLASS.fullmatch(error_class):
            error_class = "other"
        _LOGGER.warning(
            "Intervals nutrition push failed",
            extra={
                "event": "intervals_nutrition_push_error",
                "context": {"error_class": error_class, "retry": retry},
            },
        )
        with self._database().unit_of_work() as db:
            self._bump(db, "failed", error_class)
        return error_class

    def retry_pending(self) -> int:
        """The housekeeping tick: the backfill, then retry pending days.
        Returns how many days were tried. A tick that ends with no pending day
        refreshes the freshness mark."""
        try:
            if not self._configured():
                self._forget_ok()
                return 0
            self._backfill()
            tried = 0
            for day in self._due_days()[:RETRY_BATCH]:
                tried += 1
                if self.push(day, retry=True) == PENDING:
                    break  # the service is failing: the next tick tries again
            if not self._pending_days():
                self._mark_ok()
            return tried
        except Exception as error:  # noqa: BLE001 - must not stop the housekeeping
            _LOGGER.warning(
                "Intervals nutrition retry stopped",
                extra={
                    "event": "intervals_nutrition_push_error",
                    "context": {"error_type": type(error).__name__},
                },
            )
            return 0

    def _pending_days(self) -> list[str]:
        with self._database().reader() as db:
            return [
                link.local_id
                for link in self._links.list_for_provider(db, INTERVALS, KIND)
                if link.sync_state is RemoteLinkState.PENDING
            ]

    def _attempt(self, totals: DayTotals) -> tuple[str, str, str]:
        """What a rejection holds for: the local date, the totals, the athlete."""
        today = self._now().date().isoformat()
        return today, totals.fingerprint(), self._athlete_id()

    def _due_days(self) -> list[str]:
        """The pending days, without those whose same attempt was rejected."""
        pending = self._pending_days()
        with self._database().reader() as db:
            return [
                day
                for day in pending
                if self._rejected.get(day) != self._attempt(self._totals(db, day))
            ]

    def _backfill(self) -> None:
        """Once per connection: the days of the last days with entries or a link
        (a day emptied meanwhile) go out as pending; a day that already matches
        sends nothing."""
        with self._database().reader() as db:
            if self._key_values.get(db, BACKFILL_KEY):
                return
        with self._database().unit_of_work() as db:
            for day in sorted(self._recent_days(db)):
                self._mark_pending(db, day)
            self._key_values.set(db, BACKFILL_KEY, self._now().date().isoformat())

    def _recent_days(self, db: Any) -> set[str]:
        """The last ``BACKFILL_DAYS`` days with entries or a link."""
        today = self._now().date()
        first = (today - timedelta(days=BACKFILL_DAYS - 1)).isoformat()
        return {
            str(entry["meal_date"])
            for entry in self._entries.list_by_range(db, first, today.isoformat())
        } | {
            link.local_id
            for link in self._links.list_for_provider(db, INTERVALS, KIND)
            if link.local_id >= first
        }

    def days_before_restore(self) -> list[str]:
        """The live database's recent days, read before a restore replaces it: a
        day only the replaced diary holds still needs its totals corrected."""
        try:
            with self._database().reader() as db:
                return sorted(self._recent_days(db))
        except Exception as error:  # noqa: BLE001 - never stops a restore
            _LOGGER.warning(
                "Intervals nutrition days before restore unreadable",
                extra={
                    "event": "intervals_nutrition_push_error",
                    "context": {"error_type": type(error).__name__},
                },
            )
            return []

    def resend_after_restore(self, replaced_days: Iterable[str] = ()) -> None:
        """A restored backup brings older links whose baselines no longer say
        what Intervals.icu holds: mark its recent days and the replaced diary's
        (``days_before_restore``) pending against a baseline nothing matches, so
        the tick resends them. Never raises: the restore is complete."""
        try:
            if not self._configured():
                return  # the backfill of a later connection covers them
            with self._database().unit_of_work() as db:
                for day in sorted(self._recent_days(db) | set(replaced_days)):
                    link = self._links.get(db, KIND, day, INTERVALS)
                    self._links.upsert(
                        db,
                        RemoteLink(
                            KIND,
                            day,
                            INTERVALS,
                            RemoteLinkState.PENDING,
                            remote_id=day,
                            baseline_hash=RESTORED_BASELINE,
                            last_synced_at=link.last_synced_at if link else None,
                        ),
                    )
        except Exception as error:  # noqa: BLE001 - the restore is already done
            _LOGGER.warning(
                "Intervals nutrition resend after restore stopped",
                extra={
                    "event": "intervals_nutrition_push_error",
                    "context": {"error_type": type(error).__name__},
                },
            )

    def _mark_ok(self) -> None:
        now = self._now()
        with self._database().reader() as db:
            last = _instant(self._key_values.get(db, OK_KEY))
        if last is None or now - last >= OK_REFRESH:
            with self._database().unit_of_work() as db:
                self._key_values.set(db, OK_KEY, now.isoformat())

    def _forget_ok(self) -> None:
        """Without a connection there is nothing to be fresh about, and the days
        changed meanwhile were never marked: a new connection backfills again."""
        keys = (OK_KEY, BACKFILL_KEY)
        with self._database().reader() as db:
            held = [key for key in keys if self._key_values.get(db, key) is not None]
        if held:
            with self._database().unit_of_work() as db:
                for key in held:
                    self._key_values.delete(db, key)


def _instant(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def summarize_nutrition_push(db: Any) -> dict[str, Any]:
    """Counts only (#4867): days sent and retried so far, failures by error
    class, and the days now synced and pending."""
    try:
        counts = json.loads(KeyValueRepository(lambda: "").get(db, COUNTS_KEY) or "{}")
    except TypeError, ValueError:
        counts = {}
    if not isinstance(counts, dict):
        counts = {}
    failed = counts.get("failed")
    failed = failed if isinstance(failed, dict) else {}
    links = RemoteLinkRepository().list_for_provider(db, INTERVALS, KIND)
    pending = sum(1 for link in links if link.sync_state is RemoteLinkState.PENDING)
    return {
        "sent": int(counts.get("sent") or 0),
        "retried": int(counts.get("retried") or 0),
        "failed": {
            name: int(count)
            for name, count in failed.items()
            if _ERROR_CLASS.fullmatch(str(name)) and isinstance(count, int)
        },
        "synced_days": len(links) - pending,
        "pending_days": pending,
        "backfill_done": KeyValueRepository(lambda: "").get(db, BACKFILL_KEY)
        is not None,
    }


def last_ok_at(db: Any) -> str | None:
    """When a tick last found nothing pending (the diagnostics' freshness)."""
    return KeyValueRepository(lambda: "").get(db, OK_KEY)
