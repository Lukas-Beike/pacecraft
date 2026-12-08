"""Mirror the athlete's diary meals to Garmin Connect's food log (#4802).

A named write the athlete approved (2026-12-07): saving, changing or removing a
diary entry writes, updates or deletes the matching Garmin quick add after the
local commit, so Garmin's calorie balance is complete. Nothing else in Garmin's
food log is touched: only the log a link names is ever deleted.

One quick add per entry: the diary's description (cut to 100 characters) as its
name, kcal and the macros in grams, in Garmin's meal of the entry's type (the
session slots and snacks in its snack meal) at the entry's time, else the
athlete's fixed time of the type (07:30, 12:30, 18:30, 15:30; a session slot at
its session's start). An entry with 0 kcal and no macro is not sent: Garmin
refuses it.

The link (``remote_links``, entity ``nutrition_entry``, local id = entry id)
holds Garmin's logId and what it holds. Garmin cannot change a quick add, so a
change deletes the linked log and adds the new one. Before an add the link
records what is being sent; an add whose answer was lost is searched for in the
day's food log on the next try and linked, never sent twice, and an add Garmin
accepted but whose log cannot be found yet is only searched for later.

With an SDK login set up, each change marks the entry's link pending inside the
diary's own transaction, so a restart, a local fault or a login that cannot
write now never loses it. A save pushes after the local commit on its own
thread; an undo waits for the next refresh (as #3640). Pushes run one at a time
across the Garmin writes of #4802 (``GARMIN_WRITE_LOCK``). Only a log the answer
names, or the one quick add of the day with the add's time, kcal and name, is
linked, and only a linked log is deleted. A failure or Garmin's
rate-limit pause leaves the link pending; the next Garmin refresh retries at
most ``RETRY_BATCH`` entries of the last ``RETRY_DAYS`` days, and sends the
entries of the last ``BACKFILL_DAYS`` days once (``BACKFILL_KEY``). Pacecraft
reads no Garmin nutrition, so no write comes back as an echo. Garmin's text
never reaches the logs or diagnostics; ``COUNTS_KEY`` holds numbers only.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

from backend.canonical.vocabulary import (
    ProviderId,
    RemoteEntityKind,
    RemoteLinkState,
)
from backend.db.remote_links import RemoteLink, RemoteLinkRepository
from backend.db.repositories import KeyValueRepository, NutritionRepository
from backend.sync.garmin import GARMIN_CAPABILITY_PAUSE_SECONDS

GARMIN: Final = ProviderId.GARMIN.value
KIND: Final = RemoteEntityKind.NUTRITION_ENTRY
CAPABILITY_SOURCE: Final = "nutrition_push"
RETRY_BATCH: Final = 5
RETRY_DAYS: Final = 30
# The one-time send of the diary's last days (athlete decision 2026-12-07).
BACKFILL_DAYS: Final = 7
BACKFILL_KEY: Final = "garmin_nutrition_backfill_done"
COUNTS_KEY: Final = "garmin_nutrition_push_counts"
# Keys and value types (never values) of Garmin's last meals answer (#4831).
MEALS_SHAPE_KEY: Final = "garmin_nutrition_meals_shape"
FAIL_REASONS: Final = (
    "not_ready",
    "busy",
    "paused",
    "session",
    "write",
    "unlinked",
)
# The fixed codes of a write session that could not start (counted by name only).
SESSION_CODES: Final = frozenset({"garmin_busy", "garmin_sdk_required"})
SENT, REMOVED, UNCHANGED, PENDING, NOT_SENDABLE, OFF = (
    "sent",
    "removed",
    "unchanged",
    "pending",
    "not_sendable",
    "off",
)
# Marks a sent quick add Garmin accepted: it is only searched for, never sent again.
ACCEPTED: Final = "accepted:"
# The athlete's times of a meal without a known time (2026-12-07).
DEFAULT_TIMES: Final = {
    "breakfast": "07:30:00",
    "lunch": "12:30:00",
    "dinner": "18:30:00",
    "snack": "15:30:00",
}
# Garmin's meal of each diary type; the session slots are snacks.
GARMIN_MEALS: Final = {
    "breakfast": "breakfast",
    "lunch": "lunch",
    "dinner": "dinner",
    "snack": "snack",
    "pre_session": "snack",
    "during_session": "snack",
}
# Words naming each Garmin meal, English and German.
_MEAL_NAMES: Final = {
    "breakfast": ("breakfast", "frühstück"),
    "lunch": ("lunch", "mittag"),
    "dinner": ("dinner", "abend"),
    "snack": ("snack", "zwischen"),
}
MAX_NAME: Final = 100
_LOGGER = logging.getLogger("intervals_coach")
# One Garmin write at a time across the named writes of #4802.
GARMIN_WRITE_LOCK = threading.Lock()
_LOCK_WAIT_S: Final = 60.0
# The save receipt's state while its push runs (#4802, as #4267 for the body).
RUNNING: Final = "running"
# The entries whose save push runs now, and how each one's last push ended, so
# the browser follows a receipt through ``push_state``; a restart forgets both.
_RUNNING: Counter[str] = Counter()
_OUTCOMES: dict[str, str] = {}
_OUTCOMES_KEPT: Final = 60
PENDING_SHOWN: Final = 100
_RUNNING_LOCK = threading.Lock()


def _finish(entry_id: str, outcome: str) -> None:
    with _RUNNING_LOCK:
        _RUNNING[entry_id] -= 1
        if _RUNNING[entry_id] <= 0:
            del _RUNNING[entry_id]
        _OUTCOMES.pop(entry_id, None)
        _OUTCOMES[entry_id] = outcome
        while len(_OUTCOMES) > _OUTCOMES_KEPT:
            del _OUTCOMES[next(iter(_OUTCOMES))]


def push_state(db: Any, today: date) -> dict[str, Any]:
    """The entries whose save push runs now, how each one's last push ended, and
    the entries still retried (removed ones and those of the last ``RETRY_DAYS``);
    after a restart only the pending ones remain."""
    with _RUNNING_LOCK:
        running = sorted(+_RUNNING)
        outcomes = dict(_OUTCOMES)
    oldest = (today - timedelta(days=RETRY_DAYS)).isoformat()
    entries = NutritionRepository(lambda: "")
    pending = sorted(
        link.local_id
        for link in RemoteLinkRepository().list_for_provider(db, GARMIN, KIND)
        if link.sync_state is RemoteLinkState.PENDING
        and (
            (entry := entries.get(db, link.local_id)) is None
            or str(entry["meal_date"]) >= oldest
        )
    )
    # Removed meals wait without a date while Garmin cannot be written: the
    # status names at most ``PENDING_SHOWN`` (Gitar).
    return {
        "running": running,
        "outcomes": outcomes,
        "pending": pending[:PENDING_SHOWN],
    }


@dataclass(frozen=True, slots=True)
class QuickAdd:
    """What Garmin should hold for one diary entry."""

    day: str
    meal: str
    time: str
    kcal: int
    carbs: float | None
    protein: float | None
    fat: float | None
    name: str

    def fingerprint(self) -> str:
        return json.dumps(
            [self.day, self.meal, self.time, self.kcal, self.carbs, self.protein,
             self.fat, self.name],
            ensure_ascii=False,
        )  # fmt: skip

    @staticmethod
    def parse(fingerprint: str | None) -> QuickAdd | None:
        try:
            values = json.loads(str(fingerprint).removeprefix(ACCEPTED))
            return QuickAdd(*values)
        except TypeError, ValueError:
            return None


def quick_add(
    entry: Mapping[str, Any] | None, session_start: str | None = None
) -> QuickAdd | None:
    """The quick add of a stored diary entry; None when it is not sendable."""
    if entry is None:
        return None
    carbs, protein, fat = (
        _grams(entry.get(key)) for key in ("carbs_g", "protein_g", "fat_g")
    )
    kcal = round(float(entry.get("kcal") or 0))
    if kcal <= 0 and not (carbs or protein or fat):
        return None
    meal_type = str(entry.get("meal_type") or "snack")
    meal = GARMIN_MEALS.get(meal_type, "snack")
    logged = str(entry.get("logged_at") or "")
    if entry.get("logged_time_known") and len(logged) >= 16:
        clock = f"{logged[11:16]}:00"
    elif meal_type in ("pre_session", "during_session") and session_start:
        clock = f"{session_start[11:16]}:00"
    else:
        clock = DEFAULT_TIMES[meal]
    name = " ".join(str(entry.get("description") or "").split())[:MAX_NAME]
    return QuickAdd(
        str(entry["meal_date"]), meal, clock, kcal, carbs, protein, fat, name
    )


@dataclass(slots=True)
class _Known:
    """Garmin's side of one entry as far as this app knows it."""

    remote_id: str | None
    baseline: str | None
    sending: str | None

    @staticmethod
    def of(link: RemoteLink | None) -> _Known:
        if link is None:
            return _Known(None, None, None)
        return _Known(link.remote_id, link.baseline_hash, link.remote_external_id)


