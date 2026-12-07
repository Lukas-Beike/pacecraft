"""The Garmin workout a Garmin activity ran, and the planned unit it came from (#4797).

Garmin serves the workouts an activity was recorded from
(``/activity-service/activity/{id}/workouts``). The detail fetch stores that answer
once per fetch as a raw record (``provider_records``, kind ``activity_workouts``,
keyed by the Garmin activity id), together with the local planned unit it was
resolved to at that moment: the unit token this app writes as the last line of
every workout it sends (``pacecraft:<local id>``), else the workout id of a unit's
Garmin link. The link is resolved when stored because the app deletes its Garmin
workouts once their day has passed, with their links (#2185, #4456).

A linked activity carries the unit as its ``planned_event_id``, so every
planned-versus-done match (calendar, session details, the Coach) pairs it with that
unit instead of by day and sport. Workout names, notes and step texts come from
Garmin and are untrusted data.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final, cast

from backend.canonical.planning_fields import UNIT_TOKEN_PREFIX
from backend.canonical.vocabulary import GARMIN_ID, RemoteEntityKind
from backend.db.canonical_store import upsert_provider_record
from backend.db.planning_store import planned_unit_row, planned_unit_rows_by_ids
from backend.db.remote_links import RemoteLinkRepository

RECORD_KIND: Final = "activity_workouts"
# Raw records of this kind have no canonical mapper; the version marks the shape.
PAYLOAD_VERSION: Final = 1
# Bounds of what is stored and shown: an activity runs one workout, rarely two.
MAX_WORKOUTS: Final = 3
MAX_STEPS: Final = 100
MAX_TEXT: Final = 200
_REMOTE_LINKS: Final = RemoteLinkRepository()


def store_workouts(
    db: Any,
    garmin_activity_id: str,
    workouts: Any,
    *,
    fetched_at: str,
    observed_on: str | None,
) -> bool:
    """Store the fetched workouts of one Garmin activity; False for an unusable answer.

    An empty list is stored too: the activity ran no workout.
    """
    if not isinstance(workouts, list):
        return False
    kept = [item for item in workouts if isinstance(item, dict)][:MAX_WORKOUTS]
    upsert_provider_record(
        db,
        provider=GARMIN_ID,
        record_kind=RECORD_KIND,
        source_record_id=str(garmin_activity_id),
        payload={
            "workouts": [_workout(item) for item in kept],
            "planned_unit_id": _planned_unit_id(db, kept),
        },
        mapper_version=PAYLOAD_VERSION,
        fetched_at=fetched_at,
        now=fetched_at,
        observed_on=observed_on,
    )
    return True


def stored_links(
    db: Any, garmin_activity_ids: Iterable[str]
) -> dict[str, dict[str, Any]]:
    """The stored workout of each Garmin activity that ran one, by activity id."""
    ids = sorted({str(item) for item in garmin_activity_ids if item})
    links: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        rows = db.execute(
            "SELECT source_record_id, payload FROM provider_records "
            "WHERE provider = ? AND record_kind = ? AND state = 'active' "
            f"AND source_record_id IN ({','.join('?' * len(chunk))})",
            (GARMIN_ID, RECORD_KIND, *chunk),
        ).fetchall()
        for row in rows:
            link = _link(row["payload"])
            if link is not None:
                links[str(row["source_record_id"])] = link
    # A unit archived or deleted since names no pairing any more (#4809): the
    # session then pairs by day and sport as before.
    live = _live_unit_ids(
        db,
        [
            str(link["planned_unit_id"])
            for link in links.values()
            if "planned_unit_id" in link
        ],
    )
    for link in links.values():
        if link.get("planned_unit_id") not in live:
            link.pop("planned_unit_id", None)
    return links


def _live_unit_ids(db: Any, unit_ids: list[str]) -> set[str]:
    """The unarchived stored units among ``unit_ids``, in one read."""
    if not unit_ids:
        return set()
    live: set[str] = set()
    for row in planned_unit_rows_by_ids(db, sorted(set(unit_ids))):
        try:
            payload = json.loads(row["payload"] or "{}")
        except TypeError, ValueError:
            continue
        if (
            isinstance(payload, dict)
            and not row["tombstone"]
            and not payload.get("archived")
            and not payload.get("local_deleted")
        ):
            live.add(str(row["local_id"]))
    return live


def unlinked_ids(db: Any, garmin_activity_ids: Iterable[str]) -> set[str]:
    """The Garmin activities whose workouts were never stored: only these ask for them."""
    wanted = {str(item) for item in garmin_activity_ids if item}
    stored: set[str] = set()
    ordered = sorted(wanted)
    for start in range(0, len(ordered), 500):
        chunk = ordered[start : start + 500]
        stored.update(
            str(row["source_record_id"])
            for row in db.execute(
                "SELECT source_record_id FROM provider_records "
                "WHERE provider = ? AND record_kind = ? "
                f"AND source_record_id IN ({','.join('?' * len(chunk))})",
                (GARMIN_ID, RECORD_KIND, *chunk),
            )
        )
    return wanted - stored


def with_garmin_workouts(
    summaries: Sequence[Mapping[str, Any]], links: Mapping[str, Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Add each session's Garmin workout; its planned unit pairs it (``planned_event_id``)
    unless a provider already paired the session. Unlinked summaries stay as they are."""
    result: list[dict[str, Any]] = []
    for summary in summaries:
        garmin_id = (summary.get("record_ids") or {}).get(GARMIN_ID)
        link = links.get(str(garmin_id)) if garmin_id else None
        if link is None:
            result.append(cast(dict[str, Any], summary))
            continue
        # Lists carry name and unit; the session details read the steps.
        shown = {key: value for key, value in link.items() if key != "steps"}
        enriched = {**summary, "garmin_workout": shown}
        unit_id = link.get("planned_unit_id")
        if unit_id and not enriched.get("planned_event_id"):
            enriched["planned_event_id"] = unit_id
        result.append(enriched)
    return result


