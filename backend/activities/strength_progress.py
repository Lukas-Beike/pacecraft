"""Executed strength progression for planning: the recent top sets per exercise.

From the completed activity summaries (their ``strength_sets``), each exercise
lists its last sessions, newest first, with the number of sets and the top set
(heaviest weight with its reps). Exercises are keyed by their provider code, else
their category. No estimated 1RM: that would need a released method card.

``hard_sets`` (M15, #4589) counts the weekly hard sets per body region from the
same summaries and compares them with the planned set count. No I/O.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, timedelta
from typing import Any, Final

from backend.activities.strength_sets import planned_category
from backend.athlete.local_date import iso_date_prefix
from backend.canonical.vocabulary import ExerciseCategory

MAX_SESSIONS: Final = 6
MAX_EXERCISES: Final = 10
SOURCE: Final = (
    "Executed strength sets of completed sessions (Garmin exercise sets, else the "
    "FIT set messages); top set = heaviest weight with its reps, or the most "
    "reps for an exercise without weight; never added to endurance load"
)
METHOD: Final = "strength-hard-sets-v1"
METHOD_VERSION: Final = 1
HARD_SETS_SOURCE: Final = (
    "Derived value, not measured: every executed working set of completed strength "
    "sessions counts as a hard set (no per-set effort is recorded), by the body "
    "region of its Garmin exercise category; planned sets from the planned units' "
    "strength_structure (planned warm-up sets excluded); card M15"
)
# Garmin exercise category -> body region (card M15). A category in no list, and an
# unrecognized set, goes to the "other" bucket and is named in the result.
HARD_SET_REGIONS: Final = {
    "legs": (
        ExerciseCategory.SQUAT,
        ExerciseCategory.DEADLIFT,
        ExerciseCategory.LUNGE,
        ExerciseCategory.LEG_CURL,
        ExerciseCategory.CALF_RAISE,
        ExerciseCategory.HIP_RAISE,
        ExerciseCategory.HIP_SWING,
        ExerciseCategory.HIP_STABILITY,
        ExerciseCategory.OLYMPIC_LIFT,
        ExerciseCategory.PLYO,
    ),
    "push": (
        ExerciseCategory.BENCH_PRESS,
        ExerciseCategory.PUSH_UP,
        ExerciseCategory.SHOULDER_PRESS,
        ExerciseCategory.LATERAL_RAISE,
        ExerciseCategory.FLYE,
        ExerciseCategory.TRICEPS_EXTENSION,
    ),
    "pull": (
        ExerciseCategory.PULL_UP,
        ExerciseCategory.ROW,
        ExerciseCategory.CURL,
        ExerciseCategory.SHRUG,
        ExerciseCategory.HYPEREXTENSION,
    ),
    "core": (
        ExerciseCategory.CORE,
        ExerciseCategory.CRUNCH,
        ExerciseCategory.SIT_UP,
        ExerciseCategory.PLANK,
        ExerciseCategory.LEG_RAISE,
        ExerciseCategory.CHOP,
    ),
}
OTHER_REGION: Final = "other"
# Sets of this category are warm-up sets: not counted, only reported.
WARM_UP_CATEGORY: Final = ExerciseCategory.WARM_UP.value
_REGION_OF: Final = {
    category.value: region
    for region, categories in HARD_SET_REGIONS.items()
    for category in categories
}
MAX_UNMAPPED_NAMES: Final = 10


def strength_progress(
    completed: Iterable[Mapping[str, Any]],
    *,
    max_sessions: int | None = MAX_SESSIONS,
    max_exercises: int | None = MAX_EXERCISES,
    planned_units: Iterable[Mapping[str, Any]] = (),
    weeks: Sequence[date] = (),
) -> dict[str, Any]:
    """The last sessions per exercise, newest exercises first.

    The planning brief keeps its caps; Analyse › Kraft (#3764) lifts them
    (None) for its window. With ``weeks`` (Mondays) the result also carries the
    weekly ``hard_sets`` of those weeks against the planned units' sets.
    """
    completed = list(completed)
    result = _top_sets(completed, max_sessions, max_exercises)
    if weeks:
        result["hard_sets"] = hard_sets(completed, planned_units, weeks)
    return result


def _monday(value: Any) -> date | None:
    try:
        day = date.fromisoformat(iso_date_prefix(value))
    except ValueError:
        return None
    return day - timedelta(days=day.weekday())


def _name(value: Any) -> str:
    return str(value or "").strip()[:40]


def hard_sets(
    completed: Iterable[Mapping[str, Any]],
    planned_units: Iterable[Mapping[str, Any]],
    weeks: Sequence[date],
    *,
    mapping: bool = False,
) -> dict[str, Any]:
    """Hard sets per ISO week and body region, done against planned (#4589).

    ``weeks`` are Mondays. Done: the active sets of each completed session in the
    week (``strength_sets.by_category``), by the region of their category; warm-up
    category sets are reported apart, uncounted. Planned: the sets of each
    planned unit's ``strength_structure`` in the week (a per-side exercise twice,
    warm-up sets not included). Unmapped categories and exercises count in
    ``other`` and are named under ``unmapped``. ``mapping`` adds the category
    table for the UI.
    """
    rows: dict[date | None, dict[str, Any]] = {week: _week_row(week) for week in weeks}
    for row in completed:
        found = rows.get(_monday(row.get("started_at_local")))
        if found is not None and isinstance(row.get("strength_sets"), Mapping):
            _add_done(found, row["strength_sets"])
    for unit in planned_units:
        found = rows.get(_monday(unit.get("date") or unit.get("starts_at_local")))
        if found is not None:
            _add_planned(found, unit.get("strength_structure"))
    result: dict[str, Any] = {
        "method": METHOD,
        "source": HARD_SETS_SOURCE,
        "regions": [*HARD_SET_REGIONS, OTHER_REGION],
        "weeks": [
            {**row, "unmapped": sorted(row["unmapped"])[:MAX_UNMAPPED_NAMES]}
            for row in rows.values()
        ],
    }
    if mapping:
        result["mapping"] = {
            region: [category.value for category in categories]
            for region, categories in HARD_SET_REGIONS.items()
        } | {"warmup_excluded": [WARM_UP_CATEGORY]}
    return result


def _week_row(week: date) -> dict[str, Any]:
    return {
        "week_start": week.isoformat(),
        "done": dict.fromkeys((*HARD_SET_REGIONS, OTHER_REGION), 0),
        "planned": dict.fromkeys((*HARD_SET_REGIONS, OTHER_REGION), 0),
        "warmup_sets": 0,
        "unmapped": set(),
    }


def _add_done(row: dict[str, Any], summary: Mapping[str, Any]) -> None:
    by_category = summary.get("by_category")
    for category, reps in (
        by_category if isinstance(by_category, Mapping) else {}
    ).items():
        sets = len(reps) if isinstance(reps, Sequence) else 0
        if category == WARM_UP_CATEGORY:
            row["warmup_sets"] += sets
            continue
        region = _REGION_OF.get(category, OTHER_REGION)
        row["done"][region] += sets
        if region == OTHER_REGION and sets:
            row["unmapped"].add(_name(category))
    unrecognized = summary.get("unrecognized_sets")
    if isinstance(unrecognized, int) and unrecognized > 0:
        row["done"][OTHER_REGION] += unrecognized
        row["unmapped"].update(
            _name(exercise.get("name")) or ExerciseCategory.OTHER.value
            for exercise in summary.get("exercises") or ()
            if exercise.get("category") in (None, ExerciseCategory.OTHER.value)
        )


def _add_planned(row: dict[str, Any], structure: Any) -> None:
    for item in structure if isinstance(structure, list) else ():
        if isinstance(item, Mapping):
            _add_planned_exercise(row, item)


def _add_planned_exercise(row: dict[str, Any], item: Mapping[str, Any]) -> None:
    try:
        sets = int(item.get("sets") or 0) * (2 if item.get("per_side") else 1)
    except TypeError, ValueError:
        return
    category = planned_category(item)
    if category is not None and category.value == WARM_UP_CATEGORY:
        return
    region = _REGION_OF.get(category.value) if category else None
    row["planned"][region or OTHER_REGION] += sets
    if region is None and sets:
        row["unmapped"].add(_name(category.value if category else item.get("name")))


def _top_sets(
    completed: Iterable[Mapping[str, Any]],
    max_sessions: int | None,
    max_exercises: int | None,
) -> dict[str, Any]:
    rows = sorted(
        (row for row in completed if isinstance(row.get("strength_sets"), Mapping)),
        key=lambda row: str(row.get("started_at_local") or ""),
        reverse=True,
    )
    exercises: dict[str, dict[str, Any]] = {}
    for row in rows:
        day = iso_date_prefix(row.get("started_at_local"))
        for exercise in row["strength_sets"].get("exercises") or ():
            key = exercise.get("name") or exercise.get("category")
            if not key:
                continue
            entry = exercises.setdefault(
                key,
                {
                    "exercise": key,
                    "category": exercise.get("category"),
                    "leg": exercise.get("leg"),
                    "sessions": [],
                },
            )
            sessions = entry["sessions"]
            if (max_sessions is None or len(sessions) < max_sessions) and (
                not sessions or sessions[-1]["date"] != day
            ):
                sessions.append(
                    {
                        "date": day,
                        "sets": exercise.get("sets"),
                        "top_kg": exercise.get("top_kg"),
                        "top_reps": exercise.get("top_reps"),
                    }
                )
    return {"source": SOURCE, "exercises": list(exercises.values())[:max_exercises]}
