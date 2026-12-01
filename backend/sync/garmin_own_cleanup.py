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
2026-12-01).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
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
)

OWN_CLEANUP_KEY = "garmin_own_cleanup"
_GARMIN = ProviderId.GARMIN.value
_KEY_VALUES = KeyValueRepository(lambda: datetime.now(UTC).isoformat())
_REMOTE_LINKS = RemoteLinkRepository()
_SPORTS = frozenset({"strength_training", "running"})
_CHECK_READS = 300
_CALENDAR_BACK = 365
_CALENDAR_AHEAD = 90
_PER_RUN = 20
# Refusals before a workout leaves the clean-up, and in a row before a run stops.
_REFUSALS = 3
_CONFIRM_HOURS = 24
_TOKEN = "pacecraft:"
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
        if confirmed:
            status = "running"
        elif state.get("requested"):
            status = "checking"
        elif not check:
            status = "idle"
        elif surplus and self._fresh(check):
            status = "preview"
        elif not surplus and check.get("complete") is False:
            status = "partial"
        else:
            status = "clean" if not surplus else "idle"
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
        if state.get("confirmed"):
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
        if state.get("confirmed"):
            try:
                self._remove_batch(client, state)
            finally:
                # A Garmin outage keeps what this batch already removed; an
                # emptied set asks for its check before anything can fail.
                if not state["confirmed"]:
                    state["requested"] = True
                self._save(state)
            if state["confirmed"]:
                return
        if state.get("requested"):
            state["check"] = self._check(client)
            state["requested"] = False
            self._save(state)

    def _remove_batch(self, client: Any, state: dict[str, Any]) -> None:
        """Handle up to 20 confirmed workouts. One Garmin refuses goes to the
        end and leaves after 3 refusals; 3 refusals in a row end the run."""
        keep = {remote_id for remote_id, _day in self._live_links().values()}
        schedules = _schedules(client, self._today())
        refused = state.setdefault("refused", {})
        in_row = 0
        for workout_id in list(state["confirmed"])[:_PER_RUN]:
            try:
                if workout_id not in keep and self._remove_one(
                    client, workout_id, schedules.get(workout_id, [])
                ):
                    state["removed"] = state.get("removed", 0) + 1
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
            in_row = 0

    def _remove_one(
        self, client: Any, workout_id: str, entries: list[tuple[str, str]]
    ) -> bool:
        """Unschedule each calendar entry, then delete the workout; False when
        it is gone already or not the app's (left alone)."""
        try:
            if not _app_created(_call(client.get_workout_by_id, workout_id)):
                return False
        except _Missing:
            return False
        except AppError:
            return False  # Garmin refused the read: never deleted blind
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

    def _check(self, client: Any) -> dict[str, Any]:
        """Sort the library read-only; counts and the surplus ids."""
        today = self._today()
        live = self._live_links()
        kept = {remote_id: local_id for local_id, (remote_id, _d) in live.items()}
        units = self._unit_days()
        schedules = _schedules(client, today)
        counts = {"vergangen": 0, "doppelt": 0, "ohne_einheit": 0}
        surplus: list[str] = []
        intervals = 0
        reads = 0
        rows = _library_rows(client)
        # A capped library list or read budget leaves part of it unread.
        complete = len(rows) < _LIBRARY_CAP
        for row in rows:
            workout_id = str(row["workoutId"])
            sport = (row.get("sportType") or {}).get("sportTypeKey")
            if workout_id in kept or sport not in _SPORTS:
                continue
            days = [day for _s, day in schedules.get(workout_id, [])]
            if reads >= _CHECK_READS:
                complete = False
                break
            reads += 1
            try:
                saved = _call(client.get_workout_by_id, workout_id)
            except _Missing, AppError:
                continue
            if not _app_created(saved):
                intervals += _looks_like_copy(row, days, units)
                continue
            kind = _kind(saved, days, today, live, units)
            if kind is None:
                continue
            counts[kind] += 1
            surplus.append(workout_id)
        return {
            "id": uuid.uuid4().hex,
            "checked_at": self._now().astimezone(UTC).isoformat(),
            "counts": counts,
            "surplus": surplus,
            "complete": complete,
            "intervals_copies": intervals,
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

    def _fresh(self, check: dict[str, Any]) -> bool:
        try:
            checked = datetime.fromisoformat(str(check.get("checked_at")))
        except ValueError:
            return False
        return self._now() - checked <= timedelta(hours=_CONFIRM_HOURS)

    def _state(self) -> dict[str, Any]:
        with self._database_manager().unit_of_work() as db:
            raw = _KEY_VALUES.get(db, OWN_CLEANUP_KEY)
        try:
            value = json.loads(raw or "{}")
        except TypeError, ValueError:
            value = {}
        return value if isinstance(value, dict) else {}

    def _save(self, state: dict[str, Any]) -> None:
        with self._database_manager().unit_of_work() as db:
            _KEY_VALUES.set(db, OWN_CLEANUP_KEY, json.dumps(state))


def _schedules(client: Any, today: date) -> dict[str, list[tuple[str, str]]]:
    """workout id -> [(schedule id, day)] from a year back to 90 days ahead."""
    first = (today - timedelta(days=_CALENDAR_BACK)).isoformat()
    last = (today + timedelta(days=_CALENDAR_AHEAD)).isoformat()
    items = _call(client.get_scheduled_workouts_by_period, first, last)
    found: dict[str, list[tuple[str, str]]] = {}
    for item in items if isinstance(items, list) else []:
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
