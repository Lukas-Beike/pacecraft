"""Read-only macro references derived from weight and a day's training."""

from __future__ import annotations

import math
from typing import Any, Final

# Daily carbohydrate in g/kg by training load (Thomas, Erdman & Burke 2016,
# Table 1): light, moderate (about 1 h a day), high (1-3 h), very high
# (more than 4-5 h). The day's training minutes step up at 60 and 90 minutes,
# a hard day one more level, and 240 minutes are very high (#3920).
CARB_G_PER_KG: Final = ((3, 5), (5, 7), (6, 10), (8, 12))
CARB_STEP_MINUTES: Final = (60, 90)
CARB_VERY_HIGH_MINUTES: Final = 240


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _training_totals(calendar: list[Any], day: str) -> tuple[float, bool] | None:
    """The day's training minutes and whether it is hard; None when an entry
    of the day has no duration. Entries are ``training_calendar.training_day``'s
    ``{"date", "duration_s", "hard"}``."""
    minutes = 0.0
    hard = False
    for entry in calendar:
        if not isinstance(entry, dict) or entry.get("date") != day:
            continue
        duration = _number(entry.get("duration_s"))
        if duration is None:
            return None
        minutes += duration / 60
        hard = hard or entry.get("hard") is True
    return minutes, hard


def macro_ranges(
    weight: Any, calendar: Any, day: str, kcal: Any, energy_goal: str | None = None
) -> dict[str, Any]:
    """Calculate ranges; an unknown input leaves its comparison unavailable.

    With the energy goal "lose" protein is 1.6 to 2.4 g/kg (Hector & Phillips
    2018, R81), else 1.7 to 2.3 g/kg.
    """
    result: dict[str, Any] = {}
    mass = _number(weight)
    if mass:
        low, high = (160, 240) if energy_goal == "lose" else (170, 230)
        result["protein_g"] = (mass * low / 100, mass * high / 100)
        result["carbs_g"] = (mass * 3, mass * 5)
    energy = _number(kcal)
    if energy:
        result["fat_g"] = (energy * 0.2 / 9, energy * 0.3 / 9)
    if not mass or not isinstance(calendar, list):
        return result
    totals = _training_totals(calendar, day)
    if totals is None:
        return result
    minutes, hard = totals
    # Thomas, Erdman & Burke 2016, Table 1: light 3-5, about 1 h a day 5-7,
    # 1-3 h 6-10 and more than 4-5 h 8-12 g/kg (#3920).
    level = int(minutes >= CARB_STEP_MINUTES[0]) + int(minutes >= CARB_STEP_MINUTES[1])
    level = min(2, level + int(hard))
    if minutes >= CARB_VERY_HIGH_MINUTES:
        level = 3
    low, high = CARB_G_PER_KG[level]
    result["carbs_g"] = (mass * low, mass * high)
    return result
