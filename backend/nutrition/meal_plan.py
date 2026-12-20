"""Meal plan facts for today to today + 7 and the check of a proposed day (#4932).

The app suggests nothing itself (#4404): an MCP client plans from these facts
and checks its proposal here, so no sum is the model's own. Per day the facts
are its targets, the planned sessions with their fuelling windows and, for
today, what is already eaten; across the days the meals the athlete really ate
in the last 28 days. Today to today + 3 are planned in full, the days after as
a skeleton of dinners and pots (athlete, 2026-12-13, #4994).

The windows reuse the existing rules for the session list's long sessions
(``session_fuelling``, #4912): carbohydrates of 1 to 4 g/kg 1 to 4 hours before
(Thomas, Erdman and Burke 2016, the source of the day ranges in
``macro_ranges``) and the staged grams per hour during it. The day ranges are
``macro_ranges``'s, its fat range taken from the day's kcal target.

The evening before a long (at least 90 minutes) or hard key session (at least
85 % intensity, ``training_calendar.is_key_workout``) the day's pack entry names
it (``evening_before``) and the check reports the carbohydrate of the day's
``dinner`` items, proposed and eaten, against 1.5 g/kg as a note (athlete,
2026-12-15, #4999; derived from Thomas, Erdman and Burke 2016). The day's
carbohydrate range stays as it is.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from statistics import median
from typing import Any, Final

from backend.db.repositories import basis_product_ids
from backend.errors import AppError
from backend.nutrition import food_groups
from backend.nutrition.diary import (
    DRAFT_DAYS_AHEAD,
    _logged_amount,
    _requested_amount,
)
from backend.nutrition.energy_guard import day_availability
from backend.nutrition.intake_totals import basis_value
from backend.nutrition.macro_ranges import macro_ranges
from backend.nutrition.meal_components import entry_components
from backend.nutrition.models import (
    MAX_KCAL,
    MAX_MACRO_G,
    SESSION_MEAL_TYPES,
    VALID_MEAL_TYPES,
    meal_type_from_hour,
)
from backend.nutrition.session_fuelling import (
    LONG_SESSION_S,
    POSITION_STAND,
    carbohydrate_per_hour,
)
from backend.nutrition.training_calendar import is_key_workout

HORIZON_DAYS: Final = DRAFT_DAYS_AHEAD + 1
ONE_DAY: Final = timedelta(days=1)
# The days planned in full; the rest is a skeleton (#4994).
FULL_DAYS: Final = 4
# Each draft's day target when it was saved, in key/value state, so a changed
# target shows (#4994): more than 5 % kcal or another carbohydrate range.
PLAN_TARGETS_KEY: Final = "plan_targets"
# The meal types that count as meals; snacks and session slots are snacks (#5010).
MAIN_MEAL_TYPES: Final = frozenset({"breakfast", "lunch", "dinner"})
TARGET_CHANGE_SHARE: Final = 0.05
USUAL_DAYS: Final = 28
# Beside 30 usual meals, 20 usual foods, the favourites, the exclusions and a
# week of drafts the pack stays within its budget (#4993).
USUAL_LIMIT: Final = 30
USUAL_FOODS_LIMIT: Final = 20
# Plan versus actual (#5006), from the change history, capped at 1000 rows
# (#2134): its last 8 weeks, the 6 most planned items, and an item planned this
# often in the last 28 days and never eaten ranks behind the habits. A change of
# these fields is a change of the dish, not of its time or day.
PLAN_HISTORY_DAYS: Final = 56
PLAN_ITEMS_LIMIT: Final = 6
NOT_EATEN_MIN: Final = 3
PLAN_OUTCOMES: Final = ("planned", "eaten", "changed", "expired", "removed")
DISH_FIELDS: Final = frozenset(
    ("nutrition_basis", "description", "volume_ml")
    + ("kcal", "carbs_g", "protein_g", "fat_g")
)
# A food eaten in this many ISO weeks is a habit; in one week only it is recent.
HABIT_WEEKS: Final = 2
# Main meals other than breakfast repeat on at most this many planned days,
# unless the item is a pot (athlete, 2026-12-13, #4993).
VARIETY_DAYS: Final = 3
VARIETY_MEAL_TYPES: Final = MAIN_MEAL_TYPES - {"breakfast"}
# The DGE 2024 weekly floors in g over eaten and planned meals (#4993): 5 x
# 110 g vegetables and fruit a day, 25 g nuts and seeds a day, 10 g plant oil
# a day (a spread is a fat source, not oil), 125 g cooked legumes and one
# 120 g portion of fish a week. Juice (2 glasses of 200 ml a week) never counts toward the vegetables
# and fruit; grain follows the carbohydrate target, so it has no floor.
WEEKLY_FLOORS: Final = {
    "vegetables_fruit": (("vegetables", "fruit"), 3850),
    "nuts_seeds": (("nuts_seeds",), 175),
    "plant_oil": (("plant_oil",), 70),
    "legumes": (("legumes",), 125),
    "fish": (("fish",), 120),
}
# The weekly portions of the DGE 2024 (#5005): 2 a day of dairy (milk and
# products, fortified plant drinks) and one of oily fish. Iron carriers have no
# target and are only counted.
WEEKLY_CARRIERS: Final = {"dairy": 14, "oily_fish": 1}
MAX_ITEMS: Final = 30
# Before a long session: 1 to 4 g/kg, 1 to 4 hours ahead.
PRE_HOURS: Final = (1, 4)
PRE_G_PER_KG: Final = (1, 4)
MACROS: Final = ("kcal", "carbs_g", "protein_g", "fat_g")
# The athlete's protein target by the end of each day (athlete, 2026-12-12).
PROTEIN_G_PER_KG: Final = 2.0
# After a session: its window, and the fast recovery of a second session
# within 8 hours, 1.0-1.2 g/kg per hour for the first 4 hours (Thomas,
# Erdman and Burke 2016; athlete, 2026-12-12).
AFTER_HOURS: Final = 2
RECOVERY_GAP_HOURS: Final = 8
RECOVERY_HOURS: Final = 4
RECOVERY_G_PER_KG_H: Final = (1.0, 1.2)
# A portion that suits the window before a session (athlete, 2026-12-12).
PRE_FIT_MIN_CARBS_PCT: Final = 50
PRE_FIT_MAX_FAT_PCT: Final = 25
PRE_FIT_MAX_PROTEIN_PCT: Final = 25
PRE_FIT_MAX_FIBRE_G: Final = 8
# A day's fibre (athlete, 2026-12-14, #4998): at least 30 g (the DGE's
# Richtwert for adults, confirmed 2022); on a race day and the day before no
# floor and a note above 15 g (low-residue practice before races, de Oliveira,
# Burini and Jeukendrup 2014), else a note above 25 g on a day with a session of
# 90 minutes or more.
FIBRE_FLOOR_G: Final = 30
FIBRE_RACE_NOTE_G: Final = 15
FIBRE_LONG_NOTE_G: Final = 25
# Per plan week: at most this many new dishes, dinner on easy days only (#4993).
NEW_DISHES_BUDGET: Final = 2
# The starred products and saved meals, and the excluded ones, the pack names.
FAVORITES_LIMIT: Final = 15
NOT_SUGGESTED_LIMIT: Final = 30
# The evening before a long or hard session: the evening meal is the day's
# dinner, with at least this many g/kg of carbohydrate (athlete, 2026-12-15).
EVENING_MEAL_TYPE: Final = "dinner"
EVENING_G_PER_KG: Final = 1.5
# Their names are cut to this: the id names the item.
NAME_CHARS: Final = 60
# The ids an item may reference; a database food comes from ``lookup_food``.
_REFERENCES: Final = ("product_id", "template_id", "food_id")
_ITEM_KEYS: Final = frozenset(
    {"time", "meal_type", "product_id", "amount", "unit", "template_id", "food_id"}
    | {"portions", "cooked_g", "name", "fiber_g", *MACROS}
)


def _clock(entry: Mapping[str, Any]) -> str | None:
    """The entry's local ``HH:MM`` when its time is known."""
    if not entry.get("logged_time_known", True):
        return None
    text = str(entry.get("logged_at") or "")
    return text[11:16] if len(text) >= 16 else None


def _minutes(clock: str) -> int:
    return int(clock[:2]) * 60 + int(clock[3:5])


def _median_clock(clocks: Sequence[str]) -> str | None:
    if not clocks:
        return None
    value = round(median(_minutes(c) for c in clocks))
    return f"{value // 60:02d}:{value % 60:02d}"


def _median(values: Iterable[Any]) -> float | None:
    known = [float(v) for v in values if isinstance(v, (int, float))]
    return round(median(known), 1) if known else None


def _scaled(value: Any, factor: float) -> float | None:
    return float(value) * factor if isinstance(value, (int, float)) else None


def fibre_g(entry: Mapping[str, Any]) -> float | None:
    """A logged meal's or saved meal's fibre from its stored snapshot (product,
    database food or components), None where one part does not know it; the
    diary keeps no fibre column."""
    basis = entry.get("nutrition_basis")
    if not isinstance(basis, dict):
        return None
    try:
        return basis_value(basis, "fiber_g")
    except AttributeError, KeyError, TypeError, ValueError, ZeroDivisionError:
        return None


