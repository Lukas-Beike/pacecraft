"""The series of marked control runs, grouped by route (#4590).

A control run is an easy run at a fixed heart rate on one route. The athlete marks
it on the planned unit with the tag ``control_run``; the run done for that unit
is the one the calendar pairs with it (``calendar_pairs``). An unplanned run
cannot be marked. Each point has the day, the average pace and heart rate of the
run, the pace in the heart-rate band most of the group's runs share and the air
temperature of the activity weather beside it. A value a run lacks is None.
The points are shown as they are: no fitted line, no trend, no judgement of fitness.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, Final

from backend.activities import routes
from backend.athlete.local_date import iso_date_prefix
from backend.athlete.measurements import finite_float, number
from backend.canonical.activity_summary import stored_activity_key
from backend.canonical.planning_fields import CONTROL_RUN_TAG, TAGS
from backend.canonical.stored_sports import workout_sport_from_record
from backend.canonical.vocabulary import Sport
from backend.performance.activity_read_service import calendar_pairs
from backend.performance.pace_at_hr import band_paces

METHOD: Final = "control-run-series-v1"
SERIES_DAYS: Final = 365
SCOPE: Final = (
    "Runs done for a planned unit marked control_run, as single points per route; "
    "an unplanned run cannot be marked. Pace in the heart-rate band most runs of the "
    "route share; heat, fatigue, hydration and caffeine move heart rate. No trend, "
    "no fitness claim."
)

type Run = tuple[Mapping[str, Any], Mapping[str, Any]]


def is_control_run(unit: Mapping[str, Any]) -> bool:
    """Whether a planned run carries the control-run tag and is still on the calendar."""
    tags = unit.get(TAGS)
    return (
        isinstance(tags, list)
        and CONTROL_RUN_TAG in tags
        and workout_sport_from_record(unit).sport is Sport.RUN
        and not unit.get("archived")
        and not unit.get("local_deleted")
    )


def marked_runs(
    units: Sequence[Mapping[str, Any]],
    summaries: Sequence[Mapping[str, Any]],
    today: date,
) -> tuple[list[Run], int]:
    """The (unit, run) pairs of the marked units, and the marked past units without a run.

    ``units`` are all planned units of the period, so that a marked unit shares a
    day's runs with the others exactly as the calendar does.
    """
    pairs = calendar_pairs(units, summaries)
    by_key = {stored_activity_key(summary): summary for summary in summaries}
    runs: list[Run] = []
    unpaired = 0
    for unit in units:
        if not is_control_run(unit):
            continue
        key = next((k for k in pairs.get(str(unit.get("id")), ()) if k in by_key), None)
        if key is not None:
            runs.append((unit, by_key[key]))
        elif iso_date_prefix(str(unit.get("date") or "")) < today.isoformat():
            unpaired += 1
    return runs, unpaired


def _pace_s_per_km(summary: Mapping[str, Any]) -> float | None:
    speed = number(summary.get("avg_speed_mps"))
    if speed is None or speed <= 0:
        distance = number(summary.get("distance_m"))
        seconds = number(summary.get("moving_duration_s"))
        if not distance or not seconds or distance <= 0 or seconds <= 0:
            return None
        return round(seconds / distance * 1000, 1)
    return round(1000 / speed, 1)


def _point(
    unit: Mapping[str, Any], summary: Mapping[str, Any], record: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "date": iso_date_prefix(str(summary.get("started_at_local") or "")),
        "activity_id": stored_activity_key(summary),
        "planned_unit_id": unit.get("id"),
        "distance_m": number(summary.get("distance_m")),
        "avg_hr_bpm": number(summary.get("avg_hr")),
        "avg_pace_s_per_km": _pace_s_per_km(summary),
        "band_pace_s_per_km": None,
        "temperature_c": finite_float(record.get("weather_temp_c")),
    }


def _with_band_paces(
    points: list[dict[str, Any]], profiles: Sequence[Mapping[str, Any] | None]
) -> list[int] | None:
    """Fill each point's pace in the band the latest run shares with most others."""
    latest = next(
        (
            index
            for index in range(len(points) - 1, -1, -1)
            if (profiles[index] or {}).get("status") == "ok"
        ),
        None,
    )
    if latest is None:
        return None
    others = [index for index in range(len(points)) if index != latest]
    own = profiles[latest]
    assert own is not None
    shared = band_paces(own, [profiles[index] for index in others])
    if shared is None:
        return None
    band, own_pace, paces = shared
    points[latest]["band_pace_s_per_km"] = own_pace
    for index, pace in zip(others, paces, strict=True):
        points[index]["band_pace_s_per_km"] = pace
    return band


def control_run_series(
    runs: Sequence[Run],
    records: Mapping[str, Mapping[str, Any]],
    route_index: Mapping[str, Any],
    *,
    unpaired: int = 0,
) -> dict[str, Any]:
    """The marked runs per route, oldest first; runs of no known route form their own group.

    ``records`` are the curve records of the runs by stored activity key.
    """
    groups: dict[str | None, list[tuple[dict[str, Any], Mapping[str, Any] | None]]] = {}
    labels: dict[str | None, str | None] = {}
    for unit, summary in sorted(runs, key=lambda run: _point_key(run[1])):
        key = stored_activity_key(summary)
        record = records.get(key) or {}
        block = routes.route_block(route_index, key)
        route_id = block["route_id"] if block else None
        labels[route_id] = block["label"] if block else None
        groups.setdefault(route_id, []).append(
            (_point(unit, summary, record), record.get("pace_at_hr_profile"))
        )
    series = []
    for route_id, items in groups.items():
        points = [point for point, _profile in items]
        # Runs of no known route are not one route: they get no shared band, no series.
        band = (
            None
            if route_id is None
            else _with_band_paces(points, [profile for _point, profile in items])
        )
        series.append(
            {
                "route_id": route_id,
                "label": labels[route_id],
                "heart_rate_band_bpm": band,
                "points": points,
            }
        )
    series.sort(key=lambda group: (group["route_id"] is None, group["route_id"] or ""))
    return {
        "method": METHOD,
        "tag": CONTROL_RUN_TAG,
        "unit": "s/km",
        "window_days": SERIES_DAYS,
        "scope": SCOPE,
        "routes": series,
        "marked_units_without_run": unpaired,
        "reason": None if series else _reason(unpaired),
    }


def _point_key(summary: Mapping[str, Any]) -> tuple[str, str]:
    return str(summary.get("started_at_local") or ""), stored_activity_key(summary)


def _reason(unpaired: int) -> str:
    if unpaired:
        return "Für die markierten Einheiten gibt es noch keinen gelaufenen Lauf."
    return "Keine Einheit ist als Kontrolllauf markiert."
