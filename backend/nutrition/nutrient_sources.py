"""Where a period's energy, carbohydrate, protein, fibre and salt come from (#4924).

The MCP client answers "where does my protein come from" from the diary's own
meals: each logged meal is split into its components (``entry_components``),
every component is keyed by its saved product or database food, and the
period's sums are ranked per nutrient. No new method and no new read: the
entries are the diary's, the values the ones the meals froze when they were
logged.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Final

from backend.db.repositories import basis_product_ids
from backend.nutrition.intake_totals import component_intake
from backend.nutrition.meal_components import entry_components
from backend.nutrition.weekly_review import validated_days

SOURCE_NUTRIENTS: Final = ("kcal", "carbs_g", "protein_g", "fiber_g", "salt_g")
# The nutrients a meal stores as totals; fibre and salt only live in the
# components' frozen snapshots, as the diary's own totals read them.
_STORED: Final = ("kcal", "carbs_g", "protein_g")
_DIGITS: Final = {"salt_g": 2}
TOP_SOURCES: Final = 10
NO_PRODUCT: Final = "ohne Produkt"
_NAME_CHARS: Final = 80


@dataclass
class _Source:
    name: str = NO_PRODUCT
    # Per meal id: the amount of this source in the meal.
    amounts: dict[str, float] = field(default_factory=dict)
    units: set[str | None] = field(default_factory=set)
    values: defaultdict[str, float] = field(default_factory=lambda: defaultdict(float))
    estimated: defaultdict[str, float] = field(
        default_factory=lambda: defaultdict(float)
    )

    def use(self, meal: str, component: Mapping[str, Any], named: bool) -> None:
        """One component of ``meal`` is this source; a product keeps the name of
        its newest meal."""
        if named:
            self.name = str(component.get("name") or "Produkt")
        self.amounts[meal] = self.amounts.get(meal, 0.0) + float(component["amount"])
        self.units.add(component.get("unit"))

    def add(self, key: str, value: float, estimated: bool) -> None:
        self.values[key] += value
        self.estimated[key] += value if estimated else 0.0


def _source_key(component: Mapping[str, Any]) -> str | None:
    """The id of the one saved product or database food a component stands for,
    None for an estimate, a manual component or a wrapped meal without one."""
    ids = basis_product_ids(component.get("nutrition_basis"))
    return next(iter(ids)) if len(ids) == 1 else None


def _values(
    entry: Mapping[str, Any], components: Sequence[Mapping[str, Any]], key: str
) -> tuple[list[float | None], float]:
    """Each component's value of ``key``, None where it is unknown, and the
    part of the meal's total no component can claim (it goes to "ohne Produkt").

    A meal stores rounded totals (kcal whole, grams to 0.1) while its components
    keep exact values, so the stored nutrients are scaled to the meal's total:
    the sums then equal the diary's. A stored total is never lost: when the
    components show nothing (their sum is 0) or one lacks the value, the whole
    total is unattributed, and a missing component value marks the meal unknown.
    A meal whose stored total is unknown contributes nothing, as in the diary's
    known totals; fibre and salt count the known components, as the diary's
    ``known_intake_totals`` do.
    """
    if key not in _STORED:
        return [component_intake(component, key) for component in components], 0.0
    total = entry.get(key)
    if total is None:
        return [None] * len(components), 0.0
    parts: list[float] = [
        component[key] for component in components if component.get(key) is not None
    ]
    if len(parts) < len(components):
        return [None] * len(components), total
    raw = sum(parts)
    if raw <= 0:
        return list(parts), total
    return [part * total / raw for part in parts], 0.0


def _rounded(key: str, value: float) -> float:
    """kcal whole, salt to 0.01 g (a meal holds a fraction of a gram), the rest to 0.1 g."""
    return round(value) if key == "kcal" else round(value, _DIGITS.get(key, 1))


def _row(
    key: str, source_id: str | None, source: _Source, total: float
) -> dict[str, Any]:
    value = source.values[key]
    # One known unit only; a component without a unit has an unknown one.
    unit = next(iter(source.units)) if len(source.units) == 1 else None
    usual = (
        statistics.median(source.amounts.values())
        if source_id is not None and unit is not None
        else None
    )
    return {
        "name": source.name[:_NAME_CHARS],
        "product_id": source_id,
        "value": _rounded(key, value),
        "share_pct": round(value / total * 100, 1),
        "meals": len(source.amounts),
        "usual_amount": None if usual is None else round(usual, 1),
        "unit": None if usual is None else unit,
        "estimated_pct": round(source.estimated.get(key, 0.0) / value * 100, 1),
    }


def _nutrient(
    key: str, sources: Mapping[str | None, _Source], unknown: int
) -> dict[str, Any]:
    ranked = sorted(
        (
            (source_id, s)
            for source_id, s in sources.items()
            if s.values.get(key, 0) > 0
        ),
        key=lambda item: (-item[1].values[key], item[1].name),
    )
    known = [s.values[key] for s in sources.values() if key in s.values]
    total = sum(known)
    return {
        "total": _rounded(key, total) if known else None,
        "meals_unknown": unknown,
        "sources": [_row(key, i, s, total) for i, s in ranked[:TOP_SOURCES]],
        "other_pct": round(
            sum(s.values[key] for _, s in ranked[TOP_SOURCES:]) / total * 100, 1
        )
        if ranked
        else None,
    }


def _add_meal(
    sources: dict[str | None, _Source],
    unknown: dict[str, int],
    entry: Mapping[str, Any],
) -> None:
    """Add one meal's components to their sources and count its unknown values."""
    meal = str(entry["id"])
    components = entry_components(dict(entry))
    flagged = entry.get("estimate_uncertain") is True
    keyed = [(_source_key(component), component) for component in components]
    for source_id, component in keyed:
        sources.setdefault(source_id, _Source()).use(
            meal, component, source_id is not None
        )
    for key in SOURCE_NUTRIENTS:
        values, unattributed = _values(entry, components, key)
        unknown[key] += None in values
        for (source_id, component), value in zip(keyed, values, strict=True):
            if value is not None:
                sources[source_id].add(
                    key, value, flagged or component.get("kind") == "estimate"
                )
        if unattributed > 0:
            loose = sources.setdefault(None, _Source())
            loose.amounts.setdefault(meal, 0.0)
            # The meal's own estimate makes its unclaimed total estimated too.
            loose.add(
                key,
                unattributed,
                flagged or any(c.get("kind") == "estimate" for c in components),
            )


