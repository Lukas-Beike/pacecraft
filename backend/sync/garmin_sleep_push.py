"""Garmin's sleep times follow the planned bedtime and the sleep target (#4802).

A named write the athlete approved (2026-12-07): with a planned bedtime in the
profile ("Geplante Schlafenszeit"), Garmin's user-settings sleep times become
that bedtime and the bedtime plus the sleep target ("Aufstehen (berechnet)"), in
seconds after midnight. A profile change of either writes them; clearing the
bedtime or the target in the form writes nothing and Garmin keeps its times.
Never the recorded nights (the SDK's ``set_sleep_window``/``create_sleep_window``).

Only keys Garmin's answer already holds change: ``userSleep.sleepTime`` and
``wakeTime``, and a per-day ``userSleepWindows`` entry only where its times equal
the previous ``userSleep`` times or the times the app last sent; a day the
athlete set differently in Garmin (a weekend, say) stays, and ``push_state``
names how many stayed (orchestrator, 2026-12-07). Without ``userSleep`` nothing
is written (``unsupported``) and nothing waits.

The link (``remote_links``, entity ``sleep_schedule``, local id ``profile``)
holds the times Garmin has from the app (``remote_id``/``baseline_hash``,
``bed|wake``) and Garmin's own times from before the app's first write
(``remote_external_id``). An undo that leaves no bedtime puts those back, in
``userSleep`` and in the day windows that still hold the app's times. The PUT is
idempotent, so a lost answer is resent safely. With an SDK login set up, a
profile change marks the link pending inside its transaction; a save pushes after
the commit on its own thread, an undo waits for the next Garmin refresh (as
#3640). Pushes run one at a time with the other #4802 writes; a failure or
Garmin's rate-limit pause leaves the link pending for the next refresh. Garmin's
text never reaches the logs or diagnostics; ``COUNTS_KEY`` holds numbers only.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from backend.athlete.profile import PLANNED_BEDTIME_FIELD, planned_wake_time
from backend.canonical.vocabulary import ProviderId, RemoteEntityKind, RemoteLinkState
from backend.db.remote_links import RemoteLink, RemoteLinkRepository
from backend.db.repositories import KeyValueRepository
from backend.sync.garmin_nutrition_push import (
    GARMIN_WRITE_LOCK,
    record_write,
    write_paused,
)

GARMIN: Final = ProviderId.GARMIN.value
KIND: Final = RemoteEntityKind.SLEEP_SCHEDULE
LOCAL_ID: Final = "profile"
CAPABILITY_SOURCE: Final = "sleep_push"
COUNTS_KEY: Final = "garmin_sleep_push_counts"
# Set once the first refresh that can write took over a bedtime saved before.
FIRST_PUSH_KEY: Final = "garmin_sleep_first_push"
SENT, RESTORED, UNCHANGED, PENDING, UNSUPPORTED, RUNNING = (
    "sent",
    "restored",
    "unchanged",
    "pending",
    "unsupported",
    "running",
)
_START: Final = "startSleepTimeSecondsFromMidnight"
_END: Final = "endSleepTimeSecondsFromMidnight"
_LOCK_WAIT_S: Final = 60.0
_LOGGER = logging.getLogger("intervals_coach")
# The receipt line's state: running now, how the last push ended, and the days
# the last write kept.
_STATE: dict[str, Any] = {"running": 0, "outcome": None, "kept_days": 0}
_STATE_LOCK = threading.Lock()


def wanted_times(profile: Mapping[str, Any]) -> str | None:
    """``bed|wake`` in seconds after midnight, or None without both values."""
    wake = planned_wake_time(profile)
    bed = str(profile.get(PLANNED_BEDTIME_FIELD) or "")
    if wake is None or not bed:
        return None
    return f"{_seconds(bed)}|{_seconds(wake)}"


def _seconds(clock: str) -> int:
    hours, minutes = clock.split(":")
    return int(hours) * 3600 + int(minutes) * 60


def _pair(times: str) -> tuple[int, int]:
    bed, wake = times.split("|")
    return int(bed), int(wake)


@dataclass(frozen=True, slots=True)
class _Written:
    """One write's answer: its outcome, the days kept, Garmin's times before it."""

    outcome: str
    kept: int = 0
    before: str | None = None


class GarminSleepPushService:
    """Write Garmin's sleep times from the planned bedtime and sleep target."""

    def __init__(
        self,
        database_manager: Any,
        sdk_session: Callable[[], AbstractContextManager[Any]],
        sync_state: Any,
        write_ready: Callable[[], bool],
        now: Callable[[], datetime],
        profile: Callable[[Any], Mapping[str, Any]],
        start: Callable[[Callable[[], None]], None] | None = None,
        login_configured: Callable[[Any], bool] = lambda _db: True,
    ) -> None:
        self._database_manager = database_manager
        self._sdk_session = sdk_session
        self._sync_state = sync_state
        self._write_ready = write_ready
        self._now = now
        # The stored profile, read in the given transaction.
        self._profile = profile
        self._login_configured = login_configured
        self._start = start or (
            lambda run: threading.Thread(
                target=run, name="garmin-sleep-push", daemon=True
            ).start()
        )
        self._links = RemoteLinkRepository()
        self._key_values = KeyValueRepository(lambda: self._now().isoformat())

    def changed(
        self,
        db: Any,
        before: Mapping[str, Any],
        after: Mapping[str, Any],
        push: bool = True,
    ) -> str | None:
        """Mark a profile change of the sleep times pending in its transaction.

        Returns the save receipt's Garmin state: ``running`` when a save pushes,
        ``pending`` for an undo, None when nothing goes to Garmin.
        """
        if not self._login_configured(db):
            return None
        target = wanted_times(after)
        link = self._links.get(db, KIND, LOCAL_ID, GARMIN)
        if not _needs_push(link, target, wanted_times(before), push):
            return None
        # A save with a login set up needs no later take-over of the bedtime.
        self._key_values.set(db, FIRST_PUSH_KEY, self._now().isoformat())
        self._links.upsert(
            db,
            RemoteLink(
                KIND,
                LOCAL_ID,
                GARMIN,
                RemoteLinkState.PENDING,
                remote_id=link.remote_id if link else None,
                remote_external_id=link.remote_external_id if link else None,
                baseline_hash=link.baseline_hash if link else None,
            ),
        )
        if not push:
            return PENDING
        self._database_manager.after_commit(self._start_push)
        return RUNNING

    def _start_push(self) -> None:
        with _STATE_LOCK:
            _STATE["running"] += 1

        def run() -> None:
            written = _Written(PENDING)
            try:
                written = self.push()
            finally:
                with _STATE_LOCK:
                    _STATE["running"] -= 1
                    _STATE["outcome"] = written.outcome
                    if written.outcome == SENT:
                        _STATE["kept_days"] = written.kept

        try:
            self._start(run)
        except Exception:  # noqa: BLE001 - the pending link stays for the next refresh
            with _STATE_LOCK:
                _STATE["running"] -= 1
            _LOGGER.warning(
                "Garmin sleep push not started",
                extra={"event": "garmin_sleep_push_error"},
            )

    def push(self, *, retry: bool = False) -> _Written:
        """Bring Garmin's sleep times in line with the profile."""
        try:
            if not self._write_ready():
                return _Written(PENDING)
            if not GARMIN_WRITE_LOCK.acquire(timeout=_LOCK_WAIT_S):
                return _Written(PENDING)
            try:
                return self._push(retry)
            finally:
                GARMIN_WRITE_LOCK.release()
        except Exception as error:  # noqa: BLE001 - a local fault; text never kept
            _LOGGER.warning(
                "Garmin sleep push stopped",
                extra={"event": "garmin_sleep_push_error", "context": {"error_type": type(error).__name__}},
            )  # fmt: skip
            return _Written(PENDING)

    def retry_pending(self) -> int:
        """After a Garmin refresh: retry a pending link; returns 1 when tried."""
        try:
            if not self._write_ready() or self._paused():
                return 0
            with self._database_manager.unit_of_work() as db:
                link = self._first_link(db) or self._links.get(
                    db, KIND, LOCAL_ID, GARMIN
                )
            if link is None or link.sync_state is not RemoteLinkState.PENDING:
                return 0
            self.push(retry=True)
            return 1
        except Exception as error:  # noqa: BLE001 - must not fail the refresh job
            _LOGGER.warning(
                "Garmin sleep retry stopped",
                extra={"event": "garmin_sleep_push_error", "context": {"error_type": type(error).__name__}},
            )  # fmt: skip
            return 0

    def _first_link(self, db: Any) -> RemoteLink | None:
        """Once: a bedtime saved before the Garmin login was set up goes to
        Garmin with the first refresh that can write (Gitar)."""
        if self._key_values.get(db, FIRST_PUSH_KEY) or self._links.get(
            db, KIND, LOCAL_ID, GARMIN
        ):
            return None
        if wanted_times(self._profile(db)) is None:
            return None
        self._key_values.set(db, FIRST_PUSH_KEY, self._now().isoformat())
        link = RemoteLink(KIND, LOCAL_ID, GARMIN, RemoteLinkState.PENDING)
        self._links.upsert(db, link)
        return link

    def _push(self, retry: bool) -> _Written:
        with self._database_manager.reader() as db:
            link = self._links.get(db, KIND, LOCAL_ID, GARMIN)
            target = wanted_times(self._profile(db))
        if link is None:
            return _Written(UNCHANGED)
        # Without times, an undo puts back what Garmin had before the app.
        goal = target or (link.remote_external_id if link.baseline_hash else None)
        settled = link.sync_state is RemoteLinkState.SYNCED
        if goal is None or (settled and link.baseline_hash == goal):
            self._settle(link, None, _Written(UNCHANGED), retry)
            return _Written(UNCHANGED)
        if self._paused():
            return _Written(PENDING)  # no write tried: no failure; the refresh retries
        try:
            with self._sdk_session() as sdk:
                written = _apply(sdk, goal, link.baseline_hash)
        except Exception as error:  # noqa: BLE001 - provider boundary, text never kept
            self._record(error)
            self._count("failed", retry)
            return _Written(PENDING)
        self._record(None)
        if target is None and written.outcome == SENT:
            written = _Written(RESTORED, written.kept, written.before)
        self._settle(link, goal, written, retry)
        return written

    def _settle(
        self, link: RemoteLink, sent: str | None, written: _Written, retry: bool
    ) -> None:
        """Store what Garmin holds now; a profile changed during the push stays
        pending, and a restored or never-written Garmin needs no link."""
        with self._database_manager.unit_of_work() as db:
            current = wanted_times(self._profile(db))
            held = _held_after(link, sent, written, current)
            # Garmin without sleep times waits for nothing (review).
            unsupported = written.outcome == UNSUPPORTED
            if held is None and (current is None or unsupported):
                self._links.delete(db, KIND, LOCAL_ID, GARMIN)
            else:
                waiting = held is None or (
                    not unsupported and current is not None and current != held
                )
                self._links.upsert(
                    db,
                    RemoteLink(
                        KIND,
                        LOCAL_ID,
                        GARMIN,
                        RemoteLinkState.PENDING if waiting else RemoteLinkState.SYNCED,
                        remote_id=held,
                        remote_external_id=link.remote_external_id or written.before,
                        baseline_hash=held,
                        last_synced_at=None if waiting else self._now().isoformat(),
                    ),
                )
            self._bump(db, written.outcome, retry)

    def _count(self, outcome: str, retry: bool) -> None:
        with self._database_manager.unit_of_work() as db:
            self._bump(db, outcome, retry)

    def _bump(self, db: Any, outcome: str, retry: bool) -> None:
        counts = _counts(self._key_values, db)
        for name in (outcome, *(["retried"] if retry else [])):
            counts[name] = int(counts.get(name) or 0) + 1
        self._key_values.set(db, COUNTS_KEY, json.dumps(counts, sort_keys=True))

    def _paused(self) -> bool:
        return write_paused(self._sync_state, self._now(), CAPABILITY_SOURCE)

    def _record(self, error: BaseException | None) -> None:
        record_write(self._sync_state, CAPABILITY_SOURCE, error, "sleep")