def _needs_garmin(known: _Known, target: str | None) -> bool:
    """Whether Garmin must be called: a linked log of other values, an add on
    its way, or a wanted add without a linked log."""
    return bool(
        (known.remote_id is not None and known.baseline != target)
        or known.sending
        or (target is not None and known.remote_id is None)
    )


class _Unlinked(Exception):
    """Garmin accepted the add, but its log cannot be found yet."""


class _Shape(NotImplementedError):
    """Garmin's meals answer or the add's values were not usable: nothing landed.
    As NotImplementedError it counts as unsupported, so repeats pause the push
    under the capability ladder instead of retrying on every refresh (#4831)."""

    def __init__(self, site: str) -> None:
        super().__init__(site)
        self.site = site


class GarminNutritionPushService:
    """Write, change or remove the Garmin quick add of one diary entry."""

    def __init__(
        self,
        database_manager: Any,
        sdk_session: Callable[[], AbstractContextManager[Any]],
        sync_state: Any,
        write_ready: Callable[[], bool],
        now: Callable[[], datetime],
        session_start: Callable[[Mapping[str, Any]], str | None] = lambda _e: None,
        start: Callable[[Callable[[], None]], None] | None = None,
        login_configured: Callable[[Any], bool] = lambda _db: True,
    ) -> None:
        self._database_manager = database_manager
        # Whether a Garmin SDK login is set up (not whether it works now): without
        # one a new entry gets no link at all.
        self._login_configured = login_configured
        self._sdk_session = sdk_session
        self._sync_state = sync_state
        self._write_ready = write_ready
        self._now = now
        self._session_start = session_start
        self._start = start or (
            lambda run: threading.Thread(
                target=run, name="garmin-nutrition-push", daemon=True
            ).start()
        )
        self._links = RemoteLinkRepository()
        self._entries = NutritionRepository(lambda: self._now().isoformat())
        self._key_values = KeyValueRepository(lambda: self._now().isoformat())

    def changed(self, db: Any, entry_id: str, push: bool = True) -> str | None:
        """Mark one diary change pending inside its own transaction, so a restart,
        a local fault or a missing write login never loses it; a save then pushes
        on its own thread once committed, an undo waits for the next refresh.

        Returns the save receipt's Garmin state: ``running`` (followed in
        ``push_state``), ``pending`` for an undo, None without a Garmin login.
        """
        link = self._links.get(db, KIND, entry_id, GARMIN)
        if link is None and not self._login_configured(db):
            return None
        known = _Known.of(link)
        self._links.upsert(
            db,
            RemoteLink(
                KIND,
                entry_id,
                GARMIN,
                RemoteLinkState.PENDING,
                remote_id=known.remote_id,
                remote_external_id=known.sending,
                baseline_hash=known.baseline,
            ),
        )
        if not push:
            return PENDING
        self._database_manager.after_commit(lambda: self._start_push(entry_id))
        # A meal Garmin never gets and never had shows no line (review).
        nothing = known.remote_id is None and not known.sending
        return (
            None
            if nothing and quick_add(self._entries.get(db, entry_id)) is None
            else RUNNING
        )

    def _start_push(self, entry_id: str) -> None:
        with _RUNNING_LOCK:
            _RUNNING[entry_id] += 1

        def run() -> None:
            outcome = PENDING
            try:
                outcome = self.push(entry_id)
            finally:
                _finish(entry_id, outcome)

        try:
            self._start(run)
        except Exception:  # noqa: BLE001 - the pending link stays for the next refresh
            _finish(entry_id, PENDING)
            _LOGGER.warning(
                "Garmin nutrition push not started",
                extra={"event": "garmin_nutrition_push_error"},
            )

    def push(self, entry_id: str, *, retry: bool = False) -> str:
        """Bring Garmin's quick add of ``entry_id`` in line with the diary."""
        try:
            if not self._write_ready():
                return (
                    PENDING
                    if self._mark_pending(entry_id, "not_ready", linked_only=True)
                    else OFF
                )
            if not GARMIN_WRITE_LOCK.acquire(timeout=_LOCK_WAIT_S):
                self._mark_pending(entry_id, "busy")
                return PENDING
            try:
                return self._push(entry_id, retry)
            finally:
                GARMIN_WRITE_LOCK.release()
        except Exception as error:  # noqa: BLE001 - a local fault; text never kept
            _LOGGER.warning(
                "Garmin nutrition push stopped",
                extra={"event": "garmin_nutrition_push_error", "context": {"error_type": type(error).__name__}},
            )  # fmt: skip
            return PENDING

    def retry_pending(self) -> int:
        """After a Garmin refresh: retry pending entries, then the one-time
        backfill; returns how many entries were tried."""
        try:
            if not self._write_ready() or self._paused():
                return 0
            ids = self._pending_ids()
            if len(ids) < RETRY_BATCH:
                ids += self._backfill_ids(RETRY_BATCH - len(ids))
            return retry_each(
                ids, lambda item: self.push(item, retry=True), self._paused
            )
        except Exception as error:  # noqa: BLE001 - must not fail the refresh job
            _LOGGER.warning(
                "Garmin nutrition retry stopped",
                extra={"event": "garmin_nutrition_push_error", "context": {"error_type": type(error).__name__}},
            )  # fmt: skip
            return 0

    def _pending_ids(self) -> list[str]:
        oldest = (self._now().date() - timedelta(days=RETRY_DAYS)).isoformat()
        with self._database_manager.reader() as db:
            pending = [
                link.local_id
                for link in self._links.list_for_provider(db, GARMIN, KIND)
                if link.sync_state is RemoteLinkState.PENDING
            ]
            return [
                entry_id
                for entry_id in pending
                if (entry := self._entries.get(db, entry_id)) is None
                or str(entry["meal_date"]) >= oldest
            ][:RETRY_BATCH]

    def _backfill_ids(self, limit: int) -> list[str]:
        """Unlinked sendable entries of the last days, until none is left (once)."""
        today = self._now().date()
        with self._database_manager.reader() as db:
            if self._key_values.get(db, BACKFILL_KEY):
                return []
            linked = {
                link.local_id
                for link in self._links.list_for_provider(db, GARMIN, KIND)
            }
            entries = self._entries.list_by_range(
                db, (today - timedelta(days=BACKFILL_DAYS - 1)).isoformat(),
                today.isoformat(),
            )  # fmt: skip
        waiting = [
            str(entry["id"])
            for entry in entries
            if str(entry["id"]) not in linked and quick_add(entry) is not None
        ]
        if not waiting:
            with self._database_manager.unit_of_work() as db:
                self._key_values.set(db, BACKFILL_KEY, today.isoformat())
        return waiting[:limit]

    def _wanted(self, entry_id: str) -> tuple[RemoteLink | None, bool, QuickAdd | None]:
        """The entry's link, whether the entry exists, and its quick add."""
        with self._database_manager.reader() as db:
            link = self._links.get(db, KIND, entry_id, GARMIN)
            entry = self._entries.get(db, entry_id)
        start = self._session_start(entry) if entry is not None else None
        return link, entry is not None, quick_add(entry, start)

    def _push(self, entry_id: str, retry: bool) -> str:
        link, exists, wanted = self._wanted(entry_id)
        known = _Known.of(link)
        kept = NOT_SENDABLE if exists and wanted is None else UNCHANGED
        if not _needs_garmin(known, wanted.fingerprint() if wanted else None):
            if link is not None and link.sync_state is RemoteLinkState.PENDING:
                self._store(entry_id, known, done=True)
            return kept
        if self._paused():
            self._store(
                entry_id,
                known,
                done=False,
                outcome="failed",
                retry=retry,
                reason="paused",
            )
            return PENDING
        reason = "session"
        try:
            with self._sdk_session() as sdk:
                reason = "write"
                self._apply(sdk, entry_id, known, wanted)
        except Exception as error:  # noqa: BLE001 - provider boundary, text never kept
            if isinstance(error, _Unlinked):
                reason = "unlinked"
            elif not (isinstance(error, _Shape) and error.site == "add"):
                # One entry's refused values say nothing about Garmin's capability.
                self._record(error)
            self._store(
                entry_id,
                known,
                done=False,
                outcome="failed",
                retry=retry,
                reason=reason,
                error=error,
            )
            return PENDING
        self._record(None)
        outcome = SENT if wanted else REMOVED
        self._store(entry_id, known, done=True, outcome=outcome, retry=retry)
        return NOT_SENDABLE if kept == NOT_SENDABLE else outcome

    def _apply(
        self, sdk: Any, entry_id: str, known: _Known, wanted: QuickAdd | None
    ) -> None:
        """Change Garmin step by step; ``known`` follows every step."""
        target = wanted.fingerprint() if wanted else None
        if known.remote_id is not None and known.baseline != target:
            old = QuickAdd.parse(known.baseline)
            if old is not None:
                _delete(sdk, old.day, known.remote_id)
            known.remote_id, known.baseline = None, None
            self._store(entry_id, known)
        sending = (known.sending or "").removeprefix(ACCEPTED) or None
        sent = QuickAdd.parse(sending)
        if sent is not None and sending != target:
            stale = _find(sdk, sent, self._taken(entry_id))
            if stale is not None:
                _delete(sdk, sent.day, stale)
            elif str(known.sending).startswith(ACCEPTED):
                # Garmin holds it but it cannot be found yet: search again later.
                raise _Unlinked
            known.sending = None
            self._store(entry_id, known)
        if wanted is not None and known.remote_id is None:
            self._send(sdk, entry_id, known, wanted)

    def _send(self, sdk: Any, entry_id: str, known: _Known, wanted: QuickAdd) -> None:
        target = wanted.fingerprint()
        taken = self._taken(entry_id)
        found = _find(sdk, wanted, taken) if known.sending else None
        if found is None and known.sending == ACCEPTED + target:
            raise _Unlinked  # Garmin has it: search again later, never send it twice
        if found is None:
            meal_id, borrowed = self._find_meal(sdk, wanted)
            # From here on the add may land, also when its answer is lost or the
            # process stops: it is only searched for until Garmin refused it.
            known.sending = ACCEPTED + target
            self._store(entry_id, known)
            response = self._add(sdk, known, wanted, meal_id, borrowed)
            found = _log_id(response) or _find(sdk, wanted, taken)
        if found is None:
            raise _Unlinked
        known.remote_id, known.baseline, known.sending = found, target, None

    @staticmethod
    def _add(
        sdk: Any, known: _Known, wanted: QuickAdd, meal_id: int, borrowed: bool
    ) -> Any:
        try:
            return sdk.quick_add_food(
                wanted.day,
                meal_id,
                wanted.kcal,
                name=wanted.name or None,
                carbs=wanted.carbs,
                protein=wanted.protein,
                fat=wanted.fat,
                meal_time=wanted.time,
            )
        except Exception as error:
            if isinstance(error, ValueError):
                # The SDK checked the values before any request: nothing landed.
                known.sending = None
                raise _Shape("add") from error
            if refused_write(error):
                known.sending = None  # nothing landed: the next try sends it
                if borrowed:  # today's meal does not fit this day: pause
                    raise _Shape("meals") from error
            raise

    def _find_meal(self, sdk: Any, wanted: QuickAdd) -> tuple[int, bool]:
        """Garmin's meal of the add and whether it is borrowed from today. The
        day's own meal definitions come first; a day without any (Garmin
        answered an empty list in production, #4850) falls back to the
        definitions Garmin lists for that day, then to those in effect today.
        Their key trees join the diagnostics (never values)."""
        meals = sdk.get_nutrition_daily_meals(wanted.day)
        tree = _key_tree(meals)
        try:
            meal_id = _meal_id(meals, wanted)
            if meal_id is None and callable(
                getattr(sdk, "get_nutrition_meals_range", None)
            ):
                listed = sdk.get_nutrition_meals_range(wanted.day, wanted.day)
                tree.update({f"range.{k}": v for k, v in _key_tree(listed).items()})
                meal_id = _meal_id(listed, wanted, nested=True)
            borrowed = meal_id is None and self._now().date().isoformat() != wanted.day
            if borrowed:
                current = sdk.get_nutrition_daily_meals(self._now().date().isoformat())
                tree.update({f"today.{k}": v for k, v in _key_tree(current).items()})
                meal_id = _meal_id(current, wanted)
        finally:
            self._keep_shape(tree)
        if meal_id is None:
            raise _Shape("meals")
        return meal_id, borrowed

    def _keep_shape(self, tree: dict[str, str]) -> None:
        """Keep the key tree of Garmin's last meals answers for the diagnostics."""
        shape = json.dumps(tree, sort_keys=True)
        with self._database_manager.reader() as db:
            if self._key_values.get(db, MEALS_SHAPE_KEY) == shape:
                return
        with self._database_manager.unit_of_work() as db:
            self._key_values.set(db, MEALS_SHAPE_KEY, shape)

    def _taken(self, entry_id: str) -> set[str]:
        """The logs other entries are linked to: never linked or deleted for this one."""
        with self._database_manager.reader() as db:
            return {
                str(link.remote_id)
                for link in self._links.list_for_provider(db, GARMIN, KIND)
                if link.remote_id and link.local_id != entry_id
            }

    def _paused(self) -> bool:
        return write_paused(self._sync_state, self._now(), CAPABILITY_SOURCE)

    def _record(self, error: BaseException | None) -> None:
        record_write(self._sync_state, CAPABILITY_SOURCE, error, "nutrition")

    def _mark_pending(
        self, entry_id: str, reason: str, *, linked_only: bool = False
    ) -> bool:
        with self._database_manager.reader() as db:
            link = self._links.get(db, KIND, entry_id, GARMIN)
        if linked_only and link is None:
            return False
        self._store(
            entry_id, _Known.of(link), done=False, outcome="failed", reason=reason
        )
        return True

    def _store(
        self,
        entry_id: str,
        known: _Known,
        *,
        done: bool = False,
        outcome: str | None = None,
        retry: bool = False,
        reason: str | None = None,
        error: BaseException | None = None,
    ) -> None:
        """Store the entry's link (and count a final outcome, a failure with its
        reason: not_ready, busy, paused, session or write, #4831) in one transaction;
        a finished entry without a linked or sending log has no link."""
        settled = done and known.sending is None
        with self._database_manager.unit_of_work() as db:
            if settled and known.remote_id is None:
                self._links.delete(db, KIND, entry_id, GARMIN)
            else:
                self._links.upsert(
                    db,
                    RemoteLink(
                        KIND,
                        entry_id,
                        GARMIN,
                        RemoteLinkState.SYNCED if settled else RemoteLinkState.PENDING,
                        remote_id=known.remote_id,
                        remote_external_id=known.sending,
                        baseline_hash=known.baseline,
                        last_synced_at=self._now().isoformat() if settled else None,
                    ),
                )
            if outcome is not None:
                counts = _counts(self._key_values, db)
                for name in _count_names(outcome, reason, error, retry):
                    counts[name] = int(counts.get(name) or 0) + 1
                self._key_values.set(db, COUNTS_KEY, json.dumps(counts, sort_keys=True))