def fibre_check(
    entries: Sequence[Mapping[str, Any]], race_near: bool, long_day: bool
) -> dict[str, Any]:
    """A day's fibre against its floor and note (#4998), information only.
    The sum holds the known values; an entry without fibre is counted, never
    taken as 0, so the floor reads reached from known grams only and the note
    is unknown (None) while unknown entries could still pass it."""
    values = [e.get("fiber_g") if "fiber_g" in e else fibre_g(e) for e in entries]
    known = sum(float(v) for v in values if isinstance(v, (int, float)))
    unknown = sum(1 for v in values if not isinstance(v, (int, float)))
    found: dict[str, Any] = {"known_g": round(known, 1), "unknown_entries": unknown}
    # Only what applies, as the plan pack's budget is tight.
    note: int | None
    if race_near:
        note = FIBRE_RACE_NOTE_G
    else:
        found["floor_g"] = FIBRE_FLOOR_G
        found["status"] = "reached" if known >= FIBRE_FLOOR_G else "open"
        note = FIBRE_LONG_NOTE_G if long_day else None
    if note is not None:
        found["note_above_g"] = note
        # Unknown entries could still pass the note; above only when known ones do.
        if known > note:
            found["above"] = True
        elif not unknown:
            found["above"] = False
    return found


def energy_shares(values: Mapping[str, Any]) -> dict[str, int | None]:
    """Carbohydrate, protein and fat in percent of the energy (4, 4 and 9 kcal
    per g of the stated kcal), for the meal before a session: the athlete wants
    it carbohydrate-focused and low in fat, protein and fibre (2026-12-12)."""
    kcal = values.get("kcal")
    return {
        name: None
        if not isinstance(kcal, (int, float)) or kcal <= 0 or values.get(name) is None
        else round(float(values[name]) * per_g * 100 / kcal)
        for name, per_g in (("carbs_g", 4), ("protein_g", 4), ("fat_g", 9))
    }


def pre_session_fit(
    shares: Mapping[str, int | None], fibre: float | None
) -> dict[str, Any]:
    """Whether one portion suits the window before a session (athlete,
    2026-12-12): at least 50 % of its energy from carbohydrate, at most 25 %
    from fat and from protein, at most 8 g fibre. It decides on the known
    values and names the unknown ones; with none known it is unknown."""
    checks = {
        "carbs_g": (shares.get("carbs_g"), lambda v: v >= PRE_FIT_MIN_CARBS_PCT),
        "fat_g": (shares.get("fat_g"), lambda v: v <= PRE_FIT_MAX_FAT_PCT),
        "protein_g": (shares.get("protein_g"), lambda v: v <= PRE_FIT_MAX_PROTEIN_PCT),
        "fiber_g": (fibre, lambda v: v <= PRE_FIT_MAX_FIBRE_G),
    }
    missing = [name for name, (value, _) in checks.items() if value is None]
    failed = [
        name
        for name, (value, rule) in checks.items()
        if value is not None and not rule(value)
    ]
    known = len(missing) < len(checks)
    return {
        "fits": (not failed) if known else None,
        "failed": failed,
        "missing": missing,
    }


