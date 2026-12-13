"""Race week: carbohydrate loading, the pre-race meal and the stored race
fuelling plan with its rehearsal check (#4913).

The rules are the athlete's (decisions recorded on #4913, 2026-12-12): loading
of 10-12 g/kg on each of the 2 days before the race and a pre-race meal of
1-4 g/kg 1-4 h before the start (Thomas, Erdman and Burke 2016); the plan's
g/h is checked against the duration step of ``session_fuelling`` (up to 120
g/h, flagged above 90). The plan counts as rehearsed when a run of at least
90 minutes in the last 8 weeks reached 90 % of its g/h and the athlete marked
it as tolerated (#4925). The caffeine of the linked products is read against a
reference (#4930). An MCP client writes
the plan (``save_race_fuelling_plan``) and so does the app's editor; both go
through ``RaceFuellingPlanService``. Plan text is untrusted data.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from statistics import median
from typing import Any, Final

from backend import change_history
from backend.db import race_plan_store
from backend.db.manager import DatabaseManager
from backend.db.repositories import NutritionProductRepository
from backend.errors import AppError
from backend.nutrition.energy_inputs import EnergySources
from backend.nutrition.meal_plan import fibre_g, meal_key, template_ids
from backend.nutrition.session_fuelling import (
    carbohydrate_per_hour,
    wall_clock,
    weight_on,
)

ENTITY_TYPE: Final = "race_fuelling_plan"
LOADING_G_PER_KG: Final = (10, 12)
LOADING_DAYS: Final = 2
# The loading water stays until this many days after the race (athlete F10):
# 1 g glycogen binds about 3 g water (Olsson & Saltin 1970).
WATER_DAYS_AFTER: Final = 3
# How far a race day reaches into a range: its loading before, its water after.
LOADING_REACH: Final = timedelta(days=max(LOADING_DAYS, WATER_DAYS_AFTER))
MEAL_G_PER_KG: Final = (1, 4)
# The pre-race meal lies 1 to 4 hours before the start.
MEAL_HOURS: Final = (4, 1)
# Rehearsed: a long run reached this share of the plan's g/h (athlete, F9).
REHEARSED_SHARE: Final = 0.9
# Foods that load well: eaten in the last 12 weeks, 20 g carbohydrate or more
# per portion, the best 10 (athlete, 2026-12-12, #4929).
LOADING_FOOD_WEEKS: Final = 12
LOADING_FOOD_MIN_CARBS_G: Final = 20
LOADING_FOOD_LIMIT: Final = 10
# Caffeine of the plan's products against the reference (athlete, #4930), shown as
# information only; nothing is proposed or stored. About 3 mg/kg 60 min before the
# start and up to 6 mg/kg in all (Guest et al. 2021, ISSN position stand); low doses
# before or during exercise (Spriet 2014); the late 1-2 mg/kg from a 2 h race is the
# athlete's rule, no source names it; single doses up to 200 mg and 400 mg a day are
# no safety concern for healthy adults (EFSA 2015).
CAFFEINE_PRE_MG_PER_KG: Final = 3
CAFFEINE_PRE_MINUTES_BEFORE: Final = 60
CAFFEINE_LATE_MG_PER_KG: Final = (1, 2)
CAFFEINE_LATE_FROM_S: Final = 2 * 3600
CAFFEINE_MAX_MG_PER_KG: Final = 6
CAFFEINE_EFSA_SINGLE_MG: Final = 200
CAFFEINE_EFSA_DAY_MG: Final = 400
MAX_ITEMS: Final = 60
_INVALID: Final = "Ungültiger Verpflegungsplan."

# (field, lowest, highest) of an item's optional amounts.
_AMOUNTS: Final = (("carbs_g", 0, 500), ("volume_ml", 0, 3000), ("sodium_mg", 0, 5000))


def _refuse(detail: str) -> AppError:
    return AppError(400, f"{_INVALID} {detail}", reason="invalid_race_plan")


def _number(value: Any, low: float, high: float, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _refuse(f"{name} muss eine Zahl sein.")
    try:
        number = float(value)
    except OverflowError:
        number = math.inf
    if not math.isfinite(number) or not low <= number <= high:
        raise _refuse(f"{name} liegt außerhalb von {low} bis {high}.")
    return number


def _text(value: Any, name: str, *, required: bool) -> str | None:
    if value is None and not required:
        return None
    if (
        not isinstance(value, str)
        or not 1 <= len(value.strip()) <= 200
        or any(ord(char) < 32 for char in value)
    ):
        raise _refuse(f"{name} braucht 1 bis 200 Zeichen ohne Steuerzeichen.")
    return value.strip()


def _item(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or set(raw) - {
        "minute",
        "product",
        "product_id",
        *(name for name, _, _ in _AMOUNTS),
    }:
        raise _refuse("Ein Schritt hat unbekannte Felder.")
    minute = raw.get("minute")
    if (
        isinstance(minute, bool)
        or not isinstance(minute, int)
        or not (-300 <= minute <= 1440)
    ):
        raise _refuse("minute muss eine ganze Zahl von -300 bis 1440 sein.")
    return {
        "minute": minute,
        "product": _text(raw.get("product"), "product", required=True),
        "product_id": _text(raw.get("product_id"), "product_id", required=False),
        **{
            name: _number(raw.get(name), low, high, name)
            for name, low, high in _AMOUNTS
        },
    }


def validated_plan(payload: Any, today: date) -> dict[str, Any]:
    """The plan a write may store, or 400 ``invalid_race_plan``."""
    allowed = {
        "race_date",
        "race_name",
        "start_time",
        "duration_s",
        "target_carbs_g_per_h",
        "items",
    }
    if not isinstance(payload, dict) or set(payload) - allowed:
        raise _refuse("Unbekannte Felder.")
    try:
        race_day = date.fromisoformat(str(payload.get("race_date")))
    except ValueError:
        raise _refuse("race_date muss JJJJ-MM-TT sein.") from None
    if race_day < today:
        raise _refuse("Der Renntag liegt in der Vergangenheit.")
    start = payload.get("start_time")
    if start is not None:
        text = str(start)
        try:
            parsed = time.fromisoformat(text)
        except ValueError:
            parsed = None
        if parsed is None or len(text) != 5:
            raise _refuse("start_time muss HH:MM sein.")
        start = parsed.strftime("%H:%M")
    items = payload.get("items")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise _refuse(f"items ist eine Liste von höchstens {MAX_ITEMS} Schritten.")
    return {
        "race_date": race_day.isoformat(),
        "race_name": _text(payload.get("race_name"), "race_name", required=True),
        "start_time": start,
        "duration_s": _number(payload.get("duration_s"), 1, 86400, "duration_s"),
        "target_carbs_g_per_h": _number(
            payload.get("target_carbs_g_per_h"), 0, 150, "target_carbs_g_per_h"
        ),
        "items": sorted((_item(item) for item in items), key=lambda i: i["minute"]),
    }


def loading_water_days(race_days: Iterable[date], start: date, end: date) -> set[date]:
    """The days from ``start`` to ``end`` that hold loading water: from the
    first loading day before a race to ``WATER_DAYS_AFTER`` days after it."""
    found: set[date] = set()
    for race in race_days:
        first = race - timedelta(days=LOADING_DAYS)
        last = race + timedelta(days=WATER_DAYS_AFTER)
        found.update(
            first + timedelta(days=n)
            for n in range((last - first).days + 1)
            if start <= first + timedelta(days=n) <= end
        )
    return found


def plan_g_per_h(plan: Mapping[str, Any]) -> float | None:
    """The plan's own target, else its items' carbohydrates from the start to
    the end per hour of its duration; None when unknown."""
    target = plan.get("target_carbs_g_per_h")
    if target is not None:
        return float(target)
    seconds = plan.get("duration_s")
    if not seconds:
        return None
    during = [
        item.get("carbs_g")
        for item in plan.get("items") or []
        if 0 <= item["minute"] <= seconds / 60
    ]
    if not during or any(value is None for value in during):
        return None
    return round(sum(during) / (seconds / 3600), 1)


def rehearsal(
    target: float | None, sessions: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Whether a long run of the last weeks reached 90 % of ``target`` g/h and
    the athlete marked it ``good`` (#4925). The best run is the highest of the
    runs that count, else of all runs; ``best_tolerance`` is its mark, ``None``
    when unmarked."""
    runs = [
        (
            s["during"]["carbs_g_per_h"],
            str(s["started_at_local"])[:10],
            (s.get("tolerance") or {}).get("mark"),
        )
        for s in sessions
        if s.get("sport") == "run"
        and (s.get("duration_s") or 0) >= 90 * 60
        and s["during"].get("carbs_g_per_h") is not None
    ]
    counting = [
        run
        for run in runs
        if target is not None
        and run[0] >= REHEARSED_SHARE * target
        and run[2] == "good"
    ]
    best = max(counting or runs, key=lambda run: run[:2], default=None)
    status = "no_target"
    if target is not None:
        status = "rehearsed" if counting else "not_rehearsed"
    return {
        "status": status,
        "best_g_per_h": None if best is None else best[0],
        "best_date": None if best is None else best[1],
        "best_tolerance": None if best is None else best[2],
        "needed_g_per_h": None
        if target is None
        else round(REHEARSED_SHARE * target, 1),
    }