def _count_names(
    outcome: str, reason: str | None, error: BaseException | None, retry: bool
) -> list[str]:
    """The counters one final outcome raises; an error counts by class name only."""
    names = [outcome]
    if reason:
        names.append(f"{outcome}_{reason}")
    if error:
        names.append(f"error_{type(error).__name__[:40]}")
        if isinstance(error, _Shape):
            names.append(f"error_shape_{error.site}")
        code = getattr(error, "reason", None)
        if code in SESSION_CODES:
            names.append(f"error_{code}")
    if retry:
        names.append("retried")
    return names


def _grams(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return round(float(value), 1)


_KEY_NAME = re.compile(r"[A-Za-z]\w{0,39}", re.ASCII)


def _key_label(key: Any) -> str:
    name = str(key)
    return (
        "<key>" if not _KEY_NAME.fullmatch(name) or re.search(r"\d{3}", name) else name
    )


def _key_tree(value: Any, path: str = "", depth: int = 4) -> dict[str, str]:
    """The key paths and value types of an answer, never a value: a key that
    is not a plain name (data as a key) shows as ``<key>``."""
    if isinstance(value, Mapping) and depth > 0:
        tree: dict[str, str] = {}
        for key, item in list(value.items())[:40]:
            name = _key_label(key)
            tree.update(_key_tree(item, f"{path}.{name}" if path else name, depth - 1))
        return tree
    if isinstance(value, list | tuple) and value and depth > 0:
        return _key_tree(value[0], f"{path}[]", depth - 1)
    kind = "dict" if isinstance(value, Mapping) else type(value).__name__
    return {path or "answer": kind}


def _id_of(row: Mapping[str, Any]) -> int | None:
    for key in ("mealId", "id", "meal_id"):
        value = row.get(key)
        if value is None or isinstance(value, bool):
            continue
        try:
            number = int(str(value).strip()) if isinstance(value, str) else int(value)
        except TypeError, ValueError, OverflowError:
            continue
        if number > 0:
            return number
    return None


def _meal_rows(node: Any, depth: int = 5) -> list[Mapping[str, Any]]:
    """Every mapping with a ``mealId`` key in a nested answer (a range answer)."""
    if isinstance(node, Mapping):
        if "mealId" in node:
            return [node]
        node = list(node.values())
    if isinstance(node, list | tuple) and depth > 0:
        return [row for item in node for row in _meal_rows(item, depth - 1)]
    return []


def _meal_id(meals: Any, wanted: QuickAdd, nested: bool = False) -> int | None:
    """Garmin's meal of the add: named like it, else the one whose window holds its time.

    The answer is ``{"meals": [{"mealId": ...}]}`` (garminconnect 0.3.22); a bare
    list is read too, with ``nested`` any depth. No usable meal gives ``None``."""
    rows = meals.get("meals") if isinstance(meals, Mapping) else meals
    if nested:
        rows = _meal_rows(meals)
    found = [
        (number, row)
        for row in (rows if isinstance(rows, list | tuple) else [])
        if isinstance(row, Mapping) and (number := _id_of(row)) is not None
    ]
    words = _MEAL_NAMES[wanted.meal]
    for number, row in found:
        name = " ".join(
            str(row.get(key) or "") for key in ("mealName", "name", "title")
        ).lower()
        if any(word in name for word in words):
            return number
    for number, row in found:
        start, end = str(row.get("startTime") or ""), str(row.get("endTime") or "")
        if start and end and start <= wanted.time < end:
            return number
    return found[0][0] if found else None


def write_paused(sync_state: Any, now: datetime, source: str) -> bool:
    """Whether a #4802 write waits: Garmin's rate-limit pause holds, or its
    capability is paused after repeated failures."""
    limited = sync_state.last_rate_limit()
    if limited is not None:
        if limited.tzinfo is None:
            limited = limited.replace(tzinfo=UTC)
        if now - limited < timedelta(seconds=GARMIN_CAPABILITY_PAUSE_SECONDS):
            return True
    return not sync_state.capability_allowed(source)


def record_write(
    sync_state: Any, source: str, error: BaseException | None, name: str
) -> None:
    """Record a #4802 write's success or failure; never its text."""
    try:
        if error is None:
            sync_state.record_capability_success(source)
            return
        sync_state.record_capability_failure(source, error)
        _LOGGER.warning(
            f"Garmin {name} push failed",
            extra={"event": f"garmin_{name}_push_failed", "context": {"error_type": type(error).__name__}},
        )  # fmt: skip
    except Exception:  # noqa: BLE001 - keep the outcome
        _LOGGER.warning(
            f"Garmin {name} push state not recorded",
            extra={"event": f"garmin_{name}_push_state_failed"},
        )


def retry_each(
    items: list[str], push: Callable[[str], str], paused: Callable[[], bool]
) -> int:
    """Retry the items in order; stop once Garmin answered with a rate limit.
    Returns how many were tried."""
    tried = 0
    for item in items:
        tried += 1
        if push(item) == PENDING and paused():
            break
    return tried


def refused_write(error: BaseException) -> bool:
    """Whether Garmin surely did not apply a write: a 4xx answer, as the library
    itself tells a refusal from a write that may have landed, except a 408
    timeout, which may still be applied."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    return isinstance(status, int) and 400 <= status < 500 and status != 408


def _log_id(response: Any) -> str | None:
    """The one logId Garmin's answer names, if it names exactly one."""
    found = set(_walk(response, "logId"))
    return found.pop() if len(found) == 1 else None


def _walk(node: Any, key: str) -> list[str]:
    values: list[str] = []
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, Mapping):
            value = current.get(key)
            if isinstance(value, str | int) and not isinstance(value, bool) and value:
                values.append(str(value))
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return values


