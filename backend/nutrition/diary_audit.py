"""Likely logging mistakes of a diary period, a list only (#4922).

Deterministic rules over the period's own entries; nothing is changed and
nothing is pushed. The energy model's day status is ``energy_balance.day_status``.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final

# A meal slot is usual when this share of the logged days holds it, over at
# least USUAL_MIN_DAYS logged days; a logged day without it is listed.
USUAL_SLOT_SHARE: Final = 0.75
USUAL_MIN_DAYS: Final = 7
USUAL_SLOTS: Final = ("breakfast", "lunch", "dinner")
# An amount at least this multiple of the product's median in the period, over
# at least AMOUNT_MIN_USES uses in the same unit.
AMOUNT_FACTOR: Final = 3.0
AMOUNT_MIN_USES: Final = 3
# The same meal twice on a day within this many minutes.
DUPLICATE_MINUTES: Final = 10
# A day whose estimated kcal reach this share of its logged kcal.
ESTIMATED_SHARE: Final = 0.5
ESTIMATED_SOURCES: Final = frozenset({"coach", "photo", "voice"})
# The newest anomalies kept, so a year stays readable.
ANOMALY_LIMIT: Final = 30
MACROS: Final = ("carbs_g", "protein_g", "fat_g")


def _product(entry: Mapping[str, Any]) -> tuple[str, float, str] | None:
    """A single product's or database food's id, amount and unit."""
    basis = entry.get("nutrition_basis")
    if not isinstance(basis, Mapping):
        return None
    item = basis.get("product") or basis.get("food")
    amount, unit = basis.get("amount"), basis.get("unit")
    if (
        not isinstance(item, Mapping)
        or not isinstance(item.get("id"), str)
        or isinstance(amount, bool)
        or not isinstance(amount, (int, float))
        or amount <= 0
        or not isinstance(unit, str)
    ):
        return None
    return item["id"], float(amount), unit


def _estimated(entry: Mapping[str, Any]) -> bool:
    basis = entry.get("nutrition_basis")
    kind = basis.get("kind") if isinstance(basis, Mapping) else None
    return (
        bool(entry.get("estimate_uncertain"))
        or kind == "estimate"
        or entry.get("source") in ESTIMATED_SOURCES
    )


def _minutes(entry: Mapping[str, Any]) -> float | None:
    if not entry.get("logged_time_known", True):
        return None
    try:
        logged = datetime.fromisoformat(str(entry.get("logged_at")))
    except ValueError:
        return None
    return logged.hour * 60 + logged.minute + logged.second / 60


def _name(entry: Mapping[str, Any]) -> str:
    return str(entry.get("description") or "")[:120]


def _missing_slots(days: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    logged = [day for day in days if day.get("entries")]
    if len(logged) < USUAL_MIN_DAYS:
        return []
    found = []
    for slot in USUAL_SLOTS:
        holding = {
            day["date"]
            for day in logged
            if any(e.get("meal_type") == slot for e in day["entries"])
        }
        if len(holding) < USUAL_SLOT_SHARE * len(logged):
            continue
        found += [
            {
                "date": day["date"],
                "kind": "missing_slot",
                "meal_type": slot,
                "usual_days": len(holding),
                "logged_days": len(logged),
            }
            for day in logged
            if day["date"] not in holding
        ]
    return found


def _usual_amounts(days: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], float]:
    """Each product's median amount per unit over at least AMOUNT_MIN_USES uses."""
    uses: dict[tuple[str, str], list[float]] = defaultdict(list)
    for day in days:
        for entry in day.get("entries") or ():
            if used := _product(entry):
                uses[used[0], used[2]].append(used[1])
    return {
        key: statistics.median(amounts)
        for key, amounts in uses.items()
        if len(amounts) >= AMOUNT_MIN_USES
    }


def _large_amounts(days: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    usual = _usual_amounts(days)
    found: list[dict[str, Any]] = []
    for day in days:
        for entry in day.get("entries") or ():
            product, amount, unit = _product(entry) or ("", 0.0, "")
            median = usual.get((product, unit))
            if median is not None and amount >= AMOUNT_FACTOR * median:
                found.append(
                    {
                        "date": day["date"],
                        "kind": "amount_high",
                        "entry_id": entry.get("id"),
                        "name": _name(entry),
                        "amount": round(amount, 1),
                        "unit": unit,
                        "usual_amount": round(median, 1),
                    }
                )
    return found


def _duplicates(day: Mapping[str, Any]) -> list[dict[str, Any]]:
    found = []
    entries = [e for e in day.get("entries") or () if _minutes(e) is not None]
    for index, first in enumerate(entries):
        for second in entries[index + 1 :]:
            if (
                _name(first) == _name(second)
                and first.get("kcal") == second.get("kcal")
                and abs((_minutes(first) or 0) - (_minutes(second) or 0))
                <= DUPLICATE_MINUTES
            ):
                found.append(
                    {
                        "date": day["date"],
                        "kind": "duplicate",
                        "entry_ids": [first.get("id"), second.get("id")],
                        "name": _name(first),
                        "times": [
                            str(first.get("logged_at"))[11:16],
                            str(second.get("logged_at"))[11:16],
                        ],
                    }
                )
    return found


def _day_anomalies(day: Mapping[str, Any]) -> list[dict[str, Any]]:
    entries = day.get("entries") or ()
    found = _duplicates(day)
    found += [
        {
            "date": day["date"],
            "kind": "no_macros",
            "entry_id": e.get("id"),
            "name": _name(e),
        }
        for e in entries
        if (e.get("kcal") or 0) > 0 and all(e.get(key) is None for key in MACROS)
    ]
    total = sum(e.get("kcal") or 0 for e in entries)
    estimated = sum(e.get("kcal") or 0 for e in entries if _estimated(e))
    if total > 0 and estimated >= ESTIMATED_SHARE * total:
        found.append(
            {
                "date": day["date"],
                "kind": "estimated_share",
                "share_pct": round(100 * estimated / total),
            }
        )
    return found


def diary_anomalies(days: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The period's likely mistakes, newest day first, at most ``ANOMALY_LIMIT``.

    ``days`` are day summaries (``date`` and ``entries``) of one period; the
    usual slots and amounts come from the same period."""
    found = _missing_slots(days) + _large_amounts(days)
    for day in days:
        found += _day_anomalies(day)
    found.sort(key=lambda item: item["date"], reverse=True)
    return found[:ANOMALY_LIMIT]
