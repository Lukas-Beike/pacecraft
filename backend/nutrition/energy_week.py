"""The goal deficit of a Monday-based week, spread over its days (#4580).

Only the goal "lose" is spread. The day before a key session and the two days
before a competition take no deficit; the week's deficit (seven times the set
daily one) is shared evenly by the other days, each at most 1.5 times the set
daily deficit and never deeper than the energy availability floor (25 kcal per
kg of fat-free mass) allows. A cap that binds shrinks the week's deficit;
nothing is carried over. The schedule follows the plan, not the intake, and is
recomputed with every read.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import date, timedelta
from typing import Any, Final

from backend.canonical.stored_sports import workout_sport_from_record
from backend.nutrition.energy_guard import EA_FLOOR_KCAL_PER_KG_FFM
from backend.nutrition.energy_inputs import EnergySources

DAY_CAP_FACTOR: Final = 1.5
# The schedule's floor (athlete decision, #4580): 25 kcal per kg fat-free mass,
# below the energy notes' 30, so the set goal stays reachable.
SCHEDULE_EA_FLOOR_KCAL_PER_KG_FFM: Final = 25
# Days before a competition without a deficit (carbohydrate loading).
COMPETITION_DAYS: Final = (1, 2)
WEEK_DAYS: Final = 7


def availability_ceiling(
    non_sport_kcal: float | None, lean_mass_kg: float | None
) -> float | None:
    """The deepest deficit a day allows by the energy availability floor, or
    None where the energy or the fat-free mass is unknown. The planned sessions'
    energy is part of the day's total and of the exercise energy alike, so only
    the day's energy without sport counts."""
    if non_sport_kcal is None or not lean_mass_kg:
        return None
    return non_sport_kcal - SCHEDULE_EA_FLOOR_KCAL_PER_KG_FFM * lean_mass_kg


def notes_gap(lean_mass_kg: float | None) -> float | None:
    """The kcal between the schedule's floor and the energy notes' 30 kcal per
    kg fat-free mass: a deficit deeper than the ceiling less this puts the day
    below 30."""
    if not lean_mass_kg:
        return None
    return (EA_FLOOR_KCAL_PER_KG_FFM - SCHEDULE_EA_FLOOR_KCAL_PER_KG_FFM) * lean_mass_kg


def protected_days(
    week: Sequence[date],
    key_units: Sequence[Mapping[str, Any]],
    competitions: Collection[date],
) -> dict[date, dict[str, Any]]:
    """Each day of ``week`` that takes no deficit, with why: the day before a
    key session (``key_units``, the longest first, which names the day) or one or
    two days before a competition. The units reach into the following week for
    the Sunday."""
    keys: dict[date, Mapping[str, Any]] = {}
    for unit in key_units:
        try:
            day = date.fromisoformat(str(unit.get("date") or "")[:10])
        except ValueError:
            continue
        keys.setdefault(day, unit)
    protected: dict[date, dict[str, Any]] = {}
    for day in week:
        if key := keys.get(day + timedelta(days=1)):
            sport = workout_sport_from_record(key).sport.value
            protected[day] = {
                "kind": "key_session_tomorrow",
                "unit": {"name": str(key.get("name") or ""), "sport": sport},
            }
        elif nearest := next(
            (n for n in COMPETITION_DAYS if day + timedelta(days=n) in competitions),
            None,
        ):
            protected[day] = {"kind": "competition", "in_days": nearest}
    return protected


def competition_days(
    competitions: Sequence[Mapping[str, Any]], start: date, end: date
) -> list[date]:
    """The event days of the stored competitions from ``start`` to ``end``."""
    days = []
    for competition in competitions:
        try:
            day = date.fromisoformat(str(competition.get("event_date") or ""))
        except ValueError:
            continue
        if start <= day <= end:
            days.append(day)
    return days


def next_a_competition(
    competitions: Sequence[Mapping[str, Any]], today: date
) -> tuple[date, str] | None:
    """The day and name of the next A-priority competition from ``today`` on."""
    races = []
    for competition in competitions:
        try:
            day = date.fromisoformat(str(competition.get("event_date") or ""))
        except ValueError:
            continue
        if day >= today and competition.get("priority") == "A":
            races.append((day, str(competition.get("name") or "")))
    return min(races, default=None)


def week_days(day: date) -> list[date]:
    first = day - timedelta(days=day.weekday())
    return [first + timedelta(days=n) for n in range(WEEK_DAYS)]


def read_protected_days(
    db: Any, sources: EnergySources, *days: date
) -> dict[date, dict[str, Any]]:
    """The protected days of the weeks of ``days`` from the plan and competitions."""
    protected: dict[date, dict[str, Any]] = {}
    for first in sorted({week_days(day)[0] for day in days}):
        week = week_days(first)
        # The next week too: its Monday decides the Sunday, and the week's longest
        # session decides which units are key.
        units = sources.key_units(db, week[0], week[-1] + timedelta(days=WEEK_DAYS))
        competitions = sources.competition_days(
            db, week[0], week[-1] + timedelta(days=max(COMPETITION_DAYS))
        )
        protected |= protected_days(week, units, set(competitions))
    return protected


def _below(kcal: int, notes: float | None) -> bool | None:
    """Whether ``kcal`` lies deeper than the notes' 30 allow; None unknown."""
    return None if notes is None else kcal > max(0, notes)


def week_schedule(
    days: Sequence[date],
    set_kcal: int,
    protected: Mapping[date, Mapping[str, Any]],
    ceilings: Mapping[date, float | None],
    gap: float | None = None,
) -> dict[str, Any]:
    """The deficit of each of ``days`` (a Monday-based week).

    ``ceilings`` is the deepest deficit a day allows by the energy availability
    floor, or None where the fat-free mass is unknown; ``gap`` (``notes_gap``)
    marks a day's ``below_30``: its deficit puts the energy availability under
    the notes' 30 kcal per kg, None without a ceiling or gap. ``capped`` is true when a
    cap held a day below its share, so the week's deficit shrank. A day's
    reason is its protection, ``availability`` where the floor held it,
    ``balance`` where it carries a protected day's share and ``none``.
    """
    free = [day for day in days if day not in protected]
    share = set_kcal * len(days) / len(free) if free else 0.0
    cap = DAY_CAP_FACTOR * set_kcal
    rows: list[tuple[date, int, bool, dict[str, Any], bool | None]] = []
    capped = False
    for day in days:
        ceiling = ceilings.get(day)
        notes = None if ceiling is None or gap is None else ceiling - gap
        if day in protected:
            # 0 kcal is never below; unknown without a fat-free mass.
            rows.append((day, 0, True, dict(protected[day]), _below(0, notes)))
            continue
        floor = cap if ceiling is None else max(0.0, ceiling)
        kcal = round(min(share, cap, floor))
        capped = capped or kcal < round(share)
        kind = "none"
        if floor < min(share, cap):
            kind = "availability"
        elif protected:
            kind = "balance"
        rows.append((day, kcal, False, {"kind": kind}, _below(kcal, notes)))
    return {
        "days": [
            {
                "date": day.isoformat(),
                "deficit_kcal": kcal,
                "protected": is_protected,
                "reason": reason,
                "below_30": below,
            }
            for day, kcal, is_protected, reason, below in rows
        ],
        "capped": capped,
        "mean_kcal": round(sum(row[1] for row in rows) / len(days)),
    }
