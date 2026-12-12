"""Meal plan facts for today to today + 3 (#4932).

The app suggests nothing itself (#4404): an MCP client plans from these facts.
Per day they are its targets, the planned sessions with their fuelling windows
and, for today, what is already eaten; across the days the meals the athlete
really ate in the last 28 days.

The windows reuse the existing rules for the session list's long sessions
(``session_fuelling``, #4912): carbohydrates of 1 to 4 g/kg 1 to 4 hours before
(Thomas, Erdman and Burke 2016, the source of the day ranges in
``macro_ranges``) and the staged grams per hour during it. The day ranges are
``macro_ranges``'s, its fat range taken from the day's kcal target.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from statistics import median
from typing import Any, Final

from backend.nutrition.intake_totals import basis_value
from backend.nutrition.macro_ranges import macro_ranges
from backend.nutrition.session_fuelling import (
    LONG_SESSION_S,
    POSITION_STAND,
    carbohydrate_per_hour,
)

HORIZON_DAYS: Final = 4
USUAL_DAYS: Final = 28
USUAL_LIMIT: Final = 40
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


def usual_meals(
    entries: Sequence[Mapping[str, Any]], templates: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The meals of ``entries`` grouped, the most frequent first: how often and
    on how many days, the usual meal type and time, and the median amount (a
    product's) and nutrients of one serving."""
    names = template_ids(templates)
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = defaultdict(list)
    refs: dict[tuple[str, str], dict[str, Any]] = {}
    for entry in entries:
        key, ref = meal_key(entry, names)
        groups[key].append(entry)
        refs.setdefault(key, ref)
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
                "count": len(items),
                "days": len({e.get("meal_date") for e in items}),
                "meal_type": slots.most_common(1)[0][0],
                "usual_time": _median_clock(clocks),
                "last_date": newest.get("meal_date"),
                **{name: _median(e.get(name) for e in items) for name in MACROS},
                "fiber_g": _median(map(fibre_g, items)),
            }
        )
        shares = energy_shares(found[-1])
        found[-1]["energy_shares_pct"] = shares
        found[-1]["pre_session"] = pre_session_fit(shares, found[-1]["fiber_g"])
    found.sort(key=lambda m: (-m["count"], -m["days"], str(m["name"])))
    return found[:USUAL_LIMIT]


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


_GOAL_SIGN: Final = {"lose": -1, "hold": 0, "build": 1}


def kcal_targets(
    view: Mapping[str, Any], days: Sequence[date]
) -> dict[date, dict[str, Any]]:
    """Each day's kcal target from today's energy view read with ``plan``: the
    expected day total ("Tag inkl. Plan", as for tomorrow, #4591) with the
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


def _moment(item: Mapping[str, Any]) -> datetime | None:
    text = str(item.get("at") or "")
    try:
        return datetime.fromisoformat(text).replace(tzinfo=None) if text else None
    except ValueError:
        return None


@dataclass(frozen=True)
class PlanReads:
    """The reads the meal plan facts need; each opens its own transaction."""

    today: Callable[[], date]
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
    templates: Callable[[], Sequence[Mapping[str, Any]]]


class MealPlanService:
    """Facts to plan today to today + 3."""

    def __init__(self, reads: PlanReads) -> None:
        self._reads = reads

    def _days(self) -> list[date]:
        today = self._reads.today()
        return [today + timedelta(days=n) for n in range(HORIZON_DAYS)]

    def _sessions(
        self, days: Sequence[date], weight: float | None
    ) -> dict[date, list[dict[str, Any]]]:
        """The planned sessions of ``days`` with their windows; the day after
        is read too, for a recovery before its first session."""
        found = {
            day: [session_windows(day, w, weight) for w in self._reads.workouts(day)]
            for day in [*days, days[-1] + timedelta(days=1)]
        }
        add_after_windows([s for rows in found.values() for s in rows], weight)
        return {day: found[day] for day in days}

    def _day(
        self,
        day: date,
        weight: float | None,
        kcal: Mapping[str, Any],
        sessions: list[dict[str, Any]],
    ) -> dict[str, Any]:
        goal = self._reads.energy_goal()
        return {
            "date": day.isoformat(),
            "targets": day_targets(day, weight, self._reads.training(day), kcal, goal),
            "sessions": sessions,
        }

    def facts(self) -> dict[str, Any]:
        days = self._days()
        today = days[0]
        weight = self._reads.weight_kg()
        sessions = self._sessions(days, weight)
        kcal = kcal_targets(self._reads.energy_view(), days)
        templates = list(self._reads.templates())
        eaten = list(self._reads.entries(today, today))
        history = self._reads.entries(
            today - timedelta(days=USUAL_DAYS), today - timedelta(days=1)
        )
        return {
            "weight_kg": weight,
            "source": POSITION_STAND,
            "days": [
                {
                    **self._day(day, weight, kcal[day], sessions[day]),
                    **(
                        {"eaten": {"entries": len(eaten), **_sums(eaten)}}
                        if day == today
                        else {}
                    ),
                }
                for day in days
            ],
            "usual_meals": usual_meals(history, templates),
            "saved_meals": [
                {
                    key: t.get(key)
                    for key in ("id", "name", "meal_type", *MACROS, "cooked_weight_g")
                    if t.get(key) is not None
                }
                for t in templates
            ],
        }