def _step_caffeine(
    item: Mapping[str, Any], product: Mapping[str, Any] | None
) -> float | None:
    """The step's caffeine in mg: the product's value per basis scaled by the
    step's amount, which its carbohydrates give (step g / product g per basis);
    None when the product, its caffeine or carbohydrates, or the step's, is unknown."""
    per_basis = product.get("caffeine_mg") if product else None
    carbs = product.get("carbs_g") if product else None
    if per_basis is None or not carbs or item.get("carbs_g") is None:
        return None
    return round(item["carbs_g"] / carbs * per_basis, 1)


def caffeine(
    plan: Mapping[str, Any] | None,
    weight: float | None,
    products: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any] | None:
    """The plan's caffeine against the reference; None without a plan.

    A step without a known amount is unknown (``mg`` None, counted in
    ``unknown_steps``), never 0, so ``total_mg`` is the sum of the known steps.
    """
    if plan is None:
        return None
    steps = [
        {
            "minute": item["minute"],
            "product": item["product"],
            "mg": _step_caffeine(item, products.get(item.get("product_id") or "")),
        }
        for item in plan["items"]
    ]
    # An intake is what is taken at one minute: its steps count together.
    at_once: dict[int, float] = {}
    for step in steps:
        at_once[step["minute"]] = at_once.get(step["minute"], 0) + (step["mg"] or 0)
    for step in steps:
        step["above_efsa_single"] = at_once[step["minute"]] > CAFFEINE_EFSA_SINGLE_MG
    total = _total(step["mg"] for step in steps)
    long_race = (plan.get("duration_s") or 0) >= CAFFEINE_LATE_FROM_S
    return {
        "steps": steps,
        "total_mg": total,
        "unknown_steps": sum(step["mg"] is None for step in steps),
        "mg_per_kg": None if total is None or not weight else round(total / weight, 1),
        "above_max": bool(total and weight and total > CAFFEINE_MAX_MG_PER_KG * weight),
        "reference": {
            "pre_mg_per_kg": CAFFEINE_PRE_MG_PER_KG,
            "pre_minutes_before": CAFFEINE_PRE_MINUTES_BEFORE,
            "late_mg_per_kg": list(CAFFEINE_LATE_MG_PER_KG) if long_race else None,
            "max_mg_per_kg": CAFFEINE_MAX_MG_PER_KG,
            "efsa_single_mg": CAFFEINE_EFSA_SINGLE_MG,
            "efsa_day_mg": CAFFEINE_EFSA_DAY_MG,
        },
    }