def _held_after(
    link: RemoteLink, sent: str | None, written: _Written, current: str | None
) -> str | None:
    """The app's times Garmin holds after a push: the ones just sent, else the
    linked ones; none once Garmin's own times are back and none are wanted."""
    if written.outcome in (SENT, RESTORED):
        held = sent
    else:
        held = link.baseline_hash
    if written.outcome == RESTORED and current is None:
        return None
    return held


def _needs_push(
    link: RemoteLink | None, target: str | None, before: str | None, push: bool
) -> bool:
    """Whether a profile change goes to Garmin: new times it lacks, or an undo
    that leaves no times while Garmin holds the app's."""
    if target is None:
        return (
            not push
            and link is not None
            and bool(link.baseline_hash and link.remote_external_id)
        )
    if link is None:
        return target != before
    return not (
        link.sync_state is RemoteLinkState.SYNCED and link.baseline_hash == target
    )


def _apply(sdk: Any, target: str, last_sent: str | None) -> _Written:
    """Write ``target`` into Garmin's sleep times."""
    settings = sdk.get_user_profile()
    sleep = settings.get("userSleep") if isinstance(settings, Mapping) else None
    if not isinstance(sleep, Mapping) or not {"sleepTime", "wakeTime"} <= set(sleep):
        return _Written(UNSUPPORTED)
    bed, wake = _pair(target)
    before = (sleep.get("sleepTime"), sleep.get("wakeTime"))
    previous: set[tuple[Any, Any]] = {before}
    if last_sent:
        previous.add(_pair(last_sent))
    changes: dict[str, Any] = {
        "userSleep": {
            **sleep,
            "sleepTime": bed,
            "wakeTime": wake,
            "defaultSleepTime": False,
            "defaultWakeTime": False,
        }
    }
    windows, kept = _windows(settings.get("userSleepWindows"), previous, bed, wake)
    if windows is not None:
        changes["userSleepWindows"] = windows
    sdk.update_user_settings(changes)
    return _Written(SENT, kept, f"{before[0]}|{before[1]}")


