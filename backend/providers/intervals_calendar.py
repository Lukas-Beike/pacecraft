"""Map the athlete's Intervals.icu calendar events to planned units and races (#4866).

A ``WORKOUT`` event is a planned unit (``date``, ``start``, ``sport``,
``environment``, ``duration_s`` from ``moving_time``, ``name``, ``intensity`` in
percent from ``icu_intensity`` and ``load`` from ``icu_training_load``); a
``RACE_A``/``RACE_B``/``RACE_C`` event is a competition day (``date``, ``name``,
``priority``). Every other category (notes, holidays ...) is left out. Event text
is untrusted data: only the name is kept, as plain text cut to 200 characters.
Pure: no I/O.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date
from typing import Any, Final

from backend.canonical.stored_sports import resolve_workout_sport
from backend.canonical.vocabulary import Environment, Sport

MAX_NAME_LENGTH: Final = 200
RACE_PRIORITIES: Final = {"RACE_A": "A", "RACE_B": "B", "RACE_C": "C"}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _intensity_pct(value: Any) -> float | None:
    """The intensity in percent; a factor (at most 1.5) is scaled up."""
    number = _number(value)
    if number is None:
        return None
    return number * 100 if number <= 1.5 else number


def _event_day(event: Mapping[str, Any]) -> date | None:
    try:
        return date.fromisoformat(str(event.get("start_date_local") or "")[:10])
    except ValueError:
        return None


def map_events(events: object, start: date, end: date) -> dict[str, list[Any]]:
    """The planned workouts and races among the ``events`` of the local days
    ``start`` to ``end``."""
    workouts: list[dict[str, Any]] = []
    races: list[dict[str, Any]] = []
    for event in events if isinstance(events, list) else ():
        day = _event_day(event) if isinstance(event, Mapping) else None
        if day is None or not start <= day <= end:
            continue
        category = event.get("category")
        name = str(event.get("name") or "").strip()[:MAX_NAME_LENGTH]
        if category in RACE_PRIORITIES:
            races.append(
                {
                    "date": day.isoformat(),
                    "name": name,
                    "priority": RACE_PRIORITIES[category],
                }
            )
        elif category == "WORKOUT":
            workouts.append(_workout(event, day, name))
    return {"workouts": workouts, "races": races}


def _workout(event: Mapping[str, Any], day: date, name: str) -> dict[str, Any]:
    sport = resolve_workout_sport(event.get("type"))
    clock = str(event.get("start_date_local") or "")[11:16]
    return {
        "date": day.isoformat(),
        # Intervals.icu dates an event without a time at midnight.
        "start": clock if len(clock) == 5 and clock != "00:00" else None,
        "sport": (sport.sport if sport else Sport.OTHER).value,
        "environment": (sport.environment if sport else Environment.UNKNOWN).value,
        "duration_s": _number(event.get("moving_time")),
        "name": name,
        "intensity": _intensity_pct(event.get("icu_intensity")),
        "load": _number(event.get("icu_training_load")),
    }