def sources_review(
    entries: Sequence[Mapping[str, Any]], start: date, end: date
) -> dict[str, Any]:
    """The top sources of kcal, carbohydrate, protein, fibre and salt in the
    diary ``entries`` of ``start`` to ``end``. Pure.

    A source is a saved product or database food, labelled with its name in
    the newest meal; every component without one (estimates, manual values)
    is one row "ohne Produkt". ``value`` is the source's sum, ``share_pct`` its
    percent of the period's total, ``meals`` the logged meals that used it and
    ``usual_amount`` the median amount per meal in its unit (None when the
    units differ, and for "ohne Produkt"). A nutrient's unknown value is never
    zero: ``meals_unknown`` counts the meals where a component lacks it, and
    the total and shares are of the known values.

    ``estimated_pct`` is the percent of the source's value that comes from
    estimated amounts: a meal the athlete flagged ``estimate_uncertain``
    (#3100, the flag the energy model reads as ``flagged``), or a component
    that is itself an estimate (kind ``estimate``: a Coach, photo or voice
    estimate).
    """
    sources: dict[str | None, _Source] = {}
    unknown = dict.fromkeys(SOURCE_NUTRIENTS, 0)
    for entry in entries:
        _add_meal(sources, unknown, entry)
    return {
        "values": "Fuelcraft's local values (diary meals as logged, products' stored nutrition)",
        "start": start.isoformat(),
        "end": end.isoformat(),
        "days": (end - start).days + 1,
        "logged_days": len({entry["meal_date"] for entry in entries}),
        "meals": len(entries),
        "nutrients": {
            key: _nutrient(key, sources, unknown[key]) for key in SOURCE_NUTRIENTS
        },
    }


def read_nutrient_sources(
    days: Any,
    *,
    today: date,
    entries: Callable[[str, str], Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    """The sources of the last ``days`` closed days (the period of
    ``get_week_summary``: ``today - days`` through yesterday); ``entries`` reads
    the diary's meals of an ISO day range."""
    days = validated_days(days)
    start, end = today - timedelta(days=days), today - timedelta(days=1)
    return sources_review(entries(start.isoformat(), end.isoformat()), start, end)