def _find(sdk: Any, wanted: QuickAdd, taken: set[str]) -> str | None:
    """The one quick add of the day with the add's time, kcal and name that no
    other entry holds; None when there is none or more than one, so a log the
    app did not write is never linked or deleted."""
    log = sdk.get_nutrition_daily_food_log(wanted.day)
    matches: set[str] = set()
    stack = [log]
    while stack:
        current = stack.pop()
        if isinstance(current, Mapping):
            log_id = current.get("logId")
            if log_id and str(log_id) not in taken and _matches(current, wanted):
                matches.add(str(log_id))
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return matches.pop() if len(matches) == 1 else None


def _matches(item: Mapping[str, Any], wanted: QuickAdd) -> bool:
    if item.get("logCategory") != "QUICK_ADD":
        return False
    if str(item.get("mealTime") or "")[:5] != wanted.time[:5]:
        return False
    name = item.get("name")
    if isinstance(name, str) and name.strip() and name.strip() != wanted.name:
        return False
    content = item.get("nutritionContent")
    calories = item.get("calories")
    if calories is None and isinstance(content, Mapping):
        calories = content.get("calories")
    return (
        isinstance(calories, int | float)
        and not isinstance(calories, bool)
        and round(calories) == wanted.kcal
    )


def _delete(sdk: Any, day: str, log_id: str) -> None:
    """Delete one log; a log the day no longer holds counts as deleted."""
    try:
        sdk.delete_food_logs(day, log_id)
    except ValueError:
        return  # the library checked the day's log: it is gone