def linked_unit_ids(
    summaries: Iterable[Mapping[str, Any]],
    session_id: Any,
    known: Iterable[Mapping[str, Any]],
) -> list[str]:
    """The unit a session ran through its Garmin workout when ``known`` misses
    it, so a pairing over a day window still finds it (#4809)."""
    held = {str(unit.get("id")) for unit in known}
    for summary in summaries:
        if str(summary.get("id")) != str(session_id):
            continue
        workout = summary.get("garmin_workout")
        unit_id = workout.get("planned_unit_id") if isinstance(workout, dict) else None
        if (
            unit_id
            and summary.get("planned_event_id") == unit_id
            and unit_id not in held
        ):
            return [str(unit_id)]
    return []


def garmin_ids(summaries: Iterable[Mapping[str, Any]]) -> list[str]:
    """The Garmin activity ids of the sessions."""
    return [
        str(garmin_id)
        for summary in summaries
        if (garmin_id := (summary.get("record_ids") or {}).get(GARMIN_ID))
    ]


def _link(raw: Any) -> dict[str, Any] | None:
    """The shown link of a stored record: the first workout and its planned unit."""
    try:
        payload = json.loads(raw)
    except TypeError, ValueError:
        return None
    workouts = payload.get("workouts") if isinstance(payload, dict) else None
    if (
        not isinstance(workouts, list)
        or not workouts
        or not isinstance(workouts[0], dict)
    ):
        return None
    first = workouts[0]
    link = {
        key: first[key]
        for key in ("workout_id", "name", "sport", "steps")
        if first.get(key) not in (None, "", [])
    }
    unit_id = payload.get("planned_unit_id")
    if isinstance(unit_id, str) and unit_id:
        link["planned_unit_id"] = unit_id
    return link


def _planned_unit_id(db: Any, workouts: list[dict[str, Any]]) -> str | None:
    """The local unit the first workout was sent for, by its token, else by its link."""
    if not workouts:
        return None
    first = workouts[0]
    lines = str(first.get("description") or "").strip().splitlines()
    if lines and lines[-1].strip().startswith(UNIT_TOKEN_PREFIX):
        token = lines[-1].strip().removeprefix(UNIT_TOKEN_PREFIX)
        if token and planned_unit_row(db, token) is not None:
            return token
    workout_id = _text(first.get("workoutId"))
    if workout_id is None:
        return None
    link = _REMOTE_LINKS.get_by_remote_id(
        db, RemoteEntityKind.PLANNED_UNIT, GARMIN_ID, workout_id
    )
    return None if link is None else link.local_id


def _workout(item: Mapping[str, Any]) -> dict[str, Any]:
    """One workout in the stored shape: id, name, sport, description and steps."""
    sport = item.get("sportType")
    workout = {
        "workout_id": _text(item.get("workoutId")),
        "name": _text(item.get("workoutName")),
        "sport": _text(sport.get("sportTypeKey")) if isinstance(sport, dict) else None,
        "description": _text(item.get("description"), limit=2000),
        "steps": _steps(item.get("workoutSegments")),
    }
    return {key: value for key, value in workout.items() if value not in (None, [])}


def _steps(segments: Any) -> list[dict[str, Any]]:
    """The executed step structure, flattened in order, repeats kept as one step."""
    steps: list[dict[str, Any]] = []
    for segment in segments if isinstance(segments, list) else ():
        if isinstance(segment, dict):
            _add_steps(steps, segment.get("workoutSteps"))
    return steps[:MAX_STEPS]


def _add_steps(steps: list[dict[str, Any]], items: Any) -> None:
    for item in items if isinstance(items, list) else ():
        if len(steps) >= MAX_STEPS:
            return
        if not isinstance(item, dict):
            continue
        step = {
            "type": _key(item.get("stepType"), "stepTypeKey"),
            "end": _key(item.get("endCondition"), "conditionTypeKey"),
            "end_value": _number(item.get("endConditionValue")),
            "target": _key(item.get("targetType"), "workoutTargetTypeKey"),
            "target_low": _number(item.get("targetValueOne")),
            "target_high": _number(item.get("targetValueTwo")),
            "repeat": _number(item.get("numberOfIterations")),
            "exercise_category": _text(item.get("category")),
            "exercise": _text(item.get("exerciseName")),
            "weight": _number(item.get("weightValue")),
        }
        steps.append({k: v for k, v in step.items() if v is not None})
        _add_steps(steps, item.get("workoutSteps"))


def _key(value: Any, name: str) -> str | None:
    return _text(value.get(name)) if isinstance(value, dict) else None


def _text(value: Any, *, limit: int = MAX_TEXT) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    text = str(value).strip()
    return text[:limit] or None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)
