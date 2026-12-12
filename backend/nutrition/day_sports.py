"""The sessions behind one day's Sport value, for the diary's energy card and MCP (#4946).

The prices are the ones ``energy_inputs`` already summed into ``sport_kcal``;
nothing is priced again here. A priced session's kcal are rounded so that they
add up to the rounded day sum, as the card shows it.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any

from backend.canonical.labels import sport_label_de
from backend.nutrition.energy_inputs import SessionCost


def _label(sport: str) -> str:
    try:
        return sport_label_de(sport)
    except ValueError:
        return sport or "Sport"


def _clock(minutes: float) -> str:
    whole = int(minutes)
    return f"{whole // 60 % 24:02d}:{whole % 60:02d}"


def day_sports(costs: Iterable[SessionCost], day: date) -> list[dict[str, Any]]:
    """The day's priced sessions by start time: sport, its German label, local
    start ``HH:MM`` (None without a time), duration in minutes, net kcal (None
    when unpriced) and the M11 method that priced it."""
    own = sorted(
        (cost for cost in costs if cost.day == day),
        key=lambda cost: (cost.span is None, cost.span[0] if cost.span else 0.0),
    )
    kcals = [None if cost.kcal is None else round(cost.kcal) for cost in own]
    # With every session priced the card's Sport value is their rounded sum.
    if own and None not in kcals:
        whole = [kcal or 0 for kcal in kcals]
        whole[whole.index(max(whole))] += round(
            sum(cost.kcal or 0.0 for cost in own)
        ) - sum(whole)
        kcals = list(whole)
    return [
        {
            "sport": cost.sport,
            "label": _label(cost.sport),
            "start": _clock(cost.span[0]) if cost.span else None,
            "duration_min": round(cost.duration_s / 60) if cost.duration_s else None,
            "kcal": kcal,
            "method": cost.method,
        }
        for cost, kcal in zip(own, kcals, strict=True)
    ]
