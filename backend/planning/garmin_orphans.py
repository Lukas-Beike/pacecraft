"""Garmin workouts this app sent for planned units that no longer exist.

Read-only projection over ``remote_links`` (provider ``garmin``, entity
``planned_unit``) joined to the stored units. A link is an orphan when its unit is
missing, tombstoned, archived, deleted, dated beyond the Garmin horizon (#4456),
neither a strength nor a run unit any more, or a
unit that cannot be pushed any more (no valid strength structure, an exercise
without a Garmin match, or run text without steps; a unit with an unreadable payload is damaged, not an orphan), so
the workout and schedule it names would stay in Garmin Connect for good. Only
linked ids are ever listed; a Garmin workout without a link is never a
candidate. The explicit Garmin sync removes the listed orphans; the removal
after each Garmin refresh takes those of a missing, hidden or later-moved unit
(``removable_after_refresh``, athlete decision 2026-12-01, #4456).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any, Final

from backend.canonical.vocabulary import ProviderId, RemoteEntityKind, Sport
from backend.db import planning_store
from backend.planning.exercise_mappings import remembered_exercises
from backend.planning.leftovers import MAX_CLEANUP, GarminOrphan, cap, nearest_first
from backend.planning.push_state import beyond_garmin_horizon, pushable_fingerprint
from backend.planning.repository import parse_payload
from backend.planning.sport import planned_sport_environment
from backend.providers.garmin_strength_workout import GarminExercise

_UNKNOWN_NAME: Final = "Gelöschte Einheit"


def _label(payload: Any) -> tuple[str, str]:
    if not isinstance(payload, dict):
        return _UNKNOWN_NAME, ""
    name = str(payload.get("name") or "").strip()[:120] or _UNKNOWN_NAME
    day = str(payload.get("date") or "")[:10]
    try:
        date.fromisoformat(day)
    except ValueError:
        day = ""
    return name, day


def _orphan_kind(
    row: Any, payload: Any, remembered: Mapping[str, GarminExercise], today: date
) -> str | None:
    """``gone`` for a missing, hidden or later-moved unit, ``blocked`` for a live
    unit that can no longer be sent, None for no orphan."""
    if row["unit_id"] is None or row["tombstone"]:
        return "gone"
    if not isinstance(payload, dict):
        # An unreadable payload is a damaged unit, not a deleted one.
        return None
    if payload.get("local_deleted") or payload.get("archived"):
        return "gone"
    if beyond_garmin_horizon(payload.get("date"), today):
        return "gone"
    sport, _environment = planned_sport_environment(payload)
    if sport not in (Sport.STRENGTH, Sport.RUN):
        return "blocked"
    # A live unit that is blocked (empty or unmappable structure, run text
    # without steps) can no longer replace its pushed workout, which would stay
    # on the watch.
    return "blocked" if pushable_fingerprint(payload, remembered)[0] is None else None


def _orphans(db: Any, today: date, kinds: frozenset[str]) -> list[GarminOrphan]:
    """Every orphan of ``kinds``, nearest day first."""
    orphans: list[GarminOrphan] = []
    remembered = remembered_exercises(db)
    for row in planning_store.garmin_link_rows(
        db, ProviderId.GARMIN.value, RemoteEntityKind.PLANNED_UNIT.value
    ):
        payload = parse_payload(row["payload"])
        if _orphan_kind(row, payload, remembered, today) in kinds:
            name, day = _label(payload)
            orphans.append(GarminOrphan(row["link_id"], name, day))
    return nearest_first(orphans, today, lambda item: item.date)


def find_orphans(
    db: Any, today: date, *, limit: int | None = MAX_CLEANUP
) -> tuple[list[GarminOrphan], int]:
    """Return up to ``limit`` orphans, nearest day first, and the total count."""
    ordered = _orphans(db, today, frozenset({"gone", "blocked"}))
    return cap(ordered, limit), len(ordered)


def due_after_refresh(db: Any, local_id: str, today: date) -> bool:
    """Whether the removal after a refresh still takes this one unit's
    linked workout: its day has passed, or it is gone or beyond the horizon.
    Read again right before each removal, since local edits take no lock."""
    row = planning_store.planned_unit_row(db, local_id)
    if row is None or row["tombstone"]:
        return True
    payload = parse_payload(row["payload"])
    if not isinstance(payload, dict):
        return False  # a damaged unit is neither past nor gone
    if payload.get("local_deleted") or payload.get("archived"):
        return True
    day = str(payload.get("date") or "")[:10]
    return bool(day) and (day < today.isoformat() or beyond_garmin_horizon(day, today))


def removable_after_refresh(db: Any, today: date) -> list[str]:
    """Unit ids whose linked workout the refresh removes: the unit is missing,
    deleted, archived or moved beyond the horizon, nearest day first. A live
    unit that only became unsendable keeps its workout for the athlete's sync."""
    return [item.local_id for item in _orphans(db, today, frozenset({"gone"}))]


def removal_entries(orphans: list[GarminOrphan]) -> list[dict[str, Any]]:
    """The ``remove`` entries of a Garmin plan_push job for these orphans."""
    return [{"library_workout_id": item.local_id, "remove": True} for item in orphans]