def _counts(key_values: KeyValueRepository, db: Any) -> dict[str, Any]:
    try:
        counts = json.loads(key_values.get(db, COUNTS_KEY) or "{}")
    except TypeError, ValueError:
        return {}
    return counts if isinstance(counts, dict) else {}


def _stored_shape(key_values: KeyValueRepository, db: Any) -> Any:
    try:
        return json.loads(key_values.get(db, MEALS_SHAPE_KEY) or "null")
    except TypeError, ValueError:
        return None


def summarize_nutrition_push(db: Any) -> dict[str, Any]:
    """Counts only (#4802): adds, removals, failures and retries so far, the
    entries now linked and pending, and whether the one-time backfill ended."""
    key_values = KeyValueRepository(lambda: "")
    counts = _counts(key_values, db)
    links = RemoteLinkRepository().list_for_provider(db, GARMIN, KIND)
    pending = [link for link in links if link.sync_state is RemoteLinkState.PENDING]
    names = (
        "sent",
        "removed",
        "failed",
        *(f"failed_{reason}" for reason in FAIL_REASONS),
        "retried",
    )
    return {
        **{name: int(counts.get(name) or 0) for name in names},
        **{
            name: int(count or 0)
            for name, count in sorted(counts.items())
            if name.startswith("error_")
        },
        "linked_entries": len(links) - len(pending),
        "pending_entries": len(pending),
        "backfill_done": bool(key_values.get(db, BACKFILL_KEY)),
        "meals_shape": _stored_shape(key_values, db),
    }