def _windows(
    windows: Any, previous: set[tuple[Any, Any]], bed: int, wake: int
) -> tuple[list[Any] | None, int]:
    """The per-day windows with the new times where they held the old default or
    the app's last times; the others stay. None without such a list."""
    if not isinstance(windows, list):
        return None, 0
    changed: list[Any] = []
    kept = 0
    for window in windows:
        if (
            isinstance(window, Mapping)
            and (window.get(_START), window.get(_END)) in previous
        ):
            changed.append({**window, _START: bed, _END: wake})
        else:
            changed.append(window)
            kept += isinstance(window, Mapping) and _START in window
    return changed, kept


def _counts(key_values: KeyValueRepository, db: Any) -> dict[str, Any]:
    try:
        counts = json.loads(key_values.get(db, COUNTS_KEY) or "{}")
    except TypeError, ValueError:
        return {}
    return counts if isinstance(counts, dict) else {}


def push_state(db: Any) -> dict[str, Any]:
    """The sleep times' push in the meals' shape, keyed ``profile``: running
    now, how the last one ended, whether it still waits, and the days Garmin
    kept with their own times."""
    with _STATE_LOCK:
        state = dict(_STATE)
    link = RemoteLinkRepository().get(db, KIND, LOCAL_ID, GARMIN)
    waiting = link is not None and link.sync_state is RemoteLinkState.PENDING
    return {
        "running": [LOCAL_ID] if state["running"] > 0 else [],
        "outcomes": {} if state["outcome"] is None else {LOCAL_ID: state["outcome"]},
        "pending": [LOCAL_ID] if waiting else [],
        "kept_days": state["kept_days"],
    }


def summarize_sleep_push(db: Any) -> dict[str, Any]:
    """Counts only (#4802): writes, restores, unsupported answers, failures and
    retries so far, and whether the times now wait."""
    counts = _counts(KeyValueRepository(lambda: ""), db)
    link = RemoteLinkRepository().get(db, KIND, LOCAL_ID, GARMIN)
    names = ("sent", "restored", "unsupported", "failed", "retried")
    return {
        **{name: int(counts.get(name) or 0) for name in names},
        "pending": link is not None and link.sync_state is RemoteLinkState.PENDING,
    }
