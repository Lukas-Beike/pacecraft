"""Explicit push of selected strength and run planned units to Garmin Connect.

Runs only from a ``plan_push`` job that names Garmin as its provider, which the
athlete starts explicitly. Every selected unit is validated and mapped locally
before the first remote write, so an unresolved exercise, a stale preview or a
past date writes nothing for that unit. A strength unit becomes one Garmin
strength workout; a run unit becomes one running workout whose percent and zone
targets are resolved into absolute watts, bpm or m/s from the athlete's run
zones, one snapshot per run (``planning.run_lthr``), and whose heart-rate cap is
sent as bpm; rides and other sports are refused. Either is scheduled on its
planned date; the workout id and the schedule id live in ``remote_links`` (provider ``garmin``, entity ``planned_unit``), so a second
push updates the same workout and moves its own schedule instead of creating a
duplicate. An entry with ``remove`` deletes only that linked workout and its own
schedule; the calendar and the Coach card add such entries for the links of
units that no longer exist (``planning.garmin_orphans``). A workout the update
cannot find is replaced by a new upload after the old one is unscheduled and
deleted. Writes go through the unofficial SDK, because the Personal API is
read-only. One remote failure other than a client error stops the remaining
units of the run, so a Garmin outage never turns into a burst of requests.

The one write without a request (athlete decision 2026-11-11, #2185): after each
Garmin refresh, ``remove_past`` unschedules and deletes the linked workouts whose
planned day has passed, so they do not fill the watch's workout list, and (athlete
decision 2026-12-01, #4456) those whose unit was deleted, archived or moved past
the 14-day horizon, which no push sends to. It touches
only linked ids of any sport, never a recorded activity. Once (athlete decision 2026-11-12,
#2373) it also removes the app's own older strength workouts that lost their
unit: only those whose description starts with ``WORKOUT_MARKER``, that no unit
of today or later links and that no day from today on schedules.

After the removal (athlete decision 2026-12-01, #4456) ``auto_send`` sends the
run and strength units Garmin waits for inside the 14-day horizon through the
same push, bounded per run and day; see its docstring for the units that wait.
Every workout's description ends with the unit's token line, so an upload whose
answer was lost is found and linked instead of uploaded twice.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from backend.activities.hr_cap import stored_cap
from backend.activities.zone_settings import ZoneSettings
from backend.canonical.vocabulary import (
    ProviderId,
    RemoteEntityKind,
    RemoteLinkState,
    Sport,
)
from backend.db import DatabaseManager, planning_store
from backend.db.remote_links import RemoteLink, RemoteLinkRepository
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError
from backend.planning import library as planning_library
from backend.planning import planned_units, strength_structure
from backend.planning.exercise_mappings import remembered_exercises
from backend.planning.garmin_orphans import (
    due_after_refresh,
    removable_after_refresh,
)
from backend.planning.push_state import (
    GARMIN_HORIZON_DAYS,
    WORKOUT_MARKER,
    beyond_garmin_horizon,
    garmin_fingerprint,
    pushable_fingerprint,
    run_document,
    run_document_digest,
    run_sent_key,
    unit_token,
)
from backend.planning.repository import parse_payload
from backend.planning.sport import planned_sport_environment
from backend.providers.garmin_personal import GarminTransportClient
from backend.providers.garmin_run_workout import comparable_steps
from backend.providers.garmin_strength_workout import (
    NO_STRUCTURE_MESSAGE,
    GarminExercise,
    GarminStrengthMappingError,
    exercise_steps_match,
    strength_workout,
)
from backend.sync.garmin_personal_status import SDK_REQUIRED_MESSAGE
from backend.sync.garmin_service import _persist_garmin_tokens, shared_garmin_sync_lock
from backend.sync.gates import ProviderResyncGate

GARMIN = ProviderId.GARMIN.value
_REMOTE_LINKS = RemoteLinkRepository()
_KEY_VALUES = KeyValueRepository(lambda: datetime.now(UTC).isoformat())
_RETRY_SCOPE = "Nur fehlgeschlagene Objekte erneut auswählen."
_LOCK_WAIT_S = 30.0
_LOGGER = logging.getLogger("intervals_coach")
# Workouts of past days removed per refresh; the next refresh takes the rest.
_PAST_REMOVAL_BATCH = 20
_PAST_REMOVAL_ATTEMPTS = 2 * _PAST_REMOVAL_BATCH
_STOPPED = "Nicht gesendet: Der Lauf wurde nach einem Garmin-Fehler beendet."
# The one-time removal of the app's unlinked old workouts (#2373): its progress
# (done, and the ids read as not the app's), workout list pages, detail reads per
# refresh and the scheduled days it keeps.
APP_WORKOUT_CLEANUP_KEY = "garmin_app_workout_cleanup"
_CLEANUP_PAGE = 100
_CLEANUP_MAX_PAGES = 10
_CLEANUP_READS = 40
_CLEANUP_SCHEDULE_DAYS = 90
# The automatic send after a refresh (athlete decision 2026-12-01, #4456): its
# state, the units removed from Garmin on purpose, and its bounds.
AUTO_SEND_KEY = "garmin_auto_send"
AUTO_OFF_KEY = "garmin_auto_off"
_AUTO_PER_RUN = 7
_AUTO_PER_DAY = 28
_AUTO_ATTEMPTS = 2
# Unlinked workouts of the same name and sport read before an upload.
_RECONCILE_READS = 3
_DESCRIPTION_LIMIT = 1000

# A unit's run zones and effective heart-rate cap on its date (#4523).
_ZonesFor = Callable[
    [Mapping[str, Any]], tuple[ZoneSettings | None, Mapping[str, Any] | None]
]


class _StopRun(Exception):
    """A remote failure that must not be repeated for the remaining units."""


@dataclass(frozen=True)
class _Prepared:
    local_id: str
    payload_hash: str | None
    remove: bool
    plan_date: str = ""
    document: dict[str, Any] | None = None
    # What the calendar compares to show the sync button again (push_state).
    fingerprint: str | None = None
    # What Garmin acts on in a run document, to see later threshold moves (#2546).
    run_digest: str | None = None
    # Sent after a refresh without a request (#4456): a workout gone at Garmin
    # was removed there on purpose and is not uploaded again.
    auto: bool = False


def _status(error: BaseException) -> int | None:
    status = getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def _not_found(error: BaseException) -> bool:
    return type(error).__name__ == "GarminConnectNotFoundError" or _status(error) == 404


def _remote_failure(error: BaseException) -> AppError | _StopRun:
    """Map an SDK failure to a fixed message; never forward Garmin's text."""
    status = _status(error)
    if status is not None and 400 <= status < 500 and status not in (401, 408, 429):
        return AppError(
            502,
            f"Garmin hat das Workout abgelehnt (HTTP {status}).",
            reason="garmin_workout_rejected",
        )
    return _StopRun(
        "Garmin ist nicht erreichbar oder hat die Anfrage abgelehnt"
        + (f" (HTTP {status})." if status else ".")
    )


