"""Mirror the check-in's illness to Garmin Connect's lifestyle log (#4802).

A named write the athlete approved (2026-12-07): a day whose check-in reports an
illness logs "yes" on the athlete's illness behaviour in Garmin's lifestyle log,
and removing the illness answer clears the day's log again, only where the app
itself logged it. Only a behaviour the athlete already tracks in Garmin is
written; the tracked list is never changed, and nothing else in the lifestyle log
is touched.

Garmin's log of a behaviour and day is one entry its PUT replaces and its DELETE
clears. The link (``remote_links``, entity ``lifestyle_illness``, local id = the
ISO day) holds the behaviour the app logged as ``<behaviour>:<day>`` (unique per
day) and marks it ``sending`` before the PUT, so a log whose answer was lost is
cleared too when the illness goes; only a 4xx refusal drops the mark. A check-in
that changes while its push runs (an undo) leaves the day pending. With an SDK login set up, a check-in change
marks the day pending inside its own transaction; a save then pushes after the
commit on its own thread, an undo waits for the next Garmin refresh (as #3640).
Pushes run one at a time with the other #4802 writes (``GARMIN_WRITE_LOCK``);
a failure or Garmin's rate-limit pause leaves the day pending for the next
refresh, which retries at most ``RETRY_BATCH`` days of the last ``RETRY_DAYS``.
Garmin's text never reaches the logs or diagnostics; ``COUNTS_KEY`` holds
numbers only.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from backend.canonical.vocabulary import ProviderId, RemoteEntityKind, RemoteLinkState
from backend.db.remote_links import RemoteLink, RemoteLinkRepository
from backend.db.repositories import KeyValueRepository
from backend.sync.garmin import GARMIN_CAPABILITY_PAUSE_SECONDS
from backend.sync.garmin_nutrition_push import GARMIN_WRITE_LOCK, refused_write

GARMIN: Final = ProviderId.GARMIN.value
KIND: Final = RemoteEntityKind.LIFESTYLE_ILLNESS
CAPABILITY_SOURCE: Final = "illness_push"
RETRY_BATCH: Final = 5
RETRY_DAYS: Final = 30
COUNTS_KEY: Final = "garmin_illness_push_counts"
LOGGED: Final = "yes"
# A log on its way: it may have landed, so removing the illness clears it too.
SENDING: Final = "sending"
SENT, CLEARED, UNCHANGED, PENDING, NOT_TRACKED, OFF = (
    "sent",
    "cleared",
    "unchanged",
    "pending",
    "not_tracked",
    "off",
)
# Garmin's built-in illness behaviours, by category or name (English, German).
ILLNESS_WORDS: Final = ("illness", "sick", "krank")
_LOCK_WAIT_S: Final = 60.0
_LOGGER = logging.getLogger("intervals_coach")


class GarminIllnessPushService:
    """Log or clear one day's illness in Garmin's lifestyle log."""

    def __init__(
        self,
        database_manager: Any,
        sdk_session: Callable[[], AbstractContextManager[Any]],
        sync_state: Any,
        write_ready: Callable[[], bool],
        now: Callable[[], datetime],
        reports_illness: Callable[[Any, str], bool],
        start: Callable[[Callable[[], None]], None] | None = None,
        login_configured: Callable[[Any], bool] = lambda _db: True,
    ) -> None:
        self._database_manager = database_manager
        self._sdk_session = sdk_session
        self._sync_state = sync_state
        self._write_ready = write_ready
        self._now = now
        # Whether the day's stored check-in reports an illness (db, ISO day).
        self._reports_illness = reports_illness
        self._login_configured = login_configured
        self._start = start or (
            lambda run: threading.Thread(
                target=run, name="garmin-illness-push", daemon=True
            ).start()
        )
        self._links = RemoteLinkRepository()
        self._key_values = KeyValueRepository(lambda: self._now().isoformat())

    def changed(self, db: Any, day: str, push: bool = True) -> None:
        """Mark one check-in day pending inside its transaction; a save pushes
        once committed, an undo waits for the next refresh. Nothing happens for
        an unlinked day without illness or without an SDK login."""
        link = self._links.get(db, KIND, day, GARMIN)
        if link is None and (
            not self._login_configured(db) or not self._reports_illness(db, day)
        ):
            return
        self._hold(db, day, _held(link), settled=False)
        if push:
            self._database_manager.after_commit(lambda: self._start_push(day))

    def _start_push(self, day: str) -> None:
        def run() -> None:
            self.push(day)

        try:
            self._start(run)
        except Exception:  # noqa: BLE001 - the pending link stays for the next refresh
            _LOGGER.warning(
                "Garmin illness push not started",
                extra={"event": "garmin_illness_push_error"},
            )

    def push(self, day: str, *, retry: bool = False) -> str:
        """Bring Garmin's lifestyle log of ``day`` in line with the check-in."""
        try:
            if not self._write_ready():
                return PENDING
            if not GARMIN_WRITE_LOCK.acquire(timeout=_LOCK_WAIT_S):
                return PENDING
            try:
                return self._push(day, retry)
            finally:
                GARMIN_WRITE_LOCK.release()
        except Exception as error:  # noqa: BLE001 - a local fault; text never kept
            _LOGGER.warning(
                "Garmin illness push stopped",
                extra={"event": "garmin_illness_push_error", "context": {"error_type": type(error).__name__}},
            )  # fmt: skip
            return PENDING

    def retry_pending(self) -> int:
        """Retry the pending days of the last ``RETRY_DAYS``; returns how many were tried."""
        try:
            if not self._write_ready() or self._paused():
                return 0
            oldest = (self._now().date() - timedelta(days=RETRY_DAYS)).isoformat()
            with self._database_manager.reader() as db:
                days = [
                    link.local_id
                    for link in self._links.list_for_provider(db, GARMIN, KIND)
                    if link.sync_state is RemoteLinkState.PENDING
                    and link.local_id >= oldest
                ][::-1][:RETRY_BATCH]
            tried = 0
            for day in days:
                tried += 1
                if self.push(day, retry=True) == PENDING and self._paused():
                    break
            return tried
        except Exception as error:  # noqa: BLE001 - must not fail the refresh job
            _LOGGER.warning(
                "Garmin illness retry stopped",
                extra={"event": "garmin_illness_push_error", "context": {"error_type": type(error).__name__}},
            )  # fmt: skip
            return 0

    def _push(self, day: str, retry: bool) -> str:
        with self._database_manager.reader() as db:
            link = self._links.get(db, KIND, day, GARMIN)
            wanted = self._reports_illness(db, day)
        if link is None:
            return UNCHANGED
        held = _held(link)
        if wanted == (held.baseline == LOGGED) and held.baseline != SENDING:
            self._settle(day, held, wanted)
            return UNCHANGED
        if self._paused():
            # No write was tried: not a failure; the day waits for the refresh.
            return PENDING
        try:
            with self._sdk_session() as sdk:
                outcome = self._apply(sdk, day, held, wanted)
        except Exception as error:  # noqa: BLE001 - provider boundary, text never kept
            self._record(error)
            self._count("failed", retry)
            return PENDING
        self._record(None)
        self._settle(day, held, wanted)
        self._count(outcome, retry)
        return outcome

    def _apply(self, sdk: Any, day: str, held: _Held, wanted: bool) -> str:
        """Log or clear the day; ``held`` follows what Garmin holds now."""
        if not wanted:
            if held.behaviour is None:
                return UNCHANGED
            # A log that may have landed (sending) is cleared too.
            sdk.clear_lifestyle_behavior_log(int(held.behaviour), day)
            held.behaviour, held.baseline = None, None
            return CLEARED
        behaviour = held.behaviour or _tracked_illness(sdk.get_lifestyle_behaviors(day))
        if behaviour is None:
            return NOT_TRACKED
        # Before the PUT: a log whose answer is lost is cleared with the illness.
        held.behaviour, held.baseline = behaviour, SENDING
        with self._database_manager.unit_of_work() as db:
            self._hold(db, day, held, settled=False)
        try:
            sdk.log_lifestyle_behavior(int(behaviour), day, logged=True)
        except Exception as error:
            if refused_write(error):
                held.behaviour, held.baseline = None, None
                with self._database_manager.unit_of_work() as db:
                    self._hold(db, day, held, settled=False)
            raise
        held.baseline = LOGGED
        return SENT

    def _settle(self, day: str, held: _Held, applied: bool) -> None:
        """Store what Garmin holds; a check-in that changed meanwhile (an undo
        during the push) keeps the day pending for the next push."""
        with self._database_manager.unit_of_work() as db:
            if self._reports_illness(db, day) != applied:
                self._hold(db, day, held, settled=False)
            elif held.behaviour is None:
                self._links.delete(db, KIND, day, GARMIN)
            else:
                self._hold(db, day, held, settled=True)

    def _hold(self, db: Any, day: str, held: _Held, *, settled: bool) -> None:
        """Store the day's link: the behaviour Garmin holds (unique per day,
        ``<behaviour>:<day>``) and whether it is logged or on its way."""
        self._links.upsert(
            db,
            RemoteLink(
                KIND,
                day,
                GARMIN,
                RemoteLinkState.SYNCED if settled else RemoteLinkState.PENDING,
                remote_id=None if held.behaviour is None else f"{held.behaviour}:{day}",
                baseline_hash=held.baseline,
                last_synced_at=self._now().isoformat() if settled else None,
            ),
        )

    def _paused(self) -> bool:
        limited = self._sync_state.last_rate_limit()
        if limited is not None:
            if limited.tzinfo is None:
                limited = limited.replace(tzinfo=UTC)
            if self._now() - limited < timedelta(
                seconds=GARMIN_CAPABILITY_PAUSE_SECONDS
            ):
                return True
        return not self._sync_state.capability_allowed(CAPABILITY_SOURCE)

    def _record(self, error: BaseException | None) -> None:
        try:
            if error is None:
                self._sync_state.record_capability_success(CAPABILITY_SOURCE)
            else:
                self._sync_state.record_capability_failure(CAPABILITY_SOURCE, error)
                _LOGGER.warning(
                    "Garmin illness push failed",
                    extra={"event": "garmin_illness_push_failed", "context": {"error_type": type(error).__name__}},
                )  # fmt: skip
        except Exception:  # noqa: BLE001 - keep the outcome
            _LOGGER.warning(
                "Garmin illness push state not recorded",
                extra={"event": "garmin_illness_push_state_failed"},
            )

    def _count(self, outcome: str, retry: bool) -> None:
        with self._database_manager.unit_of_work() as db:
            counts = _counts(self._key_values, db)
            for name in (outcome, *(["retried"] if retry else [])):
                counts[name] = int(counts.get(name) or 0) + 1
            self._key_values.set(db, COUNTS_KEY, json.dumps(counts, sort_keys=True))


