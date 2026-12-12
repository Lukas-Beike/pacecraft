"""Race week: carbohydrate loading, the pre-race meal and the stored race
fuelling plan with its rehearsal check (#4913).

The rules are the athlete's (decisions recorded on #4913, 2026-12-12): loading
of 10-12 g/kg on each of the 2 days before the race and a pre-race meal of
1-4 g/kg 1-4 h before the start (Thomas, Erdman and Burke 2016); the plan's
g/h is checked against the duration step of ``session_fuelling`` (up to 120
g/h, flagged above 90). The plan counts as rehearsed when a run of at least
90 minutes in the last 8 weeks reached 90 % of its g/h. The app's editor
and the MCP client write the plan through one service (#4913 P2). Plan text is
untrusted data.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from typing import Any, Final

from backend.db import race_plan_store
from backend.errors import AppError
from backend.nutrition.energy_inputs import EnergySources
from backend.nutrition.session_fuelling import (
    carbohydrate_per_hour,
    wall_clock,
    weight_on,
)

LOADING_G_PER_KG: Final = (10, 12)
LOADING_DAYS: Final = 2
MEAL_G_PER_KG: Final = (1, 4)
# The pre-race meal lies 1 to 4 hours before the start.
MEAL_HOURS: Final = (4, 1)
# Rehearsed: a long run reached this share of the plan's g/h (athlete, F9).
REHEARSED_SHARE: Final = 0.9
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
    """Whether a long run of the last weeks reached 90 % of ``target`` g/h."""
    runs = [
        (s["during"]["carbs_g_per_h"], str(s["started_at_local"])[:10])
        for s in sessions
        if s.get("sport") == "run"
        and (s.get("duration_s") or 0) >= 90 * 60
        and s["during"].get("carbs_g_per_h") is not None
    ]
    best = max(runs, default=None)
    status = "no_target"
    if target is not None:
        reached = best is not None and best[0] >= REHEARSED_SHARE * target
        status = "rehearsed" if reached else "not_rehearsed"
    return {
        "status": status,
        "best_g_per_h": None if best is None else best[0],
        "best_date": None if best is None else best[1],
        "needed_g_per_h": None
        if target is None
        else round(REHEARSED_SHARE * target, 1),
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


def read_race_week(
    db: Any,
    sources: EnergySources,
    next_race: Callable[[Any, date], tuple[date, str] | None],
    session_fuelling: Callable[[], Mapping[str, Any]],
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
        loading.append(
            {
                "date": day.isoformat(),
                "g_per_kg": list(LOADING_G_PER_KG),
                "target_g": _band(weight, LOADING_G_PER_KG),
                **_carbs(sources.diary(db, day, day)),
            }
        )
    target = None if plan is None else plan_g_per_h(plan)
    return {
        "race": {
            "date": race_day.isoformat(),
            "name": name,
            "from_calendar": bool(calendar),
        },
        "weight_kg": weight,
        "loading": loading,
        "pre_race_meal": _meal(
            db, sources, race_day, None if plan is None else plan["start_time"], weight
        ),
        "plan": plan,
        "plan_g_per_h": target,
        "advised": carbohydrate_per_hour(None if plan is None else plan["duration_s"]),
        "rehearsal": rehearsal(target, session_fuelling().get("sessions") or []),
    }