class GarminStrengthPushService:
    """Upload, update, schedule or remove Garmin strength and run workouts on request."""

    def __init__(
        self,
        *,
        configured: Callable[[], bool],
        database_manager: Callable[[], DatabaseManager],
        sdk_session: Callable[[], Any],
        today: Callable[[], date],
        now: Callable[[], datetime],
        redactor: Callable[[str], str],
        gate: ProviderResyncGate | None = None,
        write_ready: Callable[[], bool] = lambda: True,
        run_zones: Callable[[], _ZonesFor] | None = None,
        auto_candidates: Callable[[], list[dict[str, Any]]] | None = None,
        illness_unit_ids: Callable[[], set[str]] = set,
        completed_unit_ids: Callable[[], set[str]] = set,
        own_cleanup: Any = None,
    ) -> None:
        self._configured = configured
        # The calendar's projection of the upcoming units with their push state,
        # the units that wait for an illness (a plan check flags them, or they
        # lie within 5 days of a reported illness) and today's units a recorded
        # activity completed (#4456).
        self._auto_candidates = auto_candidates
        self._illness_unit_ids = illness_unit_ids
        self._completed_unit_ids = completed_unit_ids
        # The one-time clean-up of the app's own surplus workouts (#4456).
        self._own_cleanup = own_cleanup
        # The Garmin library of one run, read once for the reconcile.
        self._library: list[dict[str, Any]] | None = None
        # False without an SDK login or while the latest refresh could not log it in.
        self._write_ready = write_ready
        self._database_manager = database_manager
        self._sdk_session = sdk_session
        self._today = today
        self._now = now
        self._redact = redactor
        self._gate = gate
        # One snapshot of the run zones per push run resolves relative run targets.
        self._run_zones = run_zones
        self._lock = threading.Lock()

    def sync(self, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("repair"):
            raise AppError(
                400,
                "Die Reparatur ist für Garmin nicht verfügbar.",
                reason="invalid_job_request",
            )
        if not self._configured():
            raise AppError(
                409, "Garmin ist nicht eingerichtet.", reason="not_configured"
            )
        if not self._write_ready():
            raise AppError(409, SDK_REQUIRED_MESSAGE, reason="garmin_sdk_required")
        requested = _entries(payload.get("entries"))
        operation = self._gate.operation() if self._gate is not None else nullcontext()
        with operation, self._lock:
            results = self._run(requested)
        failed = [
            item["library_workout_id"]
            for item in results
            if item["status"] in {"error", "conflict"}
        ]
        status = "ok"
        if failed:
            status = "partial" if len(failed) < len(results) else "error"
        return {
            "ok": not failed,
            "status": status,
            "results": results,
            "failed_object_ids": failed,
            "retry_scope": _RETRY_SCOPE if failed else None,
        }

    def remove_past(self) -> int:
        """Delete the linked workouts of units dated before today; return how many.

        Runs after a Garmin refresh. Nothing happens while the latest refresh
        could not log the SDK in, so no extra login is tried. A failure is logged
        and never fails the refresh: the links stay for the next refresh. Every
        run logs its count, zero included, and stores its time, outcome,
        removals and the links still waiting for the diagnostics (#2408); a skip
        logs its reason.
        """
        try:
            if not self._configured():
                return 0
            ready = self._write_ready()
        except Exception:  # noqa: BLE001 - the refresh outcome stays unchanged
            _LOGGER.warning(
                "Garmin past workout removal failed",
                extra={"event": "garmin_past_workout_removal_failed"},
            )
            return 0
        if not ready:
            # Counts only: the removal waits for a refresh that logs the SDK in.
            _LOGGER.info(
                "Garmin past workout removal skipped",
                extra={
                    "event": "garmin_past_workout_removal_skipped",
                    "context": {"reason": "sdk_skipped"},
                },
            )
            self._record_run(0, "skipped")
            return 0
        removed = [0]
        cleanup: dict[str, Any] | None = None
        failed = False
        try:
            cleanup = self._cleanup_state()
            if self._due_links() or not cleanup["done"]:
                operation = (
                    self._gate.operation() if self._gate is not None else nullcontext()
                )
                with operation, self._lock, self._sdk_session() as client:
                    # A push takes this lock; a local edit does not, so each
                    # removal checks its unit again right before it.
                    past, gone = self._past_links(), self._gone_links()
                    # The gone units keep their own share of the attempts, so
                    # past links Garmin keeps refusing never starve them.
                    reserved = min(len(gone), _PAST_REMOVAL_ATTEMPTS // 2)
                    used = self._remove_links(
                        client, past, removed, _PAST_REMOVAL_ATTEMPTS - reserved
                    )
                    self._remove_links(
                        client, gone, removed, _PAST_REMOVAL_ATTEMPTS - used
                    )
                    if not cleanup["done"]:
                        self._remove_unlinked(client, cleanup, removed)
        except Exception:  # noqa: BLE001 - the refresh outcome stays unchanged
            failed = True
            _LOGGER.warning(
                "Garmin past workout removal failed",
                extra={"event": "garmin_past_workout_removal_failed"},
            )
        if cleanup is not None:
            self._record_run(removed[0], "failed" if failed else "ok")
        if failed and not removed[0]:
            return 0
        # Logged on every run, zero included, so a quiet run is visible (#2408).
        _LOGGER.info(
            "Garmin past workouts removed",
            extra={
                "event": "garmin_past_workouts_removed",
                "context": {"count": removed[0]},
            },
        )
        return removed[0]

    def auto_send(self) -> int:
        """Send the units Garmin waits for inside the horizon; return how many.

        Runs after a Garmin refresh and its removal (athlete decision
        2026-12-01, #4456), through the explicit push with the units' stored
        hashes: at most 7 sends per run and 28 per local day, the units with
        fewer failed attempts today first, then the nearest day. A unit a local
        check refuses uses no send. These wait: a unit a plan check flags for an
        illness or dated within the days of a reported illness, one a recorded
        activity completed today, one removed from Garmin on purpose, one that
        failed twice today, and one that kept failing on earlier days (it waits
        1, 2, 4 ... days). A failure is logged and never fails the refresh;
        every run stores counts only.
        """
        if self._auto_candidates is None:
            return 0
        state: dict[str, Any] = {"sent": 0, "attempts": {}}
        counts: dict[str, Any] = {"skipped": {}}
        outcome = "ok"
        try:
            state = self._auto_state()
            if not self._configured():
                return 0
            if not self._write_ready():
                outcome = "skipped"
            else:
                entries = self._auto_entries(state, counts["skipped"])
                if entries:
                    operation = (
                        self._gate.operation()
                        if self._gate is not None
                        else nullcontext()
                    )
                    room = min(_AUTO_PER_RUN, _AUTO_PER_DAY - state["sent"])
                    with operation, self._lock:
                        results = self._run(entries, auto=True, limit=room)
                    self._tally_auto(state, results, counts)
        except Exception:  # noqa: BLE001 - the refresh outcome stays unchanged
            outcome = "failed"
            _LOGGER.warning(
                "Garmin automatic workout send failed",
                extra={"event": "garmin_auto_send_failed"},
            )
        sent = sum(counts.get(key, 0) for key in ("created", "updated", "reconciled"))
        if "day" in state:  # an unread state is never overwritten
            self._save_auto(
                {
                    **state,
                    "sent": state["sent"] + sent,
                    "last_run_at": self._now().astimezone(UTC).isoformat(),
                    "last_outcome": outcome,
                    "last": counts,
                }
            )
        _LOGGER.info(
            "Garmin workouts sent automatically",
            extra={
                "event": "garmin_auto_send",
                "context": {"count": sent, "outcome": outcome},
            },
        )
        return sent

    def _auto_entries(
        self, state: dict[str, Any], skipped: dict[str, int]
    ) -> list[dict[str, Any]]:
        """Every unit the run may send, fewer failed attempts today first, then
        the nearest day; why the others wait. The run's budget counts only the
        units that pass the push's own checks."""
        assert self._auto_candidates is not None
        units = self._auto_candidates()
        left_off = self._prune_left_off(units)
        illness = self._illness_unit_ids()
        completed = self._completed_unit_ids()
        attempts = state["attempts"]
        today = self._today()
        entries: list[dict[str, Any]] = []
        units = sorted(
            units,
            key=lambda unit: (
                attempts.get(str(unit.get("local_id") or ""), 0),
                str(unit.get("date") or ""),
            ),
        )
        for unit in units:
            local_id = str(unit.get("local_id") or "")
            reason = _wait_reason(
                unit,
                (
                    ("left_off", local_id in left_off),
                    ("illness", local_id in illness),
                    ("completed", local_id in completed),
                    ("failed_today", attempts.get(local_id, 0) >= _AUTO_ATTEMPTS),
                    ("backoff", _backing_off(state["backoff"].get(local_id), today)),
                ),
            )
            if reason is None:
                entries.append(
                    {
                        "library_workout_id": local_id,
                        "expected_payload_hash": unit.get("payload_hash"),
                    }
                )
            elif reason != "none":
                skipped[reason] = skipped.get(reason, 0) + 1
        return entries

    def _tally_auto(
        self,
        state: dict[str, Any],
        results: list[dict[str, Any]],
        counts: dict[str, Any],
    ) -> None:
        """Count each result by its action; a failure uses one of the unit's
        attempts of the day, a unit an outage left untried none. A unit that
        used its attempts today waits longer each further day it does; a send
        ends that."""
        skipped = counts["skipped"]
        for item in results:
            key = str(item.get("action") or "updated")
            local_id = item["library_workout_id"]
            if item.get("error") == _STOPPED:
                key = "stopped"
            elif item["status"] in {"error", "conflict"}:
                key = "failed"
                _count_failure(state, local_id)
            elif key in {"waits", "budget"}:
                reason = "left_off" if key == "waits" else "budget"
                skipped[reason] = skipped.get(reason, 0) + 1
                continue
            elif key in {"created", "updated", "reconciled"}:
                state["backoff"].pop(local_id, None)
            counts[key] = counts.get(key, 0) + 1

    def _auto_state(self) -> dict[str, Any]:
        """Today's sends and attempts; a new local day starts from zero."""
        day = self._today().isoformat()
        with self._database_manager().unit_of_work() as db:
            raw = _KEY_VALUES.get(db, AUTO_SEND_KEY)
        try:
            value = json.loads(raw or "{}")
        except TypeError, ValueError:
            value = {}
        value = value if isinstance(value, dict) else {}
        attempts = value.get("attempts")
        sent = value.get("sent")
        backoff = value.get("backoff")
        if value.get("day") != day:
            attempts, sent = {}, 0
        return {
            **value,
            "day": day,
            "sent": sent if isinstance(sent, int) and not isinstance(sent, bool) else 0,
            "attempts": dict(attempts) if isinstance(attempts, dict) else {},
            "backoff": dict(backoff) if isinstance(backoff, dict) else {},
        }

    def _prune_left_off(self, units: list[dict[str, Any]]) -> set[str]:
        """The units removed on purpose, without those no live unit from today
        on holds any more (#4456)."""
        live = {str(unit.get("local_id") or "") for unit in units}
        with self._database_manager().unit_of_work() as db:
            marks = _left_off_ids(db)
            if marks - live:
                _KEY_VALUES.set(db, AUTO_OFF_KEY, json.dumps(sorted(marks & live)))
        return marks & live

    def _save_auto(self, state: dict[str, Any]) -> None:
        try:
            with self._database_manager().unit_of_work() as db:
                _KEY_VALUES.set(db, AUTO_SEND_KEY, json.dumps(state))
        except Exception:  # noqa: BLE001 - a status write never fails the refresh
            _LOGGER.warning(
                "Garmin automatic send state not stored",
                extra={"event": "garmin_auto_send_state_failed"},
            )

    def own_cleanup(self) -> None:
        """Run the asked check or the confirmed clean-up after a refresh (#4456).

        It needs the SDK login of the latest refresh; a failure is logged and
        never fails the refresh, and the confirmed ids wait for the next one.
        """
        if self._own_cleanup is None:
            return
        try:
            if not (
                self._configured()
                and self._write_ready()
                and self._own_cleanup.pending()
            ):
                return
            operation = (
                self._gate.operation() if self._gate is not None else nullcontext()
            )
            with operation, self._lock, self._sdk_session() as client:
                self._own_cleanup.run(client)
        except Exception:  # noqa: BLE001 - the refresh outcome stays unchanged
            _LOGGER.warning(
                "Garmin own workout clean-up failed",
                extra={"event": "garmin_own_cleanup_failed"},
            )

    def _record_run(self, removed: int, outcome: str) -> None:
        """Store the run's time, outcome and removals, and the links still waiting."""
        try:
            state = self._cleanup_state()
            self._save_cleanup(
                {
                    **state,
                    "removed": state["removed"] + removed,
                    "last_run_at": self._now().astimezone(UTC).isoformat(),
                    "last_outcome": outcome,
                    # The links the removal itself takes, gone units' too (#4456).
                    "pending": len(self._due_links()),
                }
            )
        except Exception:  # noqa: BLE001 - a status write never fails the refresh
            _LOGGER.warning(
                "Garmin past workout removal state not stored",
                extra={"event": "garmin_past_workout_state_failed"},
            )

    def _past_links(self) -> list[tuple[str, str | None, str | None]]:
        """(unit id, workout id, schedule id) of linked units before today, oldest first."""
        with self._database_manager().unit_of_work() as db:
            rows = planning_store.garmin_links_until(
                db,
                GARMIN,
                RemoteEntityKind.PLANNED_UNIT.value,
                # Inclusive: the day before today is the last one.
                (self._today() - timedelta(days=1)).isoformat(),
            )
        return [
            (str(row["local_id"]), row["remote_id"], row["remote_external_id"])
            for row in rows
        ]

    def _due_links(self) -> list[tuple[str, str | None, str | None]]:
        """The past links, then those of units deleted, archived or moved beyond
        the horizon (athlete decision 2026-12-01, #4456), nearest day first."""
        return [*self._past_links(), *self._gone_links()]

    def _gone_links(self) -> list[tuple[str, str | None, str | None]]:
        """The links of units deleted, archived or moved beyond the horizon that
        are not past ones, nearest day first."""
        links = []
        past = {local_id for local_id, _workout, _schedule in self._past_links()}
        with self._database_manager().unit_of_work() as db:
            for local_id in removable_after_refresh(db, self._today()):
                link = _REMOTE_LINKS.get(
                    db, RemoteEntityKind.PLANNED_UNIT, local_id, GARMIN
                )
                if link is not None and local_id not in past:
                    links.append((local_id, link.remote_id, link.remote_external_id))
        return links

    def _remove_links(
        self,
        client: Any,
        links: list[tuple[str, str | None, str | None]],
        removed: list[int],
        attempts: int,
    ) -> int:
        """Remove up to one batch with at most ``attempts`` attempts; return
        how many it used.

        A refused workout keeps its link and uses an attempt but no removal slot,
        so a few refusals never block the later workouts and many never turn into
        a burst of requests. A unit edited since the list was read (moved back
        inside the horizon, restored) is skipped. An outage stops the run and is
        logged by the caller.
        """
        used = 0
        for local_id, workout_id, schedule_id in links:
            if removed[0] >= _PAST_REMOVAL_BATCH or used >= attempts:
                break
            with self._database_manager().unit_of_work() as db:
                due = due_after_refresh(db, local_id, self._today())
            if not due:
                continue
            used += 1
            try:
                self._discard(client, workout_id, schedule_id)
            except AppError:
                continue  # Garmin refused this one; the next refresh tries again
            with self._database_manager().unit_of_work() as db:
                _REMOTE_LINKS.delete(
                    db, RemoteEntityKind.PLANNED_UNIT, local_id, GARMIN
                )
            removed[0] += 1
        return used

    def _remove_unlinked(
        self, client: Any, state: dict[str, Any], removed: list[int]
    ) -> None:
        """Remove the app's old workouts no unit of today or later uses, once.

        A workout counts as the app's only by its description's first line. The
        ids read as someone else's are remembered, so the bounded reads move on;
        a pass that reaches the end of the list finishes the removal for good.
        """
        today = self._today()
        keep = self._upcoming_workout_ids(today) | _scheduled_from(client, today)
        checked = set(state["checked"])
        reads = 0
        finished = False
        try:
            for workout_id in _strength_workout_ids(client):
                if workout_id in keep or workout_id in checked:
                    continue
                if removed[0] >= _PAST_REMOVAL_BATCH or reads >= _CLEANUP_READS:
                    break
                reads += 1
                if self._remove_if_own(client, workout_id):
                    removed[0] += 1
                else:
                    checked.add(workout_id)
            else:
                finished = True
        finally:
            # A Garmin outage keeps what this pass already read.
            self._save_cleanup({**state, "done": finished, "checked": sorted(checked)})

    def _remove_if_own(self, client: Any, workout_id: str) -> bool:
        """Delete one workout if the app sent it; False for another's or a refused one.

        A refused workout is not retried forever: the finished pass leaves it.
        """
        try:
            if not _app_created(_call(client.get_workout_by_id, workout_id)):
                return False
            _call(client.delete_workout, workout_id)
        except _Missing:
            pass
        except AppError:
            return False
        with self._database_manager().unit_of_work() as db:
            db.execute(
                "DELETE FROM remote_links WHERE provider=? AND entity_kind=? "
                "AND remote_id=?",
                (GARMIN, RemoteEntityKind.PLANNED_UNIT.value, workout_id),
            )
        return True

    def _upcoming_workout_ids(self, today: date) -> set[str]:
        """Workouts linked to a stored unit dated today or later."""
        with self._database_manager().unit_of_work() as db:
            return planning_store.garmin_remote_ids_from(
                db, GARMIN, RemoteEntityKind.PLANNED_UNIT.value, today.isoformat()
            )

    def _cleanup_state(self) -> dict[str, Any]:
        with self._database_manager().unit_of_work() as db:
            raw = _KEY_VALUES.get(db, APP_WORKOUT_CLEANUP_KEY)
        try:
            value = json.loads(raw or "{}")
        except TypeError, ValueError:
            value = {}
        if not isinstance(value, dict):
            value = {}
        checked = value.get("checked")
        removed = value.get("removed")
        last_run = value.get("last_run_at")
        return {
            "done": value.get("done") is True,
            "checked": [str(item) for item in checked]
            if isinstance(checked, list)
            else [],
            "removed": removed
            if isinstance(removed, int) and not isinstance(removed, bool)
            else 0,
            "last_run_at": last_run if isinstance(last_run, str) else None,
        }

    def _save_cleanup(self, state: dict[str, Any]) -> None:
        with self._database_manager().unit_of_work() as db:
            _KEY_VALUES.set(db, APP_WORKOUT_CLEANUP_KEY, json.dumps(state))

    def _run(
        self,
        requested: list[dict[str, Any]],
        *,
        auto: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        results: dict[str, dict[str, Any]] = {}
        prepared: list[_Prepared] = []
        zones_for = self._run_zones() if self._run_zones else _no_zones
        for item in requested:
            outcome = self._prepare(item, zones_for, auto=auto)
            if isinstance(outcome, _Prepared):
                prepared.append(outcome)
            else:
                results[item["library_workout_id"]] = outcome
        # Only units that passed the local checks take one of the ``limit`` sends.
        if limit is not None:
            for unit in prepared[limit:]:
                results[unit.local_id] = {
                    "library_workout_id": unit.local_id,
                    "status": "skipped",
                    "action": "budget",
                }
            prepared = prepared[:limit]
        if prepared:
            self._library = None
            with self._sdk_session() as client:
                self._write_all(client, prepared, results)
        return [results[item["library_workout_id"]] for item in requested]

    def _write_all(
        self,
        client: Any,
        prepared: list[_Prepared],
        results: dict[str, dict[str, Any]],
    ) -> None:
        stopped = False
        for unit in prepared:
            if stopped:
                results[unit.local_id] = _error_result(unit.local_id, _STOPPED)
                continue
            try:
                results[unit.local_id] = (
                    self._remove(client, unit)
                    if unit.remove
                    else self._push(client, unit)
                )
            except _StopRun as exc:
                stopped = True
                results[unit.local_id] = _error_result(
                    unit.local_id, _removal_context(unit, str(exc))
                )
            except Exception as exc:  # noqa: BLE001 - isolate each selected unit
                results[unit.local_id] = _error_result(
                    unit.local_id,
                    _removal_context(unit, self._redact(str(exc))[:500]),
                )

    def _prepare(
        self, item: dict[str, Any], zones_for: _ZonesFor, *, auto: bool = False
    ) -> _Prepared | dict[str, Any]:
        local_id = item["library_workout_id"]
        if item.get("remove"):
            if self._link(local_id) is None:
                return _already_removed(local_id)
            return _Prepared(local_id, None, True)
        with self._database_manager().unit_of_work() as db:
            row = planning_store.planned_unit_row(db, local_id)
            remembered = remembered_exercises(db)
            # Read again under the lock: a removal on purpose may have landed.
            waits = auto and local_id in _left_off_ids(db)
        if waits:
            return {
                "library_workout_id": local_id,
                "status": "skipped",
                "action": "waits",
            }
        if not row or row["tombstone"]:
            return _error_result(local_id, "Einheit nicht gefunden", "conflict")
        if not planned_units.plan_push_hash_matches(
            row["payload"], item["expected_payload_hash"]
        ):
            return _error_result(local_id, "Seit der Vorschau geändert", "conflict")
        try:
            unit = json.loads(row["payload"] or "{}")
            plan_date, document = self._document(unit, remembered, zones_for)
        except (AppError, GarminStrengthMappingError, TypeError, ValueError) as exc:
            return _error_result(local_id, self._redact(str(exc))[:500])
        return _Prepared(
            local_id,
            planned_units.plan_push_payload_hash(row["payload"]),
            False,
            plan_date,
            _with_unit_token(document, local_id),
            garmin_fingerprint(unit, remembered),
            run_document_digest(document),
            auto,
        )

    def _document(
        self, unit: Any, remembered: Mapping[str, GarminExercise], zones_for: _ZonesFor
    ) -> tuple[str, dict[str, Any]]:
        if (
            not isinstance(unit, dict)
            or unit.get("local_deleted")
            or unit.get("archived")
        ):
            raise ValueError("Die Einheit ist gelöscht oder archiviert.")
        sport, _environment = planned_sport_environment(unit)
        if sport not in (Sport.STRENGTH, Sport.RUN):
            raise ValueError(
                "Nur Kraft- und Laufeinheiten können an Garmin gesendet werden."
            )
        plan_date = str(unit.get("date") or "")[:10]
        try:
            day = date.fromisoformat(plan_date)
        except ValueError:
            raise ValueError("Die Einheit hat kein gültiges Datum.") from None
        if day < self._today():
            raise ValueError("Vergangene Einheiten werden nicht an Garmin gesendet.")
        if beyond_garmin_horizon(plan_date, self._today()):
            raise ValueError(
                f"Garmin bekommt nur die nächsten {GARMIN_HORIZON_DAYS} Tage."
            )
        if sport is Sport.RUN:
            return plan_date, run_document(unit, *zones_for(unit))
        exercises = strength_structure.normalize_structure(
            unit.get("strength_structure"), stored=True
        )
        if not exercises:
            raise ValueError(NO_STRUCTURE_MESSAGE)
        document = strength_workout(
            name=str(unit.get("name") or ""),
            description=f"{WORKOUT_MARKER}\n{strength_structure.render(exercises)}",
            exercises=exercises,
            remembered=remembered,
        )
        return plan_date, document

    def _link(self, local_id: str) -> RemoteLink | None:
        with self._database_manager().unit_of_work() as db:
            return _REMOTE_LINKS.get(
                db, RemoteEntityKind.PLANNED_UNIT, local_id, GARMIN
            )

    def _push(self, client: Any, unit: _Prepared) -> dict[str, Any]:
        assert unit.document is not None
        link = self._link(unit.local_id)
        workout_id = link.remote_id if link else None
        created = False
        action = "updated"
        schedule_id = link.remote_external_id if link else None
        if workout_id and not self._update_linked(
            client, unit, workout_id, schedule_id
        ):
            if unit.auto:
                return self._left_off(unit.local_id)
            workout_id = schedule_id = None
        if not workout_id:
            workout_id, action = self._upload(client, unit)
            created = action == "created"
        # Link the workout at once, so a failure below never leads to a
        # duplicate upload on the next push.
        self._save_link(unit, workout_id, schedule_id, None)
        if not self._verified(client, workout_id, unit.document):
            self._drop_broken(client, unit, workout_id, schedule_id, created=created)
        # A schedule an earlier push made without confirming its id is reused.
        existing = (
            None
            if created or schedule_id
            else _scheduled_on(client, workout_id, unit.plan_date)
        )
        if schedule_id:
            self._discard(client, None, schedule_id)
            self._save_link(unit, workout_id, None, None)
        schedule_id = (
            existing
            or _schedule_id(_call(client.schedule_workout, workout_id, unit.plan_date))
            or _scheduled_on(client, workout_id, unit.plan_date)
        )
        if schedule_id is None:
            # Without the id a later push could not move this entry; the push
            # stays incomplete instead of reporting success.
            raise AppError(
                502,
                "Garmin hat den Termin ohne Termin-ID bestätigt; bitte den "
                "Garmin-Kalender prüfen, bevor erneut gesendet wird.",
                reason="garmin_schedule_unconfirmed",
            )
        self._save_link(unit, workout_id, schedule_id, unit.fingerprint)
        return {
            "library_workout_id": unit.local_id,
            "status": "synced",
            "remote_id": workout_id,
            "date": unit.plan_date,
            "action": action,
        }

    def _update_linked(
        self, client: Any, unit: _Prepared, workout_id: str, schedule_id: str | None
    ) -> bool:
        """Update the linked workout; False when Garmin no longer has it, after
        its schedule is gone too, so nothing of the old one stays."""
        try:
            _call(client.update_workout, workout_id, unit.document)
        except _Missing:
            self._discard(client, workout_id, schedule_id)
            return False
        return True

    def _upload(self, client: Any, unit: _Prepared) -> tuple[str, str]:
        """A new workout for an unlinked unit, or the one an earlier upload whose
        answer was lost left (``reconciled``), never a second one."""
        assert unit.document is not None
        if workout_id := self._reconcile(client, unit):
            _call(client.update_workout, workout_id, unit.document)
            return workout_id, "reconciled"
        return _workout_id(_call(client.upload_workout, unit.document)), "created"

    def _reconcile(self, client: Any, unit: _Prepared) -> str | None:
        """The unlinked Garmin workout an earlier upload of this unit left, found
        by its token line among the same name and sport: one whose listed
        description names it at once, else at most 3 read, newest first."""
        assert unit.document is not None
        token = unit_token(unit.local_id)
        name = unit.document.get("workoutName")
        sport = (unit.document.get("sportType") or {}).get("sportTypeKey")
        with self._database_manager().unit_of_work() as db:
            linked = {
                str(link.remote_id)
                for link in _REMOTE_LINKS.list_for_provider(
                    db, GARMIN, RemoteEntityKind.PLANNED_UNIT
                )
                if link.remote_id
            }
        if self._library is None:
            self._library = _library_rows(client)
        rows = sorted(
            (
                row
                for row in self._library
                if row.get("workoutName") == name
                and (row.get("sportType") or {}).get("sportTypeKey") == sport
                and str(row["workoutId"]) not in linked
            ),
            key=_newest_first,
        )
        for row in rows:
            if _names_unit(row, token):
                return str(row["workoutId"])
        for workout_id in [str(row["workoutId"]) for row in rows][:_RECONCILE_READS]:
            try:
                saved = _call(client.get_workout_by_id, workout_id)
            except _Missing:
                continue
            if _names_unit(saved, token):
                return workout_id
        return None

    def _left_off(self, local_id: str) -> dict[str, Any]:
        """A linked workout deleted in Garmin Connect: unlink it and leave the
        unit off the automatic send until the athlete sends it again."""
        with self._database_manager().unit_of_work() as db:
            # One transaction: a link gone without its mark would be uploaded again.
            _REMOTE_LINKS.delete(db, RemoteEntityKind.PLANNED_UNIT, local_id, GARMIN)
            _mark_left_off(db, local_id, True)
        return {
            "library_workout_id": local_id,
            "status": "synced",
            "action": "left_off",
        }

    @staticmethod
    def _discard(client: Any, workout_id: str | None, schedule_id: str | None) -> None:
        """Unschedule and delete a linked workout; one already gone is fine."""
        for method, remote_id in (
            (client.unschedule_workout, schedule_id),
            (client.delete_workout, workout_id),
        ):
            if remote_id:
                try:
                    _call(method, remote_id)
                except _Missing:
                    pass

    def _save_link(
        self,
        unit: _Prepared,
        workout_id: str,
        schedule_id: str | None,
        payload_hash: str | None,
    ) -> None:
        """Store the workout and schedule ids; the fingerprint only once fully pushed."""
        with self._database_manager().unit_of_work() as db:
            if payload_hash and unit.run_digest:
                _KEY_VALUES.set(db, run_sent_key(unit.local_id), unit.run_digest)
            if payload_hash and not unit.auto:
                # Any explicit send (week sync, Coach, MCP) ends a removal on
                # purpose, in the transaction that completes it (#4456).
                _mark_left_off(db, unit.local_id, False)
            _REMOTE_LINKS.upsert(
                db,
                RemoteLink(
                    entity_kind=RemoteEntityKind.PLANNED_UNIT,
                    local_id=unit.local_id,
                    provider=GARMIN,
                    sync_state=RemoteLinkState.SYNCED,
                    remote_id=workout_id,
                    remote_external_id=schedule_id,
                    baseline_hash=payload_hash,
                    last_synced_at=self._now().astimezone(UTC).isoformat(),
                ),
            )

    @staticmethod
    def _verified(client: Any, workout_id: str, document: dict[str, Any]) -> bool:
        """Whether the saved workout kept every sent exercise or run step."""
        saved = _call(client.get_workout_by_id, workout_id)
        if not isinstance(saved, dict):
            return False
        if (document.get("sportType") or {}).get("sportTypeKey") == "running":
            return comparable_steps(saved) == comparable_steps(document)
        return exercise_steps_match(saved, document)

    def _drop_broken(
        self,
        client: Any,
        unit: _Prepared,
        workout_id: str,
        schedule_id: str | None,
        *,
        created: bool,
    ) -> None:
        """Keep a blanked workout off the watch, then report the failure.

        A new workout is deleted again; an updated one is unscheduled so its
        planned day shows no broken steps, and the next push updates it.
        """
        try:
            if created:
                _call(client.delete_workout, workout_id)
                with self._database_manager().unit_of_work() as db:
                    _REMOTE_LINKS.delete(
                        db, RemoteEntityKind.PLANNED_UNIT, unit.local_id, GARMIN
                    )
            elif schedule_id:
                _call(client.unschedule_workout, schedule_id)
                self._save_link(unit, workout_id, None, None)
        except _Missing:
            pass
        except Exception:  # noqa: BLE001 - the verification error is reported
            _LOGGER.warning(
                "Garmin workout cleanup failed",
                extra={"event": "garmin_workout_cleanup_failed"},
            )
        raise AppError(
            502,
            "Garmin hat das Workout nicht vollständig übernommen; nichts terminiert.",
            reason="garmin_workout_verification_failed",
        )

    def _remove(self, client: Any, unit: _Prepared) -> dict[str, Any]:
        link = self._link(unit.local_id)
        if link is None:
            return _already_removed(unit.local_id)
        self._discard(client, link.remote_id, link.remote_external_id)
        with self._database_manager().unit_of_work() as db:
            _REMOTE_LINKS.delete(
                db, RemoteEntityKind.PLANNED_UNIT, unit.local_id, GARMIN
            )
            # A unit the automatic send would take again was removed on purpose
            # ("Aus Garmin entfernen"); a leftover's removal is no such choice.
            row = planning_store.planned_unit_row(db, unit.local_id)
            payload = (
                parse_payload(row["payload"]) if row and not row["tombstone"] else None
            )
            on_purpose = (
                isinstance(payload, dict)
                and not (payload.get("local_deleted") or payload.get("archived"))
                and pushable_fingerprint(
                    payload, remembered_exercises(db), self._today()
                )[0]
                is not None
            )
            if on_purpose:
                _mark_left_off(db, unit.local_id, True)
        # "synced" is the job store's success state; "action" tells the cases apart.
        return {
            "library_workout_id": unit.local_id,
            "status": "synced",
            "action": "removed",
        }


class _Missing(Exception):
    """The addressed Garmin object no longer exists."""


def _call(method: Callable[..., Any], *args: Any) -> Any:
    try:
        return method(*args)
    except AppError:
        raise
    except Exception as exc:
        if _not_found(exc):
            raise _Missing() from exc
        raise _remote_failure(exc) from exc


def _no_zones(
    unit: Mapping[str, Any],
) -> tuple[ZoneSettings | None, Mapping[str, Any] | None]:
    return None, stored_cap(unit)


def _workout_id(saved: Any) -> str:
    value = saved.get("workoutId") if isinstance(saved, dict) else None
    if (
        isinstance(value, bool)
        or not isinstance(value, int | str)
        or not str(value).strip()
    ):
        raise _StopRun("Garmin hat keine Workout-ID zurückgegeben.")
    return str(value)


def _schedule_id(saved: Any) -> str | None:
    if not isinstance(saved, dict):
        return None
    for key in ("workoutScheduleId", "scheduleId", "id"):
        value = saved.get(key)
        if (
            not isinstance(value, bool)
            and isinstance(value, int | str)
            and str(value).strip()
        ):
            return str(value)
    return None


def _app_created(workout: Any) -> bool:
    """Whether this app sent the workout: its description's first line is the marker."""
    if not isinstance(workout, dict):
        return False
    lines = str(workout.get("description") or "").splitlines()
    return bool(lines) and lines[0].strip() == WORKOUT_MARKER


def _names_unit(workout: Any, token: str) -> bool:
    """Whether this app sent the workout for the unit ``token`` names."""
    lines = str((workout or {}).get("description") or "").splitlines()
    return _app_created(workout) and lines[-1].strip() == token


def _newest_first(row: dict[str, Any]) -> tuple[int, str]:
    """Garmin numbers workouts in upload order: the newest first."""
    workout_id = str(row["workoutId"])
    return (-int(workout_id) if workout_id.isdigit() else 0, workout_id)


def _count_failure(state: dict[str, Any], local_id: str) -> None:
    """One failed attempt today; the one that uses the last attempt of the day
    makes the unit wait one more day than on its previous failing day."""
    state["attempts"][local_id] = state["attempts"].get(local_id, 0) + 1
    if state["attempts"][local_id] == _AUTO_ATTEMPTS:
        days = (state["backoff"].get(local_id) or {}).get("days", 0)
        state["backoff"][local_id] = {"days": days + 1, "last": state["day"]}


def _backing_off(entry: Any, today: date) -> bool:
    """Whether a unit that kept failing still waits: 1, 2, 4 ... days after
    its last failing day."""
    if not isinstance(entry, dict):
        return False
    try:
        last = date.fromisoformat(str(entry.get("last")))
        days = int(entry.get("days") or 0)
    except TypeError, ValueError:
        return False
    return days > 1 and today < last + timedelta(days=2 ** (days - 1))


def _wait_reason(
    unit: Mapping[str, Any], checks: tuple[tuple[str, bool], ...]
) -> str | None:
    """Why the automatic send leaves a unit: ``none`` when Garmin does not wait
    for it, ``blocked`` when it cannot be sent, else the first check that holds."""
    if not (unit.get("push_pending") or {}).get(GARMIN):
        return "blocked" if (unit.get("push_blocked") or {}).get(GARMIN) else "none"
    return next((reason for reason, holds in checks if holds), None)


def _with_unit_token(document: dict[str, Any], local_id: str) -> dict[str, Any]:
    """The document with the unit's token as the description's last line."""
    token = unit_token(local_id)
    body = str(document.get("description") or "")
    body = body[: _DESCRIPTION_LIMIT - len(token) - 1]
    return {**document, "description": f"{body}\n{token}"}


def _left_off_ids(db: Any) -> set[str]:
    try:
        value = json.loads(_KEY_VALUES.get(db, AUTO_OFF_KEY) or "[]")
    except TypeError, ValueError:
        value = []
    return {str(item) for item in value} if isinstance(value, list) else set()


def _mark_left_off(db: Any, local_id: str, off: bool) -> None:
    marks = _left_off_ids(db)
    if (local_id in marks) != off:
        marks = marks | {local_id} if off else marks - {local_id}
        _KEY_VALUES.set(db, AUTO_OFF_KEY, json.dumps(sorted(marks)))


def _library_rows(client: Any) -> list[dict[str, Any]]:
    """The rows of the athlete's Garmin workout library, with an id."""
    rows: list[dict[str, Any]] = []
    for page in range(_CLEANUP_MAX_PAGES):
        batch = _call(client.get_workouts, page * _CLEANUP_PAGE, _CLEANUP_PAGE)
        batch = batch if isinstance(batch, list) else []
        rows.extend(
            row
            for row in batch
            if isinstance(row, dict) and row.get("workoutId") is not None
        )
        if len(batch) < _CLEANUP_PAGE:
            break
    return rows


def _strength_workout_ids(client: Any) -> list[str]:
    """The ids of the strength workouts in the athlete's Garmin library."""
    return [
        str(row["workoutId"])
        for row in _library_rows(client)
        if (row.get("sportType") or {}).get("sportTypeKey") == "strength_training"
    ]


def _scheduled_from(client: Any, today: date) -> set[str]:
    """Workouts scheduled on a day from today on: they stay."""
    last = today + timedelta(days=_CLEANUP_SCHEDULE_DAYS)
    items = _call(
        client.get_scheduled_workouts_by_period, today.isoformat(), last.isoformat()
    )
    owners: set[str] = set()
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        workout = item.get("workout")
        workout = workout if isinstance(workout, dict) else {}
        owner = item.get("workoutId") or workout.get("workoutId")
        if owner is not None:
            owners.add(str(owner))
    return owners


def _scheduled_on(client: Any, workout_id: str, day: str) -> str | None:
    """Find this workout's schedule id on ``day`` in Garmin's calendar."""
    items = _call(client.get_scheduled_workouts_by_period, day, day)
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        workout = item.get("workout")
        workout = workout if isinstance(workout, dict) else {}
        owner = item.get("workoutId") or workout.get("workoutId")
        if str(owner or "") == workout_id:
            return _schedule_id(item)
    return None


def _already_removed(local_id: str) -> dict[str, Any]:
    """Nothing is linked any more, e.g. a listed leftover removed by another sync."""
    return {"library_workout_id": local_id, "status": "already_synced"}


def _removal_context(unit: _Prepared, message: str) -> str:
    """Say which write failed, since a job may mix a push with leftover removals."""
    return f"Altes Garmin-Workout nicht entfernt: {message}" if unit.remove else message


def _error_result(local_id: str, message: str, status: str = "error") -> dict[str, Any]:
    return {"library_workout_id": local_id, "status": status, "error": message}


def _entries(entries: Any) -> list[dict[str, Any]]:
    if not isinstance(entries, list) or not entries:
        raise AppError(400, "Mindestens eine Einheit muss ausgewählt werden.")
    result: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise AppError(400, "Ungültige Auswahl.", reason="invalid_job_request")
        local_id = planning_library.workout_library_entry_id(
            entry.get("library_workout_id")
        )
        if entry.get("remove") is True:
            result.append({"library_workout_id": local_id, "remove": True})
            continue
        selected = planning_library.library_bulk_request_entries(
            [entry], require_hash=True
        )[0]
        result.append(selected)
    if len({item["library_workout_id"] for item in result}) != len(result):
        raise AppError(400, "Eine Einheit darf nur einmal ausgewählt werden.")
    return result


class GarminSdkWriteSession:
    """Open one authenticated SDK client under Garmin's shared lock.

    Refreshed tokens are written back after the run, whatever its outcome.
    """

    def __init__(self, reader: Any, fixture_loader: Any, tokens: Any) -> None:
        self._reader = reader
        self._fixture_loader = fixture_loader
        self._tokens = tokens

    @contextmanager
    def __call__(self) -> Iterator[Any]:
        lock = shared_garmin_sync_lock()
        if not lock.acquire(timeout=_LOCK_WAIT_S):
            raise AppError(
                409,
                "Garmin wird gerade synchronisiert. Bitte später erneut senden.",
                reason="garmin_busy",
            )
        try:
            if self._fixture_loader.path() is not None:
                raise AppError(409, SDK_REQUIRED_MESSAGE, reason="garmin_sdk_required")
            client, login_argument = self._reader._authenticated_client(
                lambda _service, _operation, call, _details: call()
            )
            sdk = client.sdk if isinstance(client, GarminTransportClient) else client
            if sdk is None:
                raise AppError(409, SDK_REQUIRED_MESSAGE, reason="garmin_sdk_required")
            try:
                yield self._reader.counted_writes(sdk)
            finally:
                try:
                    _persist_garmin_tokens(self._tokens, sdk, login_argument)
                except Exception:  # noqa: BLE001 - keep the push outcome
                    _LOGGER.warning(
                        "Garmin token persistence failed",
                        extra={"event": "garmin_token_persist_failed"},
                    )
        finally:
            lock.release()