@dataclass(slots=True)
class _Held:
    """What Garmin's lifestyle log holds for one day, as far as the app knows."""

    behaviour: str | None
    baseline: str | None


def _held(link: RemoteLink | None) -> _Held:
    if link is None or not link.remote_id:
        return _Held(None, None)
    return _Held(link.remote_id.split(":", 1)[0], link.baseline_hash)


def _tracked_illness(behaviours: Any) -> str | None:
    """The one illness behaviour the athlete tracks in Garmin, else None."""
    items = behaviours if isinstance(behaviours, list) else []
    found = {
        str(item["behaviourId"])
        for item in items
        if isinstance(item, Mapping)
        and item.get("tracked") is True
        and item.get("behaviourId")
        and any(
            word in str(item.get(key) or "").casefold()
            for key in ("category", "name")
            for word in ILLNESS_WORDS
        )
    }
    return found.pop() if len(found) == 1 else None


def _counts(key_values: KeyValueRepository, db: Any) -> dict[str, Any]:
    try:
        counts = json.loads(key_values.get(db, COUNTS_KEY) or "{}")
    except TypeError, ValueError:
        return {}
    return counts if isinstance(counts, dict) else {}


def summarize_illness_push(db: Any) -> dict[str, Any]:
    """Counts only (#4802): logs, clears, untracked days, failures and retries
    so far, and the days now logged and pending."""
    counts = _counts(KeyValueRepository(lambda: ""), db)
    links = RemoteLinkRepository().list_for_provider(db, GARMIN, KIND)
    pending = [link for link in links if link.sync_state is RemoteLinkState.PENDING]
    names = ("sent", "cleared", "not_tracked", "failed", "retried")
    return {
        **{name: int(counts.get(name) or 0) for name in names},
        "logged_days": len(links) - len(pending),
        "pending_days": len(pending),
    }
