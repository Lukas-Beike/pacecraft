"""Garmin Connect's strength totals per exercise for the planning brief (#4801).

The daily set reads ``get_exercise_stats`` for the last 28 days and stores the answer
raw as the section ``exercise_stats``: per day ``calendarDate`` and
``exerciseSummaries`` (``category``, ``subCategory``, ``totalSets``, ``totalReps``,
``totalVolume``, ``maxWeight``, ``totalTimeInSeconds``). This module derives the
read-only brief entry from the stored section at read time: no table, no write, no
I/O. The values are as Garmin reports them; their weight unit is not verified.
Garmin's text is untrusted data.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Final

SECTION: Final = "exercise_stats"
SOURCE: Final = "Garmin Connect"
DAYS: Final = 28
# As many exercises and days per exercise as the executed top sets of the brief show.
MAX_EXERCISES: Final = 10
MAX_SESSIONS: Final = 6
_TOTALS: Final = (
    ("sets", "totalSets"),
    ("reps", "totalReps"),
    ("volume", "totalVolume"),
    ("max_weight", "maxWeight"),
    ("seconds", "totalTimeInSeconds"),
)
_NAME_LENGTH: Final = 40


def exercise_stats(rows: Any, today: date) -> dict[str, Any] | None:
    """Per exercise (``category/subCategory``) the newest days of the last 28 with
    their totals, and the heaviest weight of the whole window; the exercises come
    newest first, capped like the executed top sets."""
    start = (today - timedelta(days=DAYS - 1)).isoformat()
    found: dict[str, dict[str, Any]] = {}
    for row in sorted(
        (item for item in rows if isinstance(item, dict))
        if isinstance(rows, list)
        else (),
        key=lambda item: str(item.get("calendarDate")),
        reverse=True,
    ):
        day = str(row.get("calendarDate"))[:10]
        if not start <= day <= today.isoformat():
            continue
        for item in row.get("exerciseSummaries") or ():
            if isinstance(item, dict) and item.get("category"):
                _add_day(found, day, item)
    if not found:
        return None
    return {
        "source": SOURCE,
        "days": DAYS,
        "exercises": list(found.values())[:MAX_EXERCISES],
    }


def _add_day(found: dict[str, dict[str, Any]], day: str, item: dict[str, Any]) -> None:
    name = str(item["category"]).strip()[:_NAME_LENGTH]
    if item.get("subCategory"):
        name += "/" + str(item["subCategory"]).strip()[:_NAME_LENGTH]
    entry = found.setdefault(name, {"exercise": name, "days": []})
    totals = {
        label: value
        for label, key in _TOTALS
        if isinstance(value := item.get(key), int | float)
        and not isinstance(value, bool)
    }
    # The heaviest weight counts every day of the window, not only the shown ones.
    if "max_weight" in totals:
        entry["max_weight"] = max(totals["max_weight"], entry.get("max_weight", 0))
    if len(entry["days"]) < MAX_SESSIONS:
        entry["days"].append({"date": day, **totals})