def template_ids(templates: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """The saved meals' ids by their lower-cased name."""
    return {
        str(t.get("name") or "").strip().casefold(): str(t["id"])
        for t in templates
        if t.get("id") and t.get("name")
    }


def meal_key(
    entry: Mapping[str, Any], templates: Mapping[str, str]
) -> tuple[tuple[str, str], dict[str, Any]]:
    """What makes two logged meals the same: one saved product, one saved meal
    (its name before " · "), else the description."""
    basis = entry.get("nutrition_basis") or {}
    product = basis.get("product") if basis.get("kind") == "local_product" else None
    if isinstance(product, dict) and isinstance(product.get("id"), str):
        return ("product", product["id"]), {
            "product_id": product["id"],
            "name": str(product.get("name") or entry.get("description") or ""),
            "unit": basis.get("unit"),
        }
    description = str(entry.get("description") or "").strip()
    stem = description.split(" · ", 1)[0].strip()
    template_id = templates.get(stem.casefold())
    if template_id:
        return ("template", template_id), {"template_id": template_id, "name": stem}
    return ("text", description.casefold()), {"name": description}


def _weeks(days: Iterable[Any]) -> int:
    """The distinct ISO weeks of the ISO dates ``days``."""
    found = set()
    for day in days:
        try:
            found.add(date.fromisoformat(str(day)).isocalendar()[:2])
        except ValueError:
            continue
    return len(found)


def _habit(days: Sequence[Any]) -> dict[str, Any]:
    """How long a food has been eaten: the distinct days and ISO weeks, and
    ``recent`` when it was eaten in one week only. A habit is eaten across weeks;
    a spike (a gift eaten six times in two days) is no habit (#4993)."""
    weeks = _weeks(days)
    return {
        "days": len(set(days)),
        "weeks": weeks,
        **({"recent": True} if weeks < HABIT_WEEKS else {}),
    }


def excluded_parts(
    entry: Mapping[str, Any], excluded: Collection[str]
) -> tuple[bool, list[str]]:
    """Whether every component of ``entry`` is a food in ``excluded`` ("nicht
    vorschlagen", #4993), and the names of the excluded ones: a meal of some
    excluded parts stays marked, one of only excluded parts drops out."""
    if not excluded:
        return False, []
    components = entry_components(dict(entry))
    names = [
        str(c.get("name") or "")
        for c in components
        if (ids := basis_product_ids(c.get("nutrition_basis")))
        and ids.issubset(excluded)
    ]
    return bool(components) and len(names) == len(components), [n for n in names if n]


def usual_meals(
    entries: Sequence[Mapping[str, Any]],
    templates: Sequence[Mapping[str, Any]],
    excluded: Collection[str] = (),
    not_eaten: Mapping[tuple[str, str], tuple[int, str]] | None = None,
) -> list[dict[str, Any]]:
    """The meals of ``entries`` grouped, the habits first: the most ISO weeks
    they were eaten in, then days, then count (a meal eaten in one week only
    is ``recent`` and ranks after every habit, so does one in ``not_eaten``,
    #5006). Each carries how often, the
    usual meal type and time, and the median amount (a product's) and
    nutrients of one serving. A product or saved meal whose id is in
    ``excluded`` ("nicht vorschlagen", #4993) has no row, nor has a meal whose
    components are all excluded; a meal with some excluded components stays and
    names them as ``not_suggested_parts``."""
    names = template_ids(templates)
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    refs: dict[tuple[str, str], dict[str, Any]] = {}
    skipped: dict[tuple[str, str], set[str]] = defaultdict(set)
    for entry in entries:
        key, ref = meal_key(entry, names)
        dropped, parts = excluded_parts(entry, excluded)
        if dropped or (key[0] != "text" and key[1] in excluded):
            continue
        groups[key].append(entry)
        refs.setdefault(key, ref)
        skipped[key].update(parts)
    found = []
    for key, items in groups.items():
        slots = Counter(str(e.get("meal_type")) for e in items)
        clocks = [c for c in map(_clock, items) if c]
        amounts = [
            (e.get("nutrition_basis") or {}).get("amount")
            for e in items
            if key[0] == "product"
        ]
        newest = max(items, key=lambda e: str(e.get("logged_at")))
        found.append(
            {
                **refs[key],
                **({"amount": _median(amounts)} if key[0] == "product" else {}),
                **({"entry_id": newest.get("id")} if key[0] == "text" else {}),
                **(
                    {"not_suggested_parts": sorted(skipped[key])}
                    if skipped[key]
                    else {}
                ),
                "count": len(items),
                **_habit([e.get("meal_date") for e in items]),
                "meal_type": slots.most_common(1)[0][0],
                "usual_time": _median_clock(clocks),
                "last_date": newest.get("meal_date"),
                **{name: _median(e.get(name) for e in items) for name in MACROS},
                "fiber_g": _median(map(fibre_g, items)),
            }
        )
        last = max(str(e.get("meal_date")) for e in items)
        found[-1].update(_not_eaten(found[-1], not_eaten, last))
        shares = energy_shares(found[-1])
        found[-1]["energy_shares_pct"] = shares
        found[-1]["pre_session"] = pre_session_fit(shares, found[-1]["fiber_g"])
    found.sort(key=_rank)
    return found[:USUAL_LIMIT]


def _not_eaten(
    row: Mapping[str, Any],
    counts: Mapping[tuple[str, str], tuple[int, str]] | None,
    last_eaten: str,
) -> dict[str, int]:
    """``planned_not_eaten`` of a usual row whose product, database food or saved
    meal was planned often and never eaten (#5006): its entries eaten on
    ``last_eaten`` and before are all older than its oldest lost draft's day
    (an item logged directly meanwhile was eaten); empty otherwise."""
    for kind in ("product_id", "food_id", "template_id"):
        found = (counts or {}).get((kind, str(row.get(kind))))
        if found and last_eaten < found[1]:
            return {"planned_not_eaten": found[0]}
    return {}


def _rank(row: Mapping[str, Any]) -> tuple[Any, ...]:
    """The order of a usual row: habits first; a row planned but never eaten
    ranks like one eaten in a single week."""
    weeks = min(row["weeks"], 1) if "planned_not_eaten" in row else row["weeks"]
    return (-weeks, -row["days"], -row["count"], str(row["name"]))


def _per_100(parts: Sequence[Mapping[str, Any]]) -> dict[str, float | None]:
    """The median kcal, carbohydrate, protein and fat per 100 g or ml of the
    components in g or ml; None where none is known."""
    return {
        name: _median(
            p[name] / p["amount"] * 100
            for p in parts
            if isinstance(p.get(name), (int, float))
            and isinstance(p.get("amount"), (int, float))
            and p["amount"] > 0
            and p.get("unit") in ("g", "ml")
        )
        for name in MACROS
    }


def usual_foods(
    entries: Sequence[Mapping[str, Any]],
    hints: Mapping[str, Mapping[str, Any]],
    excluded: Collection[str] = (),
    not_eaten: Mapping[tuple[str, str], tuple[int, str]] | None = None,
) -> list[dict[str, Any]]:
    """The foods (saved products and database foods) the meals of ``entries``
    were made of, from their components (#4993), in the order of
    ``usual_meals`` (``not_eaten`` as there): how many days and ISO weeks, the median amount and unit,
    the food group (None unknown) and kcal, carbohydrate, protein and fat per
    100 g or ml where known. A component without a food (an estimate, manual
    values) has no row, nor has a food in ``excluded`` ("nicht vorschlagen")."""
    found: dict[str, dict[str, Any]] = {}
    for entry in sorted(entries, key=lambda e: str(e.get("logged_at"))):
        for component in entry_components(dict(entry)):
            ids = basis_product_ids(component.get("nutrition_basis"))
            if len(ids) != 1 or not ids.isdisjoint(excluded):
                continue
            row = found.setdefault(next(iter(ids)), {"days": [], "parts": []})
            # The newest meal names the food and gives its group.
            row.update(component=component, kind=component.get("kind"))
            row["days"].append(entry.get("meal_date"))
            row["parts"].append(component)
    rows = []
    for food_id, row in found.items():
        parts = row["parts"]
        units = {p.get("unit") for p in parts}
        per_100 = _per_100(parts)
        rows.append(
            {
                ("food_id" if row["kind"] == "database" else "product_id"): food_id,
                "name": str(row["component"].get("name") or ""),
                "group": food_groups.component_group(row["component"], hints)[0],
                **_habit(row["days"]),
                "count": len(parts),
                "amount": _median(p.get("amount") for p in parts)
                if len(units) == 1
                else None,
                "unit": next(iter(units)) if len(units) == 1 else None,
                "per_100": per_100,
            }
        )
        rows[-1].update(_not_eaten(rows[-1], not_eaten, max(map(str, row["days"]))))
    rows.sort(key=_rank)
    return rows[:USUAL_FOODS_LIMIT]


def _draft_items(
    snapshot: Mapping[str, Any], names: Mapping[str, str]
) -> dict[tuple[str, str], str]:
    """What a draft's stored snapshot stands for, as ``usual_foods`` and
    ``usual_meals`` key it: each product or database food among its components
    and the product or saved meal ``meal_key`` names, by (id kind, id)."""
    entry = dict(snapshot)
    found: dict[tuple[str, str], str] = {}
    for component in entry_components(entry):
        ids = basis_product_ids(component.get("nutrition_basis"))
        if len(ids) == 1:
            kind = "food_id" if component.get("kind") == "database" else "product_id"
            found[(kind, next(iter(ids)))] = str(component.get("name") or "")
    key, ref = meal_key(entry, names)
    if own := {"product": "product_id", "template": "template_id"}.get(key[0]):
        found.setdefault((own, key[1]), str(ref["name"]))
    return found


def _drafts(
    rows: Sequence[Mapping[str, Any]], names: Mapping[str, str], zone: Any
) -> list[dict[str, Any]]:
    """Each draft meal in the change history ``rows`` (``entity_changes`` of
    ``nutrition_entry``, oldest first) with how it ended (#5006). Created with
    ``planned`` true; the update that sets ``planned`` false is the confirmation,
    "changed" when a field of the dish moved before or with it, else "eaten"; a
    delete is "expired" when it came on a day after the draft's own day (the
    nightly expiry), else "removed", with the day it was planned for as ``day``.
    An undo that sets ``planned`` true again (an undone confirmation or delete)
    reopens the draft; one that removes it (an undone creation) drops it. A draft
    whose creation left the capped history counts nowhere."""
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        draft = found.get(row["entity_id"])
        fields = row["fields"]
        if row["action"] == "create" and _side(fields, "planned", "after") is True:
            snapshot = {name: _side(fields, name, "after") for name in fields}
            found[row["entity_id"]] = {
                "items": _draft_items(snapshot, names),
                "at": row["created_at"],
                "changed": False,
                "outcome": None,
            }
        elif draft and row["action"] == "undo":
            _undo(draft, fields)
        elif draft and draft["outcome"] is None:
            _end(draft, row, zone)
    return [d for d in found.values() if d["outcome"] != "undone"]


def _side(fields: Mapping[str, Any], name: str, side: str) -> Any:
    """The ``before`` or ``after`` value a change row's ``fields`` give ``name``;
    None when it did not change."""
    value = fields.get(name)
    return value.get(side) if isinstance(value, dict) else None


def _undo(draft: dict[str, Any], fields: Mapping[str, Any]) -> None:
    """An undo row (``undo_service`` records the state before and after it)
    reopens ``draft`` when it sets ``planned`` true, and drops it when it takes
    a planned entry away."""
    if _side(fields, "planned", "after") is True:
        draft["outcome"] = None
    elif _side(fields, "planned", "before") is True:
        draft["outcome"] = "undone"


def _end(draft: dict[str, Any], row: Mapping[str, Any], zone: Any) -> None:
    """Let the change ``row`` of an open ``draft`` end it, or mark it changed."""
    fields = row["fields"]
    if row["action"] == "update":
        draft["changed"] |= not DISH_FIELDS.isdisjoint(fields)
        if _side(fields, "planned", "after") is False:
            draft["outcome"] = "changed" if draft["changed"] else "eaten"
    elif row["action"] == "delete":
        day = _side(fields, "meal_date", "before")
        try:
            local = datetime.fromisoformat(row["created_at"]).astimezone(zone).date()
        except ValueError:
            local = None
        late = bool(day) and local is not None and str(day) < str(local)
        draft["outcome"] = "expired" if late else "removed"
        draft["day"] = str(day or row["created_at"][:10])


def plan_counters(
    rows: Sequence[Mapping[str, Any]],
    templates: Sequence[Mapping[str, Any]],
    now: datetime,
    excluded: Collection[str] = (),
) -> dict[tuple[str, str], dict[str, Any]]:
    """Per product, database food and saved meal (by id kind and id) how often
    it was planned as a draft and how each draft ended, over the history
    ``rows`` and again over the last ``USUAL_DAYS`` (``recent``); a draft still
    open has no end. A food or meal in ``excluded`` has no row (#5006)."""
    since = (now.astimezone(UTC) - timedelta(days=USUAL_DAYS)).isoformat()
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for draft in _drafts(rows, template_ids(templates), now.tzinfo):
        for key, name in draft["items"].items():
            if key[1] not in excluded:
                row = found.setdefault(
                    key,
                    {"name": name, "all": Counter(), "recent": Counter(), "lost": None},
                )
                row["name"] = name or row["name"]
                _count(row, draft, draft["at"] >= since)
    return found


def _count(row: dict[str, Any], draft: Mapping[str, Any], recent: bool) -> None:
    """Add ``draft`` and its end to an item's counters, those of the last
    ``USUAL_DAYS`` too when ``recent``; ``lost`` keeps the day of its oldest
    recent draft that expired or was removed."""
    outcome = draft["outcome"]
    counted = ["planned", *([outcome] if outcome else [])]
    for scope in ("all", "recent") if recent else ("all",):
        row[scope].update(counted)
    if recent and outcome in ("expired", "removed"):
        row["lost"] = min(row["lost"] or draft["day"], draft["day"])


def planned_not_eaten(
    counters: Mapping[tuple[str, str], Mapping[str, Any]],
) -> dict[tuple[str, str], tuple[int, str]]:
    """The items with ``NOT_EATEN_MIN`` or more drafts expired or removed in the
    last ``USUAL_DAYS`` and none eaten as planned or changed, with that count and
    the day the oldest of them was planned for: the usual rows mark them only
    when nothing was eaten from that day on, as an item logged directly was
    eaten. A draft still ahead counts nowhere."""
    return {
        key: (lost, str(row["lost"]))
        for key, row in counters.items()
        if (lost := row["recent"]["expired"] + row["recent"]["removed"])
        >= NOT_EATEN_MIN
        and not row["recent"]["eaten"] + row["recent"]["changed"]
    }


def plan_vs_actual(
    counters: Mapping[tuple[str, str], Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """The counters of the ``PLAN_ITEMS_LIMIT`` items with the most drafts lost
    (expired or removed), then planned, for Claude only (#5006): the history
    window, ``since`` the day of its oldest row read (the history is capped,
    #2134), and per item the planned count with the non-zero ``eaten`` (as
    planned), ``changed`` (eaten after a change of the dish), ``expired`` and
    ``removed`` counts over that window."""
    ranked = sorted(
        counters.items(),
        key=lambda kv: (
            -kv[1]["all"]["expired"] - kv[1]["all"]["removed"],
            -kv[1]["all"]["planned"],
            kv[1]["name"],
        ),
    )
    return {
        "window_days": PLAN_HISTORY_DAYS,
        **({"since": str(rows[0]["created_at"])[:10]} if rows else {}),
        "items": [
            {
                "name": str(row["name"])[:NAME_CHARS],
                key[0]: key[1],
                **{
                    name: row["all"][name] for name in PLAN_OUTCOMES if row["all"][name]
                },
            }
            for key, row in ranked[:PLAN_ITEMS_LIMIT]
        ],
    }


def _food_key(food: Mapping[str, Any]) -> str:
    """``product_id`` for an own product, ``food_id`` for a stored database food."""
    return "product_id" if food.get("origin", "own") == "own" else "food_id"


def not_suggested(
    products: Sequence[Mapping[str, Any]], templates: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The products, database foods and saved meals the athlete marked "nicht
    vorschlagen" (#4993): a plan never proposes them. The pack lists the first
    ``NOT_SUGGESTED_LIMIT`` and counts the rest."""
    return [
        *(
            {_food_key(p): p["id"], "name": str(p["name"])[:NAME_CHARS]}
            for p in products
            if p.get("not_suggest")
        ),
        *(
            {"template_id": t["id"], "name": str(t.get("name"))[:NAME_CHARS]}
            for t in templates
            if t.get("not_suggest") and t.get("id")
        ),
    ]


def favorites(
    products: Sequence[Mapping[str, Any]],
    templates: Sequence[Mapping[str, Any]],
    hints: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """The starred saved meals, then products and database foods (#4993), those
    marked "nicht vorschlagen" left out: the id, name and food group (None
    unknown) with the nutrients known (a saved meal's per portion, a pot's
    whole values; a product's per 100 g or ml, with its ``unit``, or per
    portion)."""
    rows = [
        {
            "template_id": t["id"],
            "name": str(t.get("name"))[:NAME_CHARS],
            "group": food_groups.item_group(t, hints),
            "per_portion": {name: t.get(name) for name in MACROS},
            **(
                {"cooked_weight_g": t["cooked_weight_g"]}
                if t.get("cooked_weight_g")
                else {}
            ),
        }
        for t in templates
        if t.get("favorite") and not t.get("not_suggest") and t.get("id")
    ]
    rows.extend(
        _favorite_food(p)
        for p in products
        if p.get("favorite") and not p.get("not_suggest")
    )
    return rows[:FAVORITES_LIMIT]


def _favorite_food(product: Mapping[str, Any]) -> dict[str, Any]:
    """A starred product or database food: its nutrients per 100 g or ml (with
    the ``unit``), or per portion for a portion basis; None where unknown."""
    unit, amount = product.get("basis_unit"), product.get("basis_amount")
    per_100 = unit in ("g", "ml")
    per = 100 if per_100 else 1
    nutrients = {}
    for name in MACROS:
        value = product.get(name)
        nutrients[name] = (
            None if not amount or value is None else round(value * per / amount, 1)
        )
    return {
        _food_key(product): product["id"],
        "name": str(product["name"])[:NAME_CHARS],
        "group": food_groups.food_group(product)[0],
        **({"unit": unit} if per_100 else {}),
        ("per_100" if per_100 else "per_portion"): nutrients,
    }


def new_foods(entry: Mapping[str, Any], used: Collection[str]) -> list[str]:
    """The names of the saved products and database foods in the components of
    ``entry`` that no confirmed meal ever used (#4993): the athlete has not
    tried them yet."""
    found = {
        str(component.get("name") or "")
        for component in entry_components(dict(entry))
        if not basis_product_ids(component.get("nutrition_basis")) <= set(used)
    }
    return sorted(found - {""})


def new_dishes_planned(
    drafts: Sequence[Mapping[str, Any]],
    templates: Sequence[Mapping[str, Any]],
    used: Collection[str],
) -> int:
    """How many distinct draft meals hold a food never eaten (#4993): one dish
    planned on several days counts once."""
    names = template_ids(templates)
    return len({meal_key(d, names)[0] for d in drafts if new_foods(d, used)})


def variety(
    drafts: Sequence[Mapping[str, Any]], templates: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """The lunches and dinners the drafts hold on more than ``VARIETY_DAYS``
    of the planned days (#4993), a fact, not a verdict: breakfast and snacks
    may repeat, and so may a pot (a saved meal with ``cooked_weight_g``)."""
    names = template_ids(templates)
    pots = {str(t["id"]) for t in templates if t.get("id") and t.get("cooked_weight_g")}
    days: dict[tuple[str, str], set[str]] = defaultdict(set)
    refs: dict[tuple[str, str], dict[str, Any]] = {}
    for draft in drafts:
        key, ref = meal_key(draft, names)
        is_pot = key[0] == "template" and key[1] in pots
        if draft.get("meal_type") in VARIETY_MEAL_TYPES and not is_pot:
            days[key].add(str(draft.get("meal_date")))
            refs.setdefault(key, ref)
    repeated = [
        {**refs[key], "planned_days": sorted(planned)}
        for key, planned in days.items()
        if len(planned) > VARIETY_DAYS
    ]
    repeated.sort(key=lambda r: (-len(r["planned_days"]), str(r["name"])))
    return {"max_days": VARIETY_DAYS, "repeated": repeated}


def group_window(
    entries: Sequence[Mapping[str, Any]],
    grain_entries: Sequence[Mapping[str, Any]],
    hints: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """The food groups of the meals of one period against the weekly floors
    (#4993). A floor reads ``reached`` from the known grams only; ``unknown``
    counts the meals whose group or grams are unknown, so ``open`` may only be
    short of knowledge. The grain, meat, sausage, egg and juice are information
    without a verdict; the whole-grain share is that of ``grain_entries``. The
    ``carriers`` read the same way: dairy and oily-fish portions against their
    weekly targets (#5005), the iron carriers' grams counted without a target."""
    report = food_groups.group_report(entries, hints)
    grams = report["grams"]

    def total(*names: str) -> float:
        return round(sum(grams.get(name, 0.0) for name in names), 1)

    floors = {
        name: {
            "floor_g": floor,
            "known_g": total(*members),
            "status": "reached" if total(*members) >= floor else "open",
        }
        for name, (members, floor) in WEEKLY_FLOORS.items()
    }
    grain = food_groups.group_report(grain_entries, hints)["grams"]
    whole, refined = grain.get("whole_grain", 0.0), grain.get("grain", 0.0)
    carried = report["carriers"]
    known = {
        "dairy": carried.get("dairy_portions", 0.0),
        "oily_fish": carried.get("oily_fish_portions", 0.0),
    }
    iron = {
        "meat": total("meat"),
        "legumes": total("legumes"),
        "whole_grain": total("whole_grain"),
        "leafy": carried.get("leafy_vegetables_g", 0.0),
    }
    return {
        "floors": floors,
        "carriers": {
            **{
                name: {
                    "target_portions": target,
                    "known_portions": known[name],
                    "status": "reached" if known[name] >= target else "open",
                }
                for name, target in WEEKLY_CARRIERS.items()
            },
            "iron_g": {name: grams for name, grams in iron.items() if grams},
        },
        "information": {
            "grain_g": total("whole_grain", "grain"),
            "whole_grain_share_pct": round(whole / (whole + refined) * 100)
            if whole + refined
            else None,
            "meat_g": total("meat"),
            "sausage_g": total("sausage"),
            "egg_g": total("egg"),
            "juice_ml": total("juice"),
        },
        "fat_sources": {
            "g": report["fat_sources_g"],
            "share_of_fat_pct": report["fat_from_sources_pct"],
        },
        **({"saturated": report["saturated"]} if "saturated" in report else {}),
        "unknown": report["unknown"],
    }


def group_windows(
    days: Sequence[date],
    facts: Sequence[Mapping[str, Any]],
    meals: Mapping[date, Sequence[Mapping[str, Any]]],
    history: Sequence[Mapping[str, Any]],
    hints: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """The food groups of the week ahead (today to today + 6: today's eaten
    meals and the drafts of those days) and of the 7 days before today (eaten).
    The week's whole-grain share is that of its rest days; past days have no
    plan, so the last 7 days count all of theirs."""
    week = days[:7]
    ahead = [m for day in week for m in meals[day]]
    rest_days = [
        day for day, one in zip(week, facts, strict=False) if one["day_type"] == "rest"
    ]
    rest = [m for day in rest_days for m in meals[day]]
    first = (days[0] - timedelta(days=7)).isoformat()
    past = [e for e in history if str(e.get("meal_date")) >= first]
    return {
        "week": {
            "from": week[0].isoformat(),
            "to": week[-1].isoformat(),
            "whole_grain_basis": "rest_days",
            **group_window(ahead, rest, hints),
        },
        "last_7_days": {
            "from": first,
            "to": (days[0] - timedelta(days=1)).isoformat(),
            "whole_grain_basis": "all_days",
            **group_window(past, past, hints),
        },
    }


def _at(day: date, clock: Any) -> datetime | None:
    try:
        return datetime.combine(day, time.fromisoformat(str(clock)))
    except ValueError:
        return None


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="minutes")


def session_windows(
    day: date, workout: Mapping[str, Any], weight_kg: float | None
) -> dict[str, Any]:
    """One planned session with its fuelling before and during it; the windows
    carry local times only when the plan names a start."""
    seconds = workout.get("duration_s")
    # A duration of 0 is none known.
    seconds = (
        float(seconds) if isinstance(seconds, (int, float)) and seconds > 0 else None
    )
    start = _at(day, workout.get("start"))
    # The gram targets follow the session list's long sessions (#4912): its
    # duration rule, whatever the sport, so the plan and the list agree.
    long = seconds is not None and seconds >= LONG_SESSION_S
    before: dict[str, Any] = {
        "carbs_g": [round(weight_kg * g) for g in PRE_G_PER_KG]
        if long and weight_kg
        else None,
        "g_per_kg": list(PRE_G_PER_KG) if long else None,
    }
    if start is not None:
        before |= {
            "from": _iso(start - timedelta(hours=PRE_HOURS[1])),
            "to": _iso(start - timedelta(hours=PRE_HOURS[0])),
        }
    session = {
        "name": workout.get("name"),
        "sport": workout.get("sport"),
        "start": None if start is None else _iso(start),
        "end": None
        if start is None or seconds is None
        else _iso(start + timedelta(seconds=seconds)),
        "duration_s": seconds,
        "intensity": workout.get("intensity"),
    }
    return {
        **session,
        "before": before,
        "during": carbohydrate_per_hour(seconds) if long else None,
    }


def add_after_windows(
    sessions: Sequence[dict[str, Any]], weight_kg: float | None
) -> None:
    """Give each session its window after it: from its end for 2 hours, and the
    fast recovery of the first 4 hours (1.0-1.2 g/kg per hour) only when the
    next session starts within 8 hours. A session without a start has none."""
    starts = sorted(
        moment for s in sessions if (moment := _moment({"at": s.get("start")}))
    )
    for session in sessions:
        end = _moment({"at": session.get("end")})
        if end is None:
            session["after"] = None
            continue
        after: dict[str, Any] = {
            "from": _iso(end),
            "to": _iso(end + timedelta(hours=AFTER_HOURS)),
            "recovery": None,
        }
        # A session that starts as this one ends leaves no time to recover.
        upcoming = next((s for s in starts if s > end), None)
        if upcoming is not None and upcoming - end <= timedelta(
            hours=RECOVERY_GAP_HOURS
        ):
            after["recovery"] = {
                "next_start": _iso(upcoming),
                "until": _iso(min(end + timedelta(hours=RECOVERY_HOURS), upcoming)),
                "g_per_kg_h": list(RECOVERY_G_PER_KG_H),
                "carbs_g_per_h": [round(weight_kg * g) for g in RECOVERY_G_PER_KG_H]
                if weight_kg
                else None,
            }
        session["after"] = after


def evening_before(
    tomorrow: Sequence[Mapping[str, Any]], weight_kg: float | None
) -> dict[str, Any] | None:
    """Why the next day has a long (at least ``LONG_SESSION_S``) or hard key
    session, ``long`` first, with the dinner's carbohydrate minimum in g (None
    without a weight); None when it has neither (#4999). The session itself is
    in the next day's ``sessions``; the pack stays within its budget."""
    found = evening_session(tomorrow)
    if found is None:
        return None
    return {"reason": found[0], "carbs_g_min": evening_min_g(weight_kg)}


def evening_session(
    tomorrow: Sequence[Mapping[str, Any]],
) -> tuple[str, Mapping[str, Any]] | None:
    """The next day's first long session, else its first hard key session, with
    its reason (#4999); the diary names it (#5060)."""
    for reason, counts in (
        ("long", lambda s: (s.get("duration_s") or 0) >= LONG_SESSION_S),
        ("hard", is_key_workout),
    ):
        session = next((s for s in tomorrow if counts(s)), None)
        if session is not None:
            return reason, session
    return None


def evening_min_g(weight_kg: float | None) -> int | None:
    """The dinner's carbohydrate minimum in whole g, rounded up so it never
    sits below 1.5 g/kg: the one threshold the pack states and the check
    compares against (#4999)."""
    return math.ceil(round(weight_kg * EVENING_G_PER_KG, 6)) if weight_kg else None


_GOAL_SIGN: Final = {"lose": -1, "hold": 0, "build": 1}


def kcal_targets(
    view: Mapping[str, Any], days: Sequence[date]
) -> dict[date, dict[str, Any]]:
    """Each day's kcal target from today's energy view read with ``plan``: the
    expected day total (today's "Tag gesamt", as for tomorrow, #4591) with the
    energy goal's change: for "lose" the day's deficit from its week's schedule
    with the protected days (#4580), else the set kcal."""
    planned = {
        str(d.get("date")): d
        for d in view.get("plan_days") or ()
        if isinstance(d, dict)
    }
    goal = view.get("goal") or {}
    sign = _GOAL_SIGN.get(str(goal.get("goal") or ""), 0)
    found = {}
    for day in days:
        row = planned.get(day.isoformat()) or {}
        total = row.get("expected_total_kcal")
        deficit = row.get("deficit_kcal")
        set_kcal = goal.get("goal_kcal") or 0
        change = sign * (deficit if deficit is not None and sign < 0 else set_kcal)
        found[day] = {
            "kcal": None if total is None else round(total + change),
            "expected_total_kcal": total,
            "goal_change_kcal": change,
        }
    return found


def energy_facts(
    view: Mapping[str, Any],
    day: date,
    meals: Sequence[Mapping[str, Any]],
    full: bool,
) -> dict[str, Any]:
    """The day's energy availability and planned deficit (#4997), from the energy
    view already read for the targets: its ``plan_days`` row (the planned units'
    net kcal as the training estimate, today's with the sport logged so far, the
    goal "lose"'s deficit with its protection) and its body's fat-free mass.
    ``meals`` are the eaten entries and the drafts that count. The availability
    is only for a ``full`` plan day holding a breakfast, a lunch and a dinner
    (an untyped item typed by its time, as saving it would): a part day would
    read low. A part whose input is unknown is left out; other goals have no
    deficit."""
    row = next(
        (
            d
            for d in view.get("plan_days") or ()
            if isinstance(d, dict) and d.get("date") == day.isoformat()
        ),
        {},
    )
    lean = (view.get("body") or {}).get("lean_mass_kg")
    kinds = {_meal_type_of(m) for m in meals}
    intake = _sums(meals)["kcal"] if full and MAIN_MEAL_TYPES <= kinds else None
    found: dict[str, Any] = {}
    availability = day_availability(intake, row.get("training_kcal"), lean)
    if availability:
        found["energy_availability"] = availability
    if row.get("deficit_kcal") is not None:
        reason = row.get("reason") or {}
        found["planned_deficit"] = {
            "kcal": row["deficit_kcal"],
            # Only where it holds: the pack's days stay within their share.
            **({"protected": True} if row.get("protected") else {}),
            **({"reason": reason} if reason.get("kind", "none") != "none" else {}),
        }
    return found


def _pair(values: Any) -> list[int] | None:
    return None if values is None else [round(v) for v in values]


def day_targets(
    day: date,
    weight_kg: float | None,
    training: Any,
    kcal: Mapping[str, Any],
    energy_goal: str | None,
) -> dict[str, Any]:
    """The day's kcal target (``kcal_targets``), its carbohydrate, protein and
    fat ranges in g and the athlete's protein target of the whole day."""
    ranges = macro_ranges(
        weight_kg, training, day.isoformat(), kcal.get("kcal"), energy_goal
    )
    return {
        **kcal,
        **{name: _pair(ranges.get(name)) for name in ("carbs_g", "protein_g", "fat_g")},
        "protein_target_g": round(weight_kg * PROTEIN_G_PER_KG) if weight_kg else None,
    }


def _sums(items: Iterable[Mapping[str, Any]]) -> dict[str, float | None]:
    """Each macro's sum; unknown when one item does not know it."""
    rows = list(items)
    return {
        name: None
        if any(not isinstance(r.get(name), (int, float)) for r in rows)
        else round(sum(float(r[name]) for r in rows), 1)
        for name in MACROS
    }


def past_draft(entry: Mapping[str, Any], now: datetime) -> bool:
    """Whether a draft of today was not taken over by its time (athlete,
    2026-12-14, #5032): it counts nowhere and the diary greys it as "nicht
    übernommen" until it expires at the day's end. A draft without a time is
    still ahead, and so is every draft of a later day."""
    clock = _clock(entry)
    return (
        clock is not None
        and str(entry.get("meal_date")) == now.date().isoformat()
        and clock < now.strftime("%H:%M")
    )


def _meal_type_of(item: Mapping[str, Any]) -> str | None:
    if item.get("meal_type"):
        return str(item["meal_type"])
    moment = _moment(item)
    return None if moment is None else meal_type_from_hour(moment.hour)


def evening_carbs(
    items: Iterable[Mapping[str, Any]], weight_kg: float | None
) -> dict[str, Any]:
    """The carbohydrate of the ``dinner`` items (the only evening meal that
    counts; an untyped item is typed by its time, as saving it would) in g and
    g/kg against the gram minimum of ``evening_before``, no verdict; unknown
    carbohydrate or weight, or an item of unknown meal and time while the
    dinner is below, leaves the rest None (#4999)."""
    kinds = [(i, _meal_type_of(i)) for i in items]
    carbs = _sums(i for i, kind in kinds if kind == EVENING_MEAL_TYPE)["carbs_g"]
    minimum = evening_min_g(weight_kg)
    below = None if carbs is None or minimum is None else carbs < minimum
    return {
        "carbs_g": carbs,
        "g_per_kg": None
        if carbs is None or not weight_kg
        else round(carbs / weight_kg, 2),
        "min_g_per_kg": EVENING_G_PER_KG,
        "min_g": minimum,
        "below": None if below and any(not kind for _, kind in kinds) else below,
    }


def _drafts_of(
    drafts: Sequence[Mapping[str, Any]], day: date, used: Collection[str]
) -> dict[str, Any]:
    """A day's draft meals (#4932) with their sums, outside every total; a
    draft with foods no confirmed meal ever used names them as ``new_foods``
    (#4993)."""
    found = [d for d in drafts if d.get("meal_date") == day.isoformat()]
    return {
        "entries": [
            {
                "id": d.get("id"),
                "time": _clock(d),
                "meal_type": d.get("meal_type"),
                # Cut like the pack's other names: a week of drafts and each
                # day's fibre check share the budget (#4998).
                "description": str(d.get("description") or "")[:NAME_CHARS],
                **{name: d.get(name) for name in MACROS},
                **({"new_foods": new} if (new := new_foods(d, used)) else {}),
            }
            for d in found
        ],
        **_sums(found),
    }


def day_target(targets: Mapping[str, Any]) -> dict[str, Any]:
    """What a draft was planned against: the day's kcal and carbohydrates."""
    return {"kcal": targets.get("kcal"), "carbs_g": targets.get("carbs_g")}


def _snapshots(raw: str | None) -> dict[str, dict[str, Any]]:
    try:
        kept = json.loads(raw or "{}")
    except ValueError:
        return {}
    if not isinstance(kept, dict):
        return {}
    return {k: v for k, v in kept.items() if isinstance(v, dict)}


def snapshots_with(
    raw: str | None,
    draft_id: str,
    day: date,
    target: Mapping[str, Any] | None,
    today: date,
) -> str:
    """The kept targets of the drafts (``PLAN_TARGETS_KEY``) after a draft of
    ``day`` was saved (#4994): the day is planned again, so every draft of it
    takes ``target``; without one (unreadable) the saved draft keeps none.
    Past days are dropped."""
    kept = {
        k: v
        for k, v in _snapshots(raw).items()
        if str(v.get("date")) >= today.isoformat()
    }
    if target is None:
        kept.pop(draft_id, None)
        return json.dumps(kept, sort_keys=True)
    snapshot = {"date": day.isoformat(), **target}
    for key, value in list(kept.items()):
        if value.get("date") == day.isoformat():
            kept[key] = snapshot
    kept[draft_id] = snapshot
    return json.dumps(kept, sort_keys=True)


def _moved(old: Any, new: Any) -> bool:
    """Two known values more than 5 % apart; an unknown one says nothing."""
    if not isinstance(old, (int, float)) or not isinstance(new, (int, float)):
        return False
    return abs(new - old) > TARGET_CHANGE_SHARE * abs(old)


def changed_fields(then: Mapping[str, Any], now: Mapping[str, Any]) -> list[str]:
    """What moved since planning: kcal more than 5 %, a carbohydrate bound more
    than 5 % (a weigh-in's drift of a few grams is no change)."""
    old, new = then.get("carbs_g") or [None, None], now.get("carbs_g") or [None, None]
    return [
        name
        for name, moved in (
            ("kcal", _moved(then.get("kcal"), now.get("kcal"))),
            ("carbs_g", any(_moved(a, b) for a, b in zip(old, new, strict=False))),
        )
        if moved
    ]


def target_changed(
    drafts: Sequence[Mapping[str, Any]],
    raw: str | None,
    now: Mapping[str, Any],
) -> dict[str, Any] | None:
    """The target a day's earliest draft was planned against when it has
    changed since (#4994), else None; a draft without a kept target of its own
    day (saved before #4994, or moved back by an undo) says nothing."""
    kept = _snapshots(raw)
    for draft in sorted(drafts, key=lambda d: str(d.get("created_at") or "")):
        then = kept.get(str(draft.get("id")))
        if not then or then.get("date") != draft.get("meal_date"):
            continue
        if fields := changed_fields(then, now):
            return {
                "planned_with": day_target(then),
                "now": day_target(now),
                "fields": fields,
            }
    return None


def _against(value: float | None, target: Any) -> dict[str, Any]:
    """A sum against a range (below, within, above with the distance) or a
    single kcal target (its difference)."""
    if value is None or target is None:
        return {"value": value, "target": target, "status": "unknown"}
    if isinstance(target, list):
        low, high = target
        status, gap = "within", 0.0
        if value < low:
            status, gap = "below", low - value
        elif value > high:
            status, gap = "above", value - high
        return {"value": value, "target": target, "status": status, "by": round(gap, 1)}
    return {"value": value, "target": target, "difference": round(value - target, 1)}


def _moment(item: Mapping[str, Any]) -> datetime | None:
    text = str(item.get("at") or "")
    try:
        return datetime.fromisoformat(text).replace(tzinfo=None) if text else None
    except ValueError:
        return None


def _window_check(
    session: Mapping[str, Any],
    items: Sequence[Mapping[str, Any]],
    weight_kg: float | None,
) -> dict[str, Any]:
    """What the timed items put before, during and after one session."""
    start = _moment({"at": session.get("start")})
    if start is None:
        return {"name": session.get("name"), "start": None, "checked": False}
    return {
        "name": session.get("name"),
        "start": session.get("start"),
        "checked": True,
        "before": _before_check(session, start, items, weight_kg),
        "during": _during_check(session, start, items),
        "after": _after_check(session.get("after"), items, weight_kg),
    }


def _before_check(
    session: Mapping[str, Any],
    start: datetime,
    items: Sequence[Mapping[str, Any]],
    weight_kg: float | None,
) -> dict[str, Any]:
    before = _between(
        items,
        start - timedelta(hours=PRE_HOURS[1]),
        start - timedelta(hours=PRE_HOURS[0]),
    )
    pre = _sums(before)["carbs_g"] if before else 0.0
    per_kg = None if pre is None or not weight_kg else round(pre / weight_kg, 2)
    return {
        "items": len(before),
        # Carbohydrate-focused, low in fat, protein and fibre (athlete).
        "foods": [_pre_food(i) for i in before],
        "carbs_g": pre,
        "carbs_g_per_kg": per_kg,
        "check": _against(per_kg, (session.get("before") or {}).get("g_per_kg")),
    }


def _pre_food(item: Mapping[str, Any]) -> dict[str, Any]:
    shares = energy_shares(item)
    fibre = item.get("fiber_g") if "fiber_g" in item else fibre_g(item)
    return {
        "name": item.get("name") or item.get("description"),
        "energy_shares_pct": shares,
        "fiber_g": fibre,
        "pre_session": pre_session_fit(shares, fibre),
    }


def _during_check(
    session: Mapping[str, Any], start: datetime, items: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    end = _moment({"at": session.get("end")})
    during = [] if end is None else _between(items, start, end)
    hours = None if end is None else (end - start).total_seconds() / 3600
    # Without an end nothing is known to lie during the session.
    carbs = None
    if end is not None:
        carbs = _sums(during)["carbs_g"] if during else 0.0
    advised = session.get("during") or {}
    per_hour = None if carbs is None or not hours else round(carbs / hours, 1)
    low, high = advised.get("low_g"), advised.get("high_g")
    return {
        "items": len(during),
        "carbs_g": carbs,
        "carbs_g_per_h": per_hour,
        "step": advised.get("step"),
        "check": _against(per_hour, None if low is None else [low, high]),
    }


def _between(
    items: Sequence[Mapping[str, Any]], first: datetime, last: datetime
) -> list[Mapping[str, Any]]:
    return [i for i in items if (m := _moment(i)) and first <= m <= last]


def _after_check(
    after: Any, items: Sequence[Mapping[str, Any]], weight_kg: float | None
) -> dict[str, Any] | None:
    """The carbohydrates and protein the timed items put into the window after
    a session, and with a fast recovery its carbohydrates per kg and hour."""
    first = _moment({"at": (after or {}).get("from")})
    last = _moment({"at": (after or {}).get("to")})
    if first is None or last is None:
        return None
    found = _between(items, first, last)
    sums = _sums(found)
    result: dict[str, Any] = {
        "items": len(found),
        "carbs_g": sums["carbs_g"] if found else 0.0,
        "protein_g": sums["protein_g"] if found else 0.0,
        "recovery": None,
    }
    recovery = after.get("recovery")
    until = _moment({"at": (recovery or {}).get("until")})
    if until is not None and until > first and weight_kg:
        fast = _between(items, first, until)
        carbs = _sums(fast)["carbs_g"] if fast else 0.0
        hours = (until - first).total_seconds() / 3600
        rate = None if carbs is None else round(carbs / weight_kg / hours, 2)
        result["recovery"] = {
            "items": len(fast),
            "carbs_g": carbs,
            "carbs_g_per_kg_h": rate,
            "check": _against(rate, recovery["g_per_kg_h"]),
        }
    return result


def meal_count(
    profile: Mapping[str, Any], training: bool
) -> dict[str, int | None] | None:
    """The meals and snacks the athlete wants on a training or rest day
    (#5010), each None when not set; None when neither is set."""
    kind = "training" if training else "rest"
    found: dict[str, int | None] = {
        name: int(profile[key]) if str(profile.get(key) or "").isdigit() else None
        for name, key in (("meals", f"meals_{kind}"), ("snacks", f"snacks_{kind}"))
    }
    return None if found == {"meals": None, "snacks": None} else found


def meal_structure(
    entries: Sequence[Mapping[str, Any]],
    day_type: str,
    wanted: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """How many meals and snacks a day holds (#5010), information only: one
    per meal type and time; a snack, before or during a session is a snack.
    ``matches`` is None without a wish or with an entry of unknown type."""
    slots = {
        (str(e.get("meal_type")), e.get("time") or _clock(e))
        for e in entries
        if e.get("meal_type") in VALID_MEAL_TYPES
    }
    found = {
        "meals": sum(1 for kind, _ in slots if kind in MAIN_MEAL_TYPES),
        "snacks": sum(1 for kind, _ in slots if kind not in MAIN_MEAL_TYPES),
    }
    untyped = sum(1 for e in entries if e.get("meal_type") not in VALID_MEAL_TYPES)
    matches = (
        None
        if wanted is None or untyped
        else all(wanted[k] is None or wanted[k] == found[k] for k in found)
    )
    return {
        "day_type": day_type,
        "wanted": wanted,
        "found": found,
        "without_type": untyped,
        "matches": matches,
    }


def check_day(
    day_facts: Mapping[str, Any],
    proposed: Sequence[Mapping[str, Any]],
    eaten: Sequence[Mapping[str, Any]],
    weight_kg: float | None,
) -> dict[str, Any]:
    """Exact sums of a proposed day with what is already eaten, against the
    day's targets and each planned session's windows; the evening meal's
    carbohydrate when a long or hard session follows (``evening_before``)."""
    timed = [
        *(i for i in proposed if i.get("at")),
        *({"at": e.get("logged_at"), **e} for e in eaten if _clock(e)),
    ]
    # Items without a known time may lie in any window: none is short then.
    untimed = len(proposed) + len(eaten) - len(timed)
    total = _sums([*proposed, *eaten])
    targets = day_facts.get("targets") or {}
    sessions = [
        _window_check(s, timed, weight_kg) for s in day_facts.get("sessions") or ()
    ]
    if untimed:
        _unknown_when_below(sessions)
    return {
        "date": day_facts.get("date"),
        "proposed": _sums(proposed),
        "eaten": _sums(eaten),
        "total": total,
        "against_targets": {
            name: _against(total[name], targets.get(name)) for name in MACROS
        },
        # The athlete's 2 g/kg by the end of the day.
        "protein_target": _against(total["protein_g"], targets.get("protein_target_g")),
        "untimed_items": untimed,
        "sessions": sessions,
        **(
            {"evening_carbs": evening_carbs([*proposed, *eaten], weight_kg)}
            if day_facts.get("evening_before")
            else {}
        ),
    }


def _unknown_when_below(value: Any) -> None:
    """Every window check that reads "below" becomes "unknown"."""
    if isinstance(value, list):
        for item in value:
            _unknown_when_below(item)
    elif isinstance(value, dict):
        if value.get("status") == "below":
            value["status"] = "unknown"
        for item in value.values():
            _unknown_when_below(item)


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AppError(400, f"{name} muss eine Zahl sein.", reason="invalid_meal_plan")
    # The diary's bounds of one entry.
    limit = MAX_KCAL if name == "kcal" else MAX_MACRO_G
    if not math.isfinite(value) or not 0 <= value <= limit:
        raise AppError(400, f"{name} ist ungültig.", reason="invalid_meal_plan")
    return float(value)


def proposed_items(value: Any) -> list[dict[str, Any]]:
    """The checked shape of a proposal's items, unresolved."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_ITEMS:
        raise AppError(
            400,
            f"items muss 1 bis {MAX_ITEMS} Einträge enthalten.",
            reason="invalid_meal_plan",
        )
    return [_checked_item(item) for item in value]


def _checked_item(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict) or set(item) - _ITEM_KEYS:
        raise AppError(400, "Ungültiger Planeintrag.", reason="invalid_meal_plan")
    refs = [k for k in _REFERENCES if item.get(k)]
    if len(refs) > 1 or (not refs and not isinstance(item.get("kcal"), (int, float))):
        raise AppError(
            400,
            "Ein Planeintrag nennt product_id, template_id, food_id oder eigene Werte.",
            reason="invalid_meal_plan",
        )
    if item.get("meal_type") not in (None, *VALID_MEAL_TYPES):
        raise AppError(400, "Ungültiger Mahlzeittyp.", reason="invalid_meal_plan")
    if item.get("time") is not None and _at(date.min, item["time"]) is None:
        raise AppError(400, "time muss HH:MM sein.", reason="invalid_meal_plan")
    # A session slot places an item only by its time.
    if item.get("meal_type") in SESSION_MEAL_TYPES and item.get("time") is None:
        raise AppError(
            400,
            "Ein Eintrag vor oder während einer Einheit braucht eine Uhrzeit.",
            reason="invalid_meal_plan",
        )
    return item


def _stated_values(
    item: Mapping[str, Any],
) -> tuple[dict[str, Any], str, dict[str, Any]]:
    """The values an item states itself (an estimate), its name and its meal."""
    values = {
        name: None if item.get(name) is None else _number(item[name], name)
        for name in (*MACROS, "fiber_g")
    }
    name = str(item.get("name") or "")[:120]
    return values, name, {"description": name, **values}


@dataclass(frozen=True)
class PlanReads:
    """The reads the meal plan facts need; each opens its own transaction."""

    today: Callable[[], date]
    # The athlete's local time now: today's drafts whose time has passed and
    # that were not taken over count nowhere (#5032).
    now: Callable[[], datetime]
    weight_kg: Callable[[], float | None]
    energy_goal: Callable[[], str | None]
    # The planned workouts of a day (the Intervals.icu window's rows).
    workouts: Callable[[date], Sequence[Mapping[str, Any]]]
    # A day's training for the macro ranges (``training_calendar.training_day``).
    training: Callable[[date], Any]
    # Today's energy view (``read_nutrition`` energy of today), for the kcal targets.
    energy_view: Callable[[], Mapping[str, Any]]
    # Confirmed diary entries of the days start to end.
    entries: Callable[[date, date], Sequence[Mapping[str, Any]]]
    # Draft meals (planned entries) of the days start to end (#4932).
    drafts: Callable[[date, date], Sequence[Mapping[str, Any]]]
    templates: Callable[[], Sequence[Mapping[str, Any]]]
    # A product's nutrients for an amount (``calculate_product``).
    product: Callable[[str, Any, str], Mapping[str, Any]]
    # A saved meal by its id (404 when unknown).
    template: Callable[[str], Mapping[str, Any]]
    # The kept targets of the drafts (``PLAN_TARGETS_KEY``, #4994), None without.
    planned_targets: Callable[[], str | None]
    # The race days (A, B and C) of the days start to end, for the fibre note
    # on a race day and the day before (#4998).
    race_days: Callable[[date, date], Collection[date]]
    # The athlete's profile, for the meals and snacks per day (#5010).
    profile: Callable[[], Mapping[str, Any]]
    # The current manual food group and categories of stored products by id
    # (``group_hints``, #4993): a meal's frozen snapshot may predate them.
    food_hints: Callable[[Iterable[str]], Mapping[str, Mapping[str, Any]]]
    # The ids of the products and database foods a confirmed meal used
    # (``NutritionRepository.product_usage``; a draft is no use), for ``new_foods``.
    used_foods: Callable[[], Collection[str]]
    # Those of the given ids a confirmed meal used, bounded by their number
    # (``NutritionProductRepository.used_among``), for the diary's lazy read.
    used_among: Callable[[Iterable[str]], Collection[str]]
    # The active products and stored database foods with a star or "nicht
    # vorschlagen" (``NutritionProductRepository.marked``, #4993).
    marked: Callable[[], Sequence[Mapping[str, Any]]]
    # A database food's nutrients for an amount (``FoodDatabaseService.calculate``).
    food: Callable[[str, Any, str], Mapping[str, Any]]
    # The change history rows of the diary entries since an ISO time, oldest
    # first (``change_history.entity_changes``, #5006): one bounded read.
    history: Callable[[str], Sequence[Mapping[str, Any]]]


class MealPlanService:
    """Facts to plan today to today + 7 and the check of one proposed day."""

    def __init__(self, reads: PlanReads) -> None:
        self._reads = reads

    def _days(self) -> list[date]:
        today = self._reads.today()
        return [today + timedelta(days=n) for n in range(HORIZON_DAYS)]

    def _sessions(
        self, days: Sequence[date], weight: float | None
    ) -> dict[date, list[dict[str, Any]]]:
        """The planned sessions of ``days`` with their windows; the day after
        is read too, for a recovery before its first session and the evening
        before it (#4999), and returned with them."""
        found = {
            day: [session_windows(day, w, weight) for w in self._reads.workouts(day)]
            for day in [*days, days[-1] + timedelta(days=1)]
        }
        add_after_windows([s for rows in found.values() for s in rows], weight)
        return found

    def _fibre(
        self,
        day: date,
        sessions: Sequence[Mapping[str, Any]],
        entries: Sequence[Mapping[str, Any]],
        races: Collection[date],
    ) -> dict[str, Any]:
        """``day``'s fibre check: a race day or the day before, or a day with a
        session of 90 minutes or more (#4998)."""
        race_near = day in races or day + timedelta(days=1) in races
        long_day = any((s.get("duration_s") or 0) >= LONG_SESSION_S for s in sessions)
        return fibre_check(entries, race_near, long_day)

    def _day(
        self,
        day: date,
        weight: float | None,
        kcal: Mapping[str, Any],
        sessions: list[dict[str, Any]],
        tomorrow: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:
        goal = self._reads.energy_goal()
        training = bool(sessions)
        evening = evening_before(tomorrow, weight)
        count = meal_count(self._reads.profile(), training)
        return {
            "date": day.isoformat(),
            "targets": day_targets(day, weight, self._reads.training(day), kcal, goal),
            "sessions": sessions,
            # #5010: a planned session makes a training day.
            "day_type": "training" if training else "rest",
            **({"meal_count": count} if count else {}),
            **({"evening_before": evening} if evening else {}),
        }

    def facts(self) -> dict[str, Any]:
        days = self._days()
        today = days[0]
        weight = self._reads.weight_kg()
        sessions = self._sessions(days, weight)
        view = self._reads.energy_view()
        kcal = kcal_targets(view, days)
        templates = list(self._reads.templates())
        marked = list(self._reads.marked())
        # "Nicht vorschlagen" leaves the usual lists and the favourites (#4993).
        excluded = {p["id"] for p in marked if p.get("not_suggest")} | {
            str(t["id"]) for t in templates if t.get("not_suggest") and t.get("id")
        }
        offered = [t for t in templates if not t.get("not_suggest")]
        blocked = not_suggested(marked, templates)
        eaten = list(self._reads.entries(today, today))
        history = self._reads.entries(
            today - timedelta(days=USUAL_DAYS), today - timedelta(days=1)
        )
        now = self._reads.now()
        # Plan versus actual: one bounded read of the history (#5006).
        changes = self._reads.history(
            (now.astimezone(UTC) - timedelta(days=PLAN_HISTORY_DAYS)).isoformat()
        )
        counters = plan_counters(changes, templates, now, excluded)
        lost = planned_not_eaten(counters)
        # Today's drafts past their time count nowhere (#5032); they are named.
        every = self._reads.drafts(today, days[-1])
        missed = [d for d in every if past_draft(d, now)]
        drafts = [d for d in every if not past_draft(d, now)]
        planned = self._reads.planned_targets()
        used = self._reads.used_foods()
        hints = self._reads.food_hints(
            food_groups.food_ids(
                [*eaten, *history, *drafts, *(t for t in offered if t.get("favorite"))]
            )
        )
        found = []
        meals: dict[date, list[Mapping[str, Any]]] = {}
        races = set(self._reads.race_days(today, days[-1] + timedelta(days=1)))
        for n, day in enumerate(days):
            facts = self._day(
                day, weight, kcal[day], sessions[day], sessions[day + ONE_DAY]
            )
            own = [d for d in drafts if d.get("meal_date") == day.isoformat()]
            changed = target_changed(own, planned, facts["targets"])
            meals[day] = [*(eaten if day == today else ()), *own]
            found.append(
                {
                    **facts,
                    "plan": "full" if n < FULL_DAYS else "skeleton",
                    **(
                        {"eaten": {"entries": len(eaten), **_sums(eaten)}}
                        if day == today
                        else {}
                    ),
                    "drafts": _drafts_of(own, day, used),
                    **(
                        {"missed_drafts": _drafts_of(missed, day, used)["entries"]}
                        if day == today and missed
                        else {}
                    ),
                    "groups": food_groups.group_report(meals[day], hints),
                    "fibre": self._fibre(day, sessions[day], meals[day], races),
                    **energy_facts(view, day, meals[day], n < FULL_DAYS),
                    **({"target_changed": changed} if changed else {}),
                }
            )
        return {
            "weight_kg": weight,
            "source": POSITION_STAND,
            "days": found,
            "groups": group_windows(days, found, meals, history, hints),
            "variety": variety(drafts, templates),
            "new_dishes_planned": new_dishes_planned(drafts, templates, used),
            "new_dishes_budget": NEW_DISHES_BUDGET,
            "favorites": favorites(marked, offered, hints),
            "not_suggested": blocked[:NOT_SUGGESTED_LIMIT],
            **(
                {"not_suggested_more": len(blocked) - NOT_SUGGESTED_LIMIT}
                if len(blocked) > NOT_SUGGESTED_LIMIT
                else {}
            ),
            "usual_meals": usual_meals(history, templates, excluded, lost),
            "usual_foods": usual_foods(history, hints, excluded, lost),
            "plan_vs_actual": plan_vs_actual(counters, changes),
            "saved_meals": [
                {
                    key: t.get(key)
                    for key in ("id", "name", "meal_type", *MACROS, "cooked_weight_g")
                    if t.get(key) is not None
                }
                for t in offered
            ],
        }

    def check(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        try:
            day = date.fromisoformat(str(arguments.get("date") or ""))
        except ValueError:
            raise AppError(
                400, "date muss JJJJ-MM-TT sein.", reason="invalid_meal_plan"
            ) from None
        days = self._days()
        if day not in days:
            raise AppError(
                400,
                "Geprüft werden nur heute bis in sieben Tagen.",
                reason="invalid_meal_plan",
            )
        resolved = [
            self._resolved(day, item) for item in proposed_items(arguments.get("items"))
        ]
        items = [item for item, _ in resolved]
        checked = self._checked(day, items, [entry for _, entry in resolved])
        return {"ok": True, "items": items, **checked}

    def _checked(
        self,
        day: date,
        items: Sequence[Mapping[str, Any]],
        proposed: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """``items`` with what the day already holds against its targets; with
        their ``proposed`` meals (``_resolved``'s) also the day's food groups,
        which the diary's day read leaves out to stay cheap (#4993)."""
        weight = self._reads.weight_kg()
        view = self._reads.energy_view()
        kcal = kcal_targets(view, self._days())[day]
        sessions = self._sessions([day], weight)
        facts = self._day(day, weight, kcal, sessions[day], sessions[day + ONE_DAY])
        eaten = self._reads.entries(day, day)
        checked = {
            **check_day(facts, items, eaten, weight),
            "targets": facts["targets"],
            "meal_count": meal_structure(
                [*items, *eaten], facts["day_type"], facts.get("meal_count")
            ),
            "fibre": self._fibre(
                day,
                facts["sessions"],
                [*items, *eaten],
                self._reads.race_days(day, day + timedelta(days=1)),
            ),
            **energy_facts(
                view, day, [*items, *eaten], day in self._days()[:FULL_DAYS]
            ),
        }
        found = evening_session(sessions[day + ONE_DAY])
        if "evening_carbs" in checked and found is not None:
            # The session the evening is before, by its calendar name (#5060).
            checked["evening_carbs"] |= {
                "reason": found[0],
                "session": found[1].get("name"),
            }
        if proposed is not None:
            meals = [*proposed, *eaten]
            hints = self._reads.food_hints(food_groups.food_ids(meals))
            checked["groups"] = food_groups.group_report(meals, hints)
        return checked

    def draft_day(self, day: date) -> dict[str, Any] | None:
        """A day's draft meals checked as ``check`` checks a proposal (#4978), so
        the diary and the MCP tool give one answer; None outside today to
        today + 7 or without drafts."""
        if day not in self._days():
            return None
        every = self._reads.drafts(day, day)
        if not every:
            return None
        # Today's drafts past their time count nowhere (#5032).
        now = self._reads.now()
        drafts = [d for d in every if not past_draft(d, now)]
        items = [
            {**d, "at": d.get("logged_at") if d.get("logged_time_known") else None}
            for d in drafts
        ]
        checked = self._checked(day, items)
        changed = target_changed(
            drafts, self._reads.planned_targets(), checked["targets"]
        )
        return {
            **checked,
            "missed": [str(d.get("id")) for d in every if past_draft(d, now)],
            **({"target_changed": changed} if changed else {}),
        }

    def draft_groups(self, day: date) -> dict[str, Any]:
        """The food groups of the plan week and the never-eaten foods of ``day``'s
        drafts, for the diary's lazy read (#4993): the day's own read stays without
        the week's group read (#4732). The week and its numbers are those of the
        pack's ``groups.week`` (today's eaten meals and the drafts of today to
        today + 6, past ones of today left out), from one batched hint read."""
        days = self._days()
        now = self._reads.now()
        drafts = [
            d for d in self._reads.drafts(days[0], days[-1]) if not past_draft(d, now)
        ]
        eaten = list(self._reads.entries(days[0], days[0]))
        week = [d for d in drafts if str(d.get("meal_date")) <= days[6].isoformat()]
        hints = self._reads.food_hints(food_groups.food_ids([*eaten, *week]))
        window = group_window([*eaten, *week], [], hints)
        own = [d for d in drafts if d.get("meal_date") == day.isoformat()]
        # Only the day's own foods are looked up, not the whole diary's usage.
        used = self._reads.used_among(food_groups.food_ids(own)) if own else ()
        fresh = {str(d["id"]): new_foods(d, used) for d in own}
        return {
            "from": days[0].isoformat(),
            "to": days[6].isoformat(),
            **{
                key: window[key]
                for key in ("floors", "fat_sources", "saturated", "unknown")
                if key in window
            },
            "new_foods": {
                draft_id: names for draft_id, names in fresh.items() if names
            },
        }

    def day_target(self, day: date) -> dict[str, Any] | None:
        """``day``'s kcal target and carbohydrate range now, kept with a saved
        draft (#4994); None outside today to today + 7 or when it cannot be
        read: as for the diary's plan, an unreadable target never refuses a
        draft."""
        if day not in self._days():
            return None
        try:
            weight = self._reads.weight_kg()
            kcal = kcal_targets(self._reads.energy_view(), [day])[day]
            facts = self._day(day, weight, kcal, [])
        except AppError, OSError, RuntimeError, ValueError:
            return None
        return day_target(facts["targets"])

    def _stored_food(
        self, item: Mapping[str, Any]
    ) -> tuple[dict[str, Any], str, dict[str, Any]]:
        """A saved product's nutrients for the item's amount, or a database
        food's exact values (``food_id``): the values, the name and the meal."""
        food = bool(item.get("food_id"))
        found = (self._reads.food if food else self._reads.product)(
            str(item["food_id" if food else "product_id"]),
            item.get("amount"),
            str(item.get("unit") or ""),
        )
        values = {name: found.get(name) for name in MACROS}
        values["fiber_g"] = fibre_g(found)
        basis = found.get("nutrition_basis") or {}
        named = basis["ingredients"][0] if food else found.get("product")
        meal = {"nutrition_basis": basis, **{n: values[n] for n in MACROS}}
        return values, str((named or {}).get("name") or ""), meal

    def _saved_meal(
        self, item: Mapping[str, Any]
    ) -> tuple[dict[str, Any], str, dict[str, Any]]:
        """A saved meal's nutrients for the item's portions or a pot's cooked
        grams, as log_nutrition_template scales them."""
        found = self._reads.template(str(item["template_id"]))
        portions, cooked = item.get("portions"), item.get("cooked_g")
        amount, grams = _requested_amount(portions, cooked)
        factor, _ = _logged_amount(dict(found), amount, portions, grams)
        values = {name: _scaled(found.get(name), factor) for name in MACROS}
        # A saved meal's basis is the snapshot its stored values stand for.
        values["fiber_g"] = _scaled(fibre_g(found), factor)
        # The saved meal's components, scaled like its values.
        meal = {
            "nutrition_basis": found.get("nutrition_basis"),
            **{name: found.get(name) for name in MACROS},
            "scale": factor,
        }
        return values, str(found.get("name") or ""), meal

    def _resolved(
        self, day: date, item: Mapping[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """One item with its nutrients from the saved product or meal, from a
        database food's exact values, or its own values (``values`` says
        ``referenced`` or ``own``), and the meal (``entry_components`` reads
        it) its food groups are summed from; an item with own values and no
        food is unknown."""
        if item.get("product_id") or item.get("food_id"):
            values, name, meal = self._stored_food(item)
        elif item.get("template_id"):
            values, name, meal = self._saved_meal(item)
        else:
            values, name, meal = _stated_values(item)
        moment = _at(day, item.get("time")) if item.get("time") else None
        ids = food_groups.food_ids([meal])
        hints = self._reads.food_hints(ids) if ids else {}
        return {
            "name": name,
            "meal_type": item.get("meal_type"),
            "time": item.get("time"),
            "at": None if moment is None else _iso(moment),
            **{k: item[k] for k in _REFERENCES if item.get(k)},
            # A stored value of a product, saved meal or database food, or
            # the numbers the item states itself (an estimate).
            "values": "referenced" if any(item.get(k) for k in _REFERENCES) else "own",
            **values,
            "energy_shares_pct": energy_shares(values),
            # The one group of its components; None when mixed or unknown.
            "group": food_groups.item_group(meal, hints),
        }, meal
