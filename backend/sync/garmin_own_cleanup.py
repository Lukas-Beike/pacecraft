"""The one-time clean-up of the app's own surplus Garmin workouts (#4456).

The athlete asks for a check in the Garmin card; the next Garmin refresh reads
the workout library and the calendar (read-only) and sorts the workouts this app
sent, told by the first description line "Pacecraft": the one linked workout per
live unit inside the 14-day horizon is kept ("geplant"); the others are surplus,
split into past ("vergangen"), a second copy of a unit ("doppelt") and the rest
("ohne Einheit"). Workouts without the marker are never surplus; those that look
like Intervals.icu uploads of the same units (same name and scheduled day) are
only counted. The card shows counts; the ids stay here.

Only "N entfernen" for a check younger than 24 hours confirms exactly that
check's ids. Each later Garmin refresh removes at most 20 of them, each checked
again first (still there, the marker, not the linked workout of a live unit
inside the horizon): its calendar entries are unscheduled one by one, then the
workout is deleted and any link to it dropped. It goes on without a new
confirmation until none is left, then checks again at once. A check asked for
while a clean-up runs never adds to the confirmed set (athlete decisions
2026-12-01); the athlete can stop a running clean-up, and a clean-up without
progress for 24 hours lets a new check run and its confirmation replace it.

The check reads at most 60 workout details per refresh and goes on with the
next refreshes: workouts whose listed description shows the marker come first,
and the ids read as not the app's are remembered across checks. The calendar is
read in slices of at most 90 days.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from itertools import takewhile
from typing import Any

from backend.canonical.vocabulary import ProviderId, RemoteEntityKind
from backend.db import DatabaseManager, planning_store
from backend.db.remote_links import RemoteLinkRepository
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError
from backend.planning.push_state import beyond_garmin_horizon
from backend.planning.repository import parse_payload
from backend.sync.garmin_strength_push import (
    WORKOUT_MARKER,
    _app_created,
    _call,
    _library_rows,
    _Missing,
    _schedule_id,
    _StopRun,
)

OWN_CLEANUP_KEY = "garmin_own_cleanup"
_GARMIN = ProviderId.GARMIN.value
_KEY_VALUES = KeyValueRepository(lambda: datetime.now(UTC).isoformat())
_REMOTE_LINKS = RemoteLinkRepository()
_SPORTS = frozenset({"strength_training", "running"})
# Detail reads per refresh; a check goes on with the next refreshes.
_CHECK_READS = 60
_CALENDAR_BACK = 365
_CALENDAR_AHEAD = 90
_CALENDAR_SLICE = 90
# Hours without progress after which a clean-up counts as stalled.
_STALL_HOURS = 24
_PER_RUN = 20
# Refusals before a workout leaves the clean-up, and in a row before a run stops.
_REFUSALS = 3
_CONFIRM_HOURS = 24
_TOKEN = "pacecraft:"
# A workout the check could not read: gone, or refused by Garmin.
_UNREAD: Any = object()
# What a refresh writes back; a stop or a new confirmation bumps the generation.
_RUN_FIELDS = (
    "confirmed",
    "removed",
    "refused",
    "progress_at",
    "scan",
    "not_own",
    "check",
    "requested",
)
# The most rows the library list returns (``_library_rows``: 10 pages of 100).
_LIBRARY_CAP = 1000


class GarminOwnCleanup:
    """Check, confirm and remove the app's surplus Garmin workouts."""

    def __init__(
        self,
        *,
        database_manager: Callable[[], DatabaseManager],
        today: Callable[[], date],
        now: Callable[[], datetime],
    ) -> None:
        self._database_manager = database_manager
        self._today = today
        self._now = now

    # The card: requests and counts.

    def view(self) -> dict[str, Any]:
        """Counts only, for the Garmin card."""
        state = self._state()
        live = self._live_links()
        confirmed = state.get("confirmed") or []
        check = state.get("check") or {}
        counts = check.get("counts") or {}
        surplus = sum(counts.values())
        # A stalled clean-up shows a newer check, whose confirmation replaces it.
        running = bool(confirmed) and not (check and surplus and self._stalled(state))
        status = _status(
            running, bool(state.get("requested")), check, surplus, self._fresh(check)
        )
        return {
            "status": status,
            "planned": len(live),
            "horizon_days": 14,
            "check_id": check.get("id") if status == "preview" else None,
            "surplus": surplus,
            "counts": counts,
            "intervals_copies": check.get("intervals_copies", 0),
            # Progress: the confirmed ids already handled, of all confirmed.
            "done": state.get("total", 0) - len(confirmed),
            "removed": state.get("removed", 0),
            "total": state.get("total", 0),
        }

    def cancel(self) -> dict[str, Any]:
        """Stop a running clean-up: the workouts not handled yet stay."""
        state = self._state()
        state.update(confirmed=[], total=0, removed=0, refused={})
        # A refresh running now drops what it would write over this.
        state["generation"] = _generation(state) + 1
        self._save(state)
        return self.view()

    def request_check(self) -> dict[str, Any]:
        """Ask the next Garmin refresh for a check; a running clean-up keeps
        its confirmed set and the check follows it."""
        state = self._state()
        state["requested"] = True
        self._save(state)
        return self.view()

    def confirm(self, check_id: Any) -> dict[str, Any]:
        """Confirm exactly the surplus of the check ``check_id``."""
        state = self._state()
        check = state.get("check") or {}
        # A stalled clean-up gives way to a new check's confirmation.
        if state.get("confirmed") and not self._stalled(state):
            raise AppError(
                409,
                "Die Bereinigung läuft noch.",
                reason="garmin_cleanup_running",
            )
        if (
            not isinstance(check_id, str)
            or check_id != check.get("id")
            or not self._fresh(check)
            or not check.get("surplus")
        ):
            raise AppError(
                409,
                "Diese Prüfung ist nicht mehr gültig; bitte neu prüfen.",
                reason="garmin_cleanup_stale",
            )
        state.update(
            confirmed=list(check["surplus"]),
            total=len(check["surplus"]),
            removed=0,
            refused={},
            requested=False,
            progress_at=self._now().astimezone(UTC).isoformat(),
            generation=_generation(state) + 1,
        )
        # The check is used up: only a new one can be confirmed again.
        state.pop("check", None)
        self._save(state)
        return self.view()

    def pending(self) -> bool:
        """Whether the next Garmin refresh has work here."""
        state = self._state()
        return bool(state.get("confirmed") or state.get("requested"))

    # The refresh: inside the push service's lock and SDK session.

    def run(self, client: Any) -> None:
        """Remove a batch of the confirmed ids, or check when asked; a finished
        clean-up checks again at once."""
        state = self._state()
        start = (_generation(state), bool(state.get("requested")))
        checking = bool(state.get("requested")) and self._stalled(state)
        if state.get("confirmed") and not checking:
            try:
                self._remove_batch(client, state, start[0])
            finally:
                # A Garmin outage keeps what this batch already removed; an
                # emptied set asks for its check before anything can fail.
                if not state["confirmed"]:
                    state["requested"] = True
                self._save_run(state, start)
            if state["confirmed"]:
                return
            # The check this run just asked for is its own, not a new request.
            start = (start[0], True)
        if state.get("requested"):
            try:
                self._check_step(client, state)
            finally:
                self._save_run(state, start)

    def _save_run(self, state: dict[str, Any], start: tuple[int, bool]) -> None:
        """Store what a refresh changed, unless the athlete stopped or replaced
        the clean-up meanwhile; a check asked for meanwhile stays asked."""
        generation, asked = start
        with self._database_manager().unit_of_work() as db:
            current = _parse_state(_KEY_VALUES.get(db, OWN_CLEANUP_KEY))
            if _generation(current) != generation:
                return
            merged = dict(current)
            for key in _RUN_FIELDS:
                if key in state:
                    merged[key] = state[key]
                else:
                    merged.pop(key, None)
            if current.get("requested") and not asked:
                merged["requested"] = True
            _KEY_VALUES.set(db, OWN_CLEANUP_KEY, json.dumps(merged))

    def _remove_batch(
        self, client: Any, state: dict[str, Any], generation: int
    ) -> None:
        """Handle up to 20 confirmed workouts. One Garmin refuses goes to the
        end and leaves after 3 refusals; 3 refusals in a row end the run; a stop
        or a new confirmation meanwhile ends it after the workout in flight."""
        keep = {remote_id for remote_id, _day in self._live_links().values()}
        schedules = _schedules(client, self._today())
        refused = state.setdefault("refused", {})
        in_row = 0
        batch = takewhile(
            lambda _workout: _generation(self._state()) == generation,
            list(state["confirmed"])[:_PER_RUN],
        )
        for workout_id in batch:
            try:
                if workout_id not in keep and self._remove_one(
                    client, workout_id, schedules.get(workout_id, [])
                ):
                    state["removed"] = state.get("removed", 0) + 1
            except _StopRun:
                # An outage: this id goes behind the others for the next run.
                state["confirmed"].remove(workout_id)
                state["confirmed"].append(workout_id)
                raise
            except AppError:
                # An outage (no AppError) leaves the id where it is.
                state["confirmed"].remove(workout_id)
                refused[workout_id] = refused.get(workout_id, 0) + 1
                if refused[workout_id] < _REFUSALS:
                    state["confirmed"].append(workout_id)
                in_row += 1
                if in_row >= _REFUSALS:
                    break
                continue
            state["confirmed"].remove(workout_id)
            state["progress_at"] = self._now().astimezone(UTC).isoformat()
            in_row = 0

    def _remove_one(
        self, client: Any, workout_id: str, entries: list[tuple[str, str]]
    ) -> bool:
        """Unschedule each calendar entry, then delete the workout; False when
        it is gone already or not the app's (left alone)."""
        try:
            # A refused read raises: never deleted blind, retried up to 3 times.
            if not _app_created(_call(client.get_workout_by_id, workout_id)):
                return False
        except _Missing:
            return False
        for schedule_id, _day in entries:
            try:
                _call(client.unschedule_workout, schedule_id)
            except _Missing:
                pass
        try:
            _call(client.delete_workout, workout_id)
        except _Missing:
            pass
        with self._database_manager().unit_of_work() as db:
            link = _REMOTE_LINKS.get_by_remote_id(
                db, RemoteEntityKind.PLANNED_UNIT, _GARMIN, workout_id
            )
            if link is not None:
                _REMOTE_LINKS.delete(
                    db, RemoteEntityKind.PLANNED_UNIT, link.local_id, _GARMIN
                )
        return True

    def _check_step(self, client: Any, state: dict[str, Any]) -> None:
        """Read up to 60 workout details of the library (read-only) and sort
        them; the next refresh goes on where this one stopped. The check is
        complete only when the library list was not capped and every detail
        could be read."""
        today = self._today()
        live = self._live_links()
        kept = {remote_id for remote_id, _day in live.values()}
        units = self._unit_days()
        schedules = _schedules(client, today)
        rows = _library_rows(client)
        scan = state.get("scan") or {
            "seen": [],
            "counts": {"vergangen": 0, "doppelt": 0, "ohne_einheit": 0},
            "surplus": [],
            "copies": 0,
            "unread": 0,
        }
        seen = set(scan["seen"])
        not_own = set(state.get("not_own") or [])
        budget = [_CHECK_READS]
        finished = True
        try:
            # A listed description that shows the marker needs no detail read.
            for row in sorted(rows, key=lambda item: not _app_created(item)):
                workout_id = str(row["workoutId"])
                sport = (row.get("sportType") or {}).get("sportTypeKey")
                if workout_id in seen or workout_id in kept or sport not in _SPORTS:
                    continue
                days = [day for _s, day in schedules.get(workout_id, [])]
                saved = self._read(client, row, not_own, scan, budget)
                if saved is None:
                    finished = False
                    break
                seen.add(workout_id)
                if saved is not _UNREAD:
                    _sort(row, saved, days, (today, live, units), scan, not_own)
        finally:
            # An outage keeps what this refresh already read.
            scan["seen"] = sorted(seen)
            state["not_own"] = sorted(not_own)
            state["scan"] = scan
        if not finished:
            return
        state.pop("scan", None)
        state["requested"] = False
        state["check"] = {
            "id": uuid.uuid4().hex,
            "checked_at": self._now().astimezone(UTC).isoformat(),
            "counts": scan["counts"],
            "surplus": scan["surplus"],
            "complete": len(rows) < _LIBRARY_CAP and not scan["unread"],
            "intervals_copies": scan["copies"],
        }

    # State and local reads.

    def _live_links(self) -> dict[str, tuple[str, str]]:
        """unit id -> (workout id, day) of the live units inside the horizon."""
        today = self._today()
        with self._database_manager().unit_of_work() as db:
            links = {
                link.local_id: str(link.remote_id)
                for link in _REMOTE_LINKS.list_for_provider(
                    db, _GARMIN, RemoteEntityKind.PLANNED_UNIT
                )
                if link.remote_id
            }
            rows = planning_store.planned_unit_rows_by_ids(db, sorted(links))
        live: dict[str, tuple[str, str]] = {}
        for row in rows:
            payload = parse_payload(row["payload"])
            day = str((payload or {}).get("date") or "")[:10]
            if (
                isinstance(payload, dict)
                and not row["tombstone"]
                and not payload.get("local_deleted")
                and not payload.get("archived")
                and day >= today.isoformat()
                and not beyond_garmin_horizon(day, today)
            ):
                live[str(row["local_id"])] = (links[str(row["local_id"])], day)
        return live

    def _unit_days(self) -> dict[str, tuple[str, str]]:
        """unit id -> (name, day) of the stored live units from today on."""
        today = self._today()
        with self._database_manager().unit_of_work() as db:
            ids = [
                str(row["local_id"])
                for row in planning_store.planned_unit_rows_between(
                    db, today, today + timedelta(days=_CALENDAR_BACK)
                )
            ]
            rows = planning_store.planned_unit_rows_by_ids(db, ids) if ids else []
        units: dict[str, tuple[str, str]] = {}
        for row in rows:
            payload = parse_payload(row["payload"])
            if (
                row["tombstone"]
                or not isinstance(payload, dict)
                or payload.get("local_deleted")
            ):
                continue
            day = str(payload.get("date") or "")[:10]
            units[str(row["local_id"])] = (str(payload.get("name") or ""), day)
        return units

    @staticmethod
    def _read(
        client: Any,
        row: dict[str, Any],
        not_own: set[str],
        scan: dict[str, Any],
        budget: list[int],
    ) -> Any:
        """The workout as far as the check needs it: the listed row when it is
        known not the app's or shows its description, else one detail read of
        the refresh's budget. None when the budget is used up; ``_UNREAD``
        for one gone or refused (a refusal leaves the check incomplete)."""
        workout_id = str(row["workoutId"])
        if workout_id in not_own or "description" in row:
            return row
        if budget[0] <= 0:
            return None
        budget[0] -= 1
        try:
            return _call(client.get_workout_by_id, workout_id)
        except _Missing:
            return _UNREAD
        except AppError:
            scan["unread"] += 1
            return _UNREAD

    def _stalled(self, state: dict[str, Any]) -> bool:
        """Whether a running clean-up made no progress for 24 hours."""
        try:
            last = datetime.fromisoformat(str(state.get("progress_at")))
        except ValueError:
            return bool(state.get("confirmed"))
        return self._now() - last > timedelta(hours=_STALL_HOURS)

    def _fresh(self, check: dict[str, Any]) -> bool:
        try:
            checked = datetime.fromisoformat(str(check.get("checked_at")))
        except ValueError:
            return False
        return self._now() - checked <= timedelta(hours=_CONFIRM_HOURS)

    def _state(self) -> dict[str, Any]:
        with self._database_manager().unit_of_work() as db:
            return _parse_state(_KEY_VALUES.get(db, OWN_CLEANUP_KEY))

    def _save(self, state: dict[str, Any]) -> None:
        with self._database_manager().unit_of_work() as db:
            _KEY_VALUES.set(db, OWN_CLEANUP_KEY, json.dumps(state))


