"""Garmin's raw once-a-day families as a small, source-labelled Coach block (#4800).

The families are stored as the provider answered (``backend/providers/garmin_daily_families.py``).
This module is pure: it reads what a family holds, keeps the few named values the
Coach can use and drops everything else. Garmin text is untrusted data, so each text
value is stripped of control characters and capped. A key that is missing or of an
unexpected type is left out, never an error. The menstrual cycle is no part of it:
it stays raw (athlete decision, #4800). Garmin's last-night HRV and weekly mean are
left out too: the canonical ``hrv`` section already supplies them with their source.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any, Final

from backend.providers.garmin_health_mapping import GARMIN_LABEL

GARMIN_DAILY_EXTRAS_SOURCE: Final = GARMIN_LABEL
EXTRA_SECTIONS: Final = (
    "hrv_readings",
    "health_status",
    "body_battery_message",
    "fitness_age",
    "weight_goal",
    "user_settings",
)
_TEXT_LIMIT: Final = 60
_LIST_LIMIT: Final = 12
_CONTROL: Final = re.compile(r"[\x00-\x1f\x7f]+")


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value if math.isfinite(value) else None


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = _CONTROL.sub(" ", value).strip()[:_TEXT_LIMIT]
    return cleaned or None


def _kept(values: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _hrv(answer: Any) -> dict[str, Any]:
    summary = _mapping(_mapping(answer).get("hrvSummary"))
    baseline = _mapping(summary.get("baseline"))
    readings = _mapping(answer).get("hrvReadings")
    return _kept(
        {
            "date": _text(summary.get("calendarDate")),
            "status": _text(summary.get("status")),
            "feedback": _text(summary.get("feedbackPhrase")),
            "last_night_5min_high": _number(summary.get("lastNight5MinHigh")),
            "baseline": _kept(
                {
                    "low_upper": _number(baseline.get("lowUpper")),
                    "balanced_low": _number(baseline.get("balancedLow")),
                    "balanced_upper": _number(baseline.get("balancedUpper")),
                }
            )
            or None,
            "reading_count": len(readings) if isinstance(readings, list) else None,
        }
    )


def _health_status(answer: Any) -> dict[str, Any]:
    body = _mapping(answer)
    metrics = body.get("metrics")
    rows = [
        _kept(
            {
                "type": _text(item.get("type")),
                "status": _text(item.get("status")),
                "value": _number(item.get("value")),
                "baseline_low": _number(item.get("baselineLowerLimit")),
                "baseline_high": _number(item.get("baselineUpperLimit")),
            }
        )
        for item in (metrics if isinstance(metrics, list) else [])[:_LIST_LIMIT]
        if isinstance(item, Mapping)
    ]
    return _kept(
        {
            "date": _text(body.get("calendarDate")),
            "metrics": [row for row in rows if row] or None,
            "outliers": _number(body.get("outliersCount")),
        }
    )


def _body_battery_message(answer: Any) -> dict[str, Any]:
    body = _mapping(answer)
    return _kept(
        {
            "date": _text(body.get("calendarDate")),
            "time_of_day": _text(body.get("timeOfDay")),
            "delta": _number(body.get("deltaValue")),
            "confirmed_sleep_s": _number(body.get("confirmedTotalSleepSeconds")),
        }
    )


def _fitness_age(answer: Any) -> dict[str, Any]:
    body = _mapping(answer)
    components = {
        name: _kept(
            {
                "value": _number(part.get("value")),
                "stale": part.get("stale")
                if isinstance(part.get("stale"), bool)
                else None,
            }
        )
        for name, part in _mapping(body.get("components")).items()
        if isinstance(name, str)
        and re.fullmatch(r"[A-Za-z]{1,30}", name)
        and isinstance(part, Mapping)
    }
    return _kept(
        {
            "fitness_age": _number(body.get("fitnessAge")),
            "chronological_age": _number(body.get("chronologicalAge")),
            "achievable_fitness_age": _number(body.get("achievableFitnessAge")),
            "previous_fitness_age": _number(body.get("previousFitnessAge")),
            "updated": _text(body.get("lastUpdated")),
            "components": {k: v for k, v in components.items() if v} or None,
        }
    )


def _weight_goal(answer: Any) -> dict[str, Any]:
    goals = _mapping(answer).get("userGoals")
    rows = [
        _kept(
            {
                "type": _text(item.get("userGoalType")),
                "category": _text(item.get("userGoalCategory")),
                "value": _number(item.get("goalValue")),
                "start": _text(item.get("startDate")),
                "end": _text(item.get("endDate")),
            }
        )
        for item in (goals if isinstance(goals, list) else [])[:_LIST_LIMIT]
        if isinstance(item, Mapping)
    ]
    return {"goals": [row for row in rows if row]} if any(rows) else {}


def _user_settings(answer: Any) -> dict[str, Any]:
    body = _mapping(answer)
    return _kept(
        {
            "measurement_system": _text(body.get("measurementSystem")),
            "hydration_unit": _text(body.get("hydrationMeasurementUnit")),
            "first_day_of_week": _text(
                _mapping(body.get("firstDayOfWeek")).get("dayName")
            ),
            "time_zone": _text(body.get("timeZone")),
        }
    )


_PROJECTIONS: Final = {
    "hrv_readings": _hrv,
    "health_status": _health_status,
    "body_battery_message": _body_battery_message,
    "fitness_age": _fitness_age,
    "weight_goal": _weight_goal,
    "user_settings": _user_settings,
}


def garmin_daily_extras(sections: Mapping[str, Any]) -> dict[str, Any]:
    """The projection of every stored family that yields a value, each with the
    source label; empty when none does. Nothing here is a canonical observation:
    weights and goal values keep Garmin's own unit, which Garmin does not state."""
    found: dict[str, Any] = {}
    for name, project in _PROJECTIONS.items():
        value = project(sections.get(name))
        if value:
            found[name] = value
    if not found:
        return {}
    return {
        **found,
        "source": GARMIN_DAILY_EXTRAS_SOURCE,
        "note": "Einheiten wie von Garmin gemeldet",
    }