def _band(weight: float | None, per_kg: tuple[int, int]) -> list[int] | None:
    return (
        None
        if weight is None
        else [round(weight * per_kg[0]), round(weight * per_kg[1])]
    )


def _carbs(entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    known = [e["carbs_g"] for e in entries if e.get("carbs_g") is not None]
    return {
        "carbs_g": round(sum(known), 1) if known else None,
        "entries": len(entries),
        "entries_without_carbs": len(entries) - len(known),
    }


def _total(values: Iterable[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return round(sum(known), 1) if known else None


def loading_foods(
    entries: Iterable[Mapping[str, Any]], templates: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The athlete's own products and saved meals, best for loading first: at
    least 20 g carbohydrate per portion as eaten and a known fibre value, ranked
    by carbohydrate per gram fibre (no fibre first, ties by carbohydrate)."""
    names = template_ids(templates)
    groups: dict[tuple[str, str], tuple[str, list[tuple[float, float]]]] = {}
    for entry in entries:
        (kind, ident), ref = meal_key(entry, names)
        carbs, fibre = entry.get("carbs_g"), fibre_g(entry)
        if kind == "text" or carbs is None or fibre is None:
            continue
        groups.setdefault((kind, ident), (ref["name"], []))[1].append((carbs, fibre))
    found: list[dict[str, Any]] = []
    for name, portions in groups.values():
        carbs = round(median(c for c, _ in portions), 1)
        fibre = round(median(f for _, f in portions), 1)
        if carbs >= LOADING_FOOD_MIN_CARBS_G:
            found.append(
                {
                    "name": name,
                    "carbs_g": carbs,
                    "fiber_g": fibre,
                    "carbs_per_fiber_g": round(carbs / fibre, 1) if fibre else None,
                }
            )
    found.sort(
        key=lambda f: (f["fiber_g"] > 0, -(f["carbs_per_fiber_g"] or 0), -f["carbs_g"])
    )
    return found[:LOADING_FOOD_LIMIT]


def _meal(
    db: Any,
    sources: EnergySources,
    race_day: date,
    start: str | None,
    weight: float | None,
) -> dict[str, Any]:
    meal: dict[str, Any] = {
        "g_per_kg": list(MEAL_G_PER_KG),
        "hours_before": list(MEAL_HOURS),
        "target_g": _band(weight, MEAL_G_PER_KG),
    }
    if start is None:
        return {**meal, "carbs_g": None, "entries": 0, "entries_without_carbs": 0}
    begin = datetime.combine(race_day, time.fromisoformat(start))
    first, last = (
        begin - timedelta(hours=MEAL_HOURS[0]),
        begin - timedelta(hours=MEAL_HOURS[1]),
    )
    # A start before 04:00 reaches into the evening before.
    entries = [
        e
        for e in sources.diary(db, first.date(), race_day)
        if (moment := _known_time(e)) is not None and first <= moment <= last
    ]
    return {**meal, **_carbs(entries)}


def _known_time(entry: Mapping[str, Any]) -> datetime | None:
    if not entry.get("logged_time_known", True):
        return None
    try:
        return wall_clock(entry["logged_at"])
    except KeyError, TypeError, ValueError:
        return None


def _linked_products(
    db: Any, plan: Mapping[str, Any] | None
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """The plan with every step linked and the own products it links to, by id.

    A step without a ``product_id`` (the app's editor sets none) links to the
    one active own product named like the step's product (trimmed, case-folded);
    with none or several it stays unlinked, so its caffeine is unknown.
    """
    if plan is None:
        return None, {}
    products = NutritionProductRepository()
    named = products.active_ids_by_name(db)
    items = []
    for item in plan["items"]:
        matches = named.get(item["product"].strip().casefold(), [])
        if not item.get("product_id") and len(matches) == 1:
            item = {**item, "product_id": matches[0]}
        items.append(item)
    ids = {item["product_id"] for item in items if item.get("product_id")}
    found = {pid: product for pid in ids if (product := products.get(db, pid))}
    return {**plan, "items": items}, found


def read_race_week(
    db: Any,
    sources: EnergySources,
    next_race: Callable[[Any, date], tuple[date, str] | None],
    session_fuelling: Callable[[], Mapping[str, Any]],
    templates: Callable[[], Sequence[Mapping[str, Any]]],
    today: date,
) -> dict[str, Any]:
    """The next race: the next A race of the calendar window, else the first
    stored plan from today on; ``race`` is None without either."""
    calendar = next_race(db, today)
    stored = race_plan_store.first_from(db, today.isoformat())
    # A plan stored for an earlier day than the calendar's A race comes first.
    if stored is not None and (
        calendar is None or stored["race_date"] < calendar[0].isoformat()
    ):
        calendar = None
    if calendar is not None:
        race_day, name = calendar
        plan = race_plan_store.get(db, race_day.isoformat())
    elif stored is not None:
        plan = stored
        race_day, name = date.fromisoformat(plan["race_date"]), plan["race_name"]
    else:
        return {"race": None}
    weights = sources.weights(db, today - timedelta(days=90), today)
    weight = weight_on(weights, today)
    loading = []
    for offset in range(LOADING_DAYS, 0, -1):
        day = race_day - timedelta(days=offset)
        entries = sources.diary(db, day, day)
        loading.append(
            {
                "date": day.isoformat(),
                "g_per_kg": list(LOADING_G_PER_KG),
                "target_g": _band(weight, LOADING_G_PER_KG),
                **_carbs(entries),
                # Known values only; the counts name the entries without one
                # (Fable on #4913: a partial sum is not the day's total).
                "fiber_g": _total(fibres := [fibre_g(e) for e in entries]),
                "entries_without_fiber": sum(v is None for v in fibres),
                "fat_g": _total(fats := [e.get("fat_g") for e in entries]),
                "entries_without_fat": sum(v is None for v in fats),
            }
        )
    target = None if plan is None else plan_g_per_h(plan)
    linked_plan, linked_products = _linked_products(db, plan)
    return {
        "race": {
            "date": race_day.isoformat(),
            "name": name,
            "from_calendar": bool(calendar),
        },
        "weight_kg": weight,
        "loading": loading,
        "loading_foods": loading_foods(
            sources.diary(db, today - timedelta(weeks=LOADING_FOOD_WEEKS), today),
            templates(),
        ),
        "pre_race_meal": _meal(
            db, sources, race_day, None if plan is None else plan["start_time"], weight
        ),
        "plan": plan,
        "plan_g_per_h": target,
        "advised": carbohydrate_per_hour(None if plan is None else plan["duration_s"]),
        "rehearsal": rehearsal(target, session_fuelling().get("sessions") or []),
        "caffeine": caffeine(linked_plan, weight, linked_products),
    }


class RaceFuellingPlanService:
    """Store a race fuelling plan with its change history; undo restores it."""

    def __init__(
        self,
        database_manager: DatabaseManager,
        utc_now: Callable[[], str],
        today: Callable[[], date],
    ) -> None:
        self._database_manager = database_manager
        self._utc_now = utc_now
        self._today = today

    def save(self, payload: Any) -> dict[str, Any]:
        """The stored plan and whether this save changed it (``changed``)."""
        plan = validated_plan(payload, self._today())
        with self._database_manager.unit_of_work() as db:
            before = race_plan_store.get(db, plan["race_date"])
            if before and all(before[k] == v for k, v in plan.items()):
                return {"plan": before, "changed": False}
            stored = race_plan_store.put(db, {**plan, "updated_at": self._utc_now()})
            change_history.record_change(
                db,
                ENTITY_TYPE,
                plan["race_date"],
                "update" if before else "create",
                before,
                stored,
            )
        return {"plan": stored, "changed": True}

    def delete(self, race_date: Any) -> dict[str, Any]:
        """Remove the plan of a race day, in the app only (athlete, #4913); undo
        puts it back. 404 ``race_plan_not_found`` without one."""
        try:
            day = date.fromisoformat(str(race_date)).isoformat()
        except ValueError:
            raise _refuse("race_date muss JJJJ-MM-TT sein.") from None
        with self._database_manager.unit_of_work() as db:
            before = race_plan_store.get(db, day)
            if before is None or not race_plan_store.delete(db, day):
                raise AppError(
                    404,
                    "Verpflegungsplan nicht gefunden.",
                    reason="race_plan_not_found",
                )
            change_history.record_change(db, ENTITY_TYPE, day, "delete", before, None)
        return before

    def current(
        self, db: Any, entity_id: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        value = race_plan_store.get(db, entity_id)
        return value, change_history.audit_projection(ENTITY_TYPE, value)

    def restore_in_transaction(
        self,
        db: Any,
        entity_id: str,
        current: dict[str, Any] | None,
        target: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Put the plan back as recorded: an undone creation removes it."""
        if target is None:
            race_plan_store.delete(db, entity_id)
            return None
        return race_plan_store.put(
            db,
            {
                # An undone delete records only the fields that held a value.
                "start_time": None,
                "duration_s": None,
                "target_carbs_g_per_h": None,
                **(current or {}),
                **target,
                "race_date": entity_id,
                "updated_at": self._utc_now(),
            },
        )