def _parse_state(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except TypeError, ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


def _generation(state: dict[str, Any]) -> int:
    value = state.get("generation")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _schedules(client: Any, today: date) -> dict[str, list[tuple[str, str]]]:
    """workout id -> [(schedule id, day)] from a year back to 90 days ahead,
    read in slices of at most 90 days; a slice Garmin refuses is left out."""
    items: list[Any] = []
    first = today - timedelta(days=_CALENDAR_BACK)
    end = today + timedelta(days=_CALENDAR_AHEAD)
    while first <= end:
        last = min(first + timedelta(days=_CALENDAR_SLICE - 1), end)
        try:
            found_items = _call(
                client.get_scheduled_workouts_by_period,
                first.isoformat(),
                last.isoformat(),
            )
        except AppError:
            found_items = []
        items.extend(found_items if isinstance(found_items, list) else [])
        first = last + timedelta(days=1)
    found: dict[str, list[tuple[str, str]]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        workout = item.get("workout")
        workout = workout if isinstance(workout, dict) else {}
        owner = item.get("workoutId") or workout.get("workoutId")
        schedule_id = _schedule_id(item)
        if owner is None or schedule_id is None:
            continue
        day = str(item.get("date") or "")[:10]
        found.setdefault(str(owner), []).append((schedule_id, day))
    return found


def _sort(
    row: dict[str, Any],
    saved: Any,
    days: list[str],
    context: tuple[date, dict[str, tuple[str, str]], dict[str, tuple[str, str]]],
    scan: dict[str, Any],
    not_own: set[str],
) -> None:
    """Count one read workout: a copy that looks like Intervals.icu's, or the
    app's own surplus by kind; remember one that is not the app's."""
    today, live, units = context
    workout_id = str(row["workoutId"])
    if workout_id in not_own or not _app_created(saved):
        not_own.add(workout_id)
        scan["copies"] += _looks_like_copy(row, days, units)
        return
    kind = _kind(saved, days, today, live, units)
    if kind is not None:
        scan["counts"][kind] += 1
        scan["surplus"].append(workout_id)


def _status(
    running: bool, requested: bool, check: dict[str, Any], surplus: int, fresh: bool
) -> str:
    """The card's state: running, checking, idle, preview, partial or clean."""
    if running:
        return "running"
    if requested:
        return "checking"
    if not check:
        return "idle"
    if surplus:
        return "preview" if fresh else "idle"
    return "partial" if check.get("complete") is False else "clean"


def _kind(
    saved: dict[str, Any],
    days: list[str],
    today: date,
    live: dict[str, tuple[str, str]],
    units: dict[str, tuple[str, str]],
) -> str | None:
    """vergangen, doppelt or ohne_einheit for an own workout that is surplus;
    None for one the next send takes over (its unit waits inside the horizon
    without a workout, so the token reconcile links it)."""
    lines = str(saved.get("description") or "").splitlines()
    token = lines[-1].strip() if len(lines) > 1 else ""
    unit = token[len(_TOKEN) :] if token.startswith(_TOKEN) else ""
    if unit in live:
        return "doppelt"
    if unit in units and not beyond_garmin_horizon(units[unit][1], today):
        return None
    if days and max(days) < today.isoformat():
        return "vergangen"
    if unit:
        return "ohne_einheit"
    name = str(saved.get("workoutName") or "")
    if any(
        live_day in days and units.get(unit_id, ("", ""))[0] == name
        for unit_id, (_workout, live_day) in live.items()
    ):
        return "doppelt"
    return "ohne_einheit"


def _looks_like_copy(
    row: dict[str, Any], days: list[str], units: dict[str, tuple[str, str]]
) -> bool:
    """A workout without the marker named and scheduled like a live unit."""
    name = str(row.get("workoutName") or "")
    return bool(name) and any(
        unit_name == name and day in days for unit_name, day in units.values()
    )


__all__ = ["OWN_CLEANUP_KEY", "WORKOUT_MARKER", "GarminOwnCleanup"]
