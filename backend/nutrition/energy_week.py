"""The goal deficit of a Monday-based week, spread over its days (#4580).

Only the goal "lose" is spread. The day before a key session and the two days
before a competition take no deficit; the week's deficit (seven times the set
daily one) is shared evenly by the other days, each at most 1.5 times the set
daily deficit and never deeper than the energy availability floor allows. A cap
that binds shrinks the week's deficit; nothing is carried over. The schedule
follows the plan, not the intake, and is recomputed with every read.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import date, timedelta
from typing import Any, Final

from backend.canonical.planning_fields import KEY_SESSION
from backend.canonical.stored_sports import workout_sport_from_record
from backend.nutrition.energy_inputs import EnergySources
from backend.planning.leg_strength import key_sessions
from backend.planning.plan_checks import is_hard
from backend.planning.running_week import planned_seconds, unit_date, week_start

DAY_CAP_FACTOR: Final = 1.5
# Days before a competition without a deficit (carbohydrate loading).
COMPETITION_DAYS: Final = (1, 2)
WEEK_DAYS: Final = 7


def key_units(units: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The planned units that are key sessions: the app's rule, unless the
    athlete's ``key_session`` says yes or no."""
    live = [u for u in units if not u.get("local_deleted") and not u.get("archived")]
    automatic = {id(u) for u in key_sessions(live, is_hard)}
    return [
        unit
        for unit in live
        if unit.get(KEY_SESSION) is True
        or (unit.get(KEY_SESSION) is None and id(unit) in automatic)
    ]


def protected_days(
    week: Sequence[date],
    units: Sequence[Mapping[str, Any]],
    competitions: Collection[date],
) -> dict[date, dict[str, Any]]:
    """Each day of ``week`` that takes no deficit, with why: the day before a
    key session (its longest one, named) or one or two days before a competition.
    ``units`` reach into the following week for the Sunday."""
    keys: dict[date, Mapping[str, Any]] = {}
    for unit in sorted(key_units(units), key=planned_seconds, reverse=True):
        if (day := unit_date(unit)) is not None:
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


def week_days(day: date) -> list[date]:
    first = week_start(day)
    return [first + timedelta(days=n) for n in range(WEEK_DAYS)]


def read_protected_days(
    db: Any, sources: EnergySources, day: date
) -> dict[date, dict[str, Any]]:
    """The protected days of the week of ``day`` from the plan and competitions."""
    week = week_days(day)
    # The next week too: its Monday decides the Sunday, and the week's longest
    # session decides which units are key.
    units = sources.planned_week(db, week[0], week[-1] + timedelta(days=WEEK_DAYS))
    competitions = sources.competition_days(
        db, week[0], week[-1] + timedelta(days=max(COMPETITION_DAYS))
    )
    return protected_days(week, units, set(competitions))


def week_schedule(
    days: Sequence[date],
    set_kcal: int,
    protected: Mapping[date, Mapping[str, Any]],
    ceilings: Mapping[date, float | None],
) -> dict[str, Any]:
    """The deficit of each of ``days`` (a Monday-based week).

    ``ceilings`` is the deepest deficit a day allows by the energy availability
    floor, or None where the fat-free mass is unknown. ``capped`` is true when a
    cap held a day below its share, so the week's deficit shrank. A day's
    reason is its protection, ``availability`` where the floor held it,
    ``balance`` where it carries a protected day's share and ``none``.
    """
    free = [day for day in days if day not in protected]
    share = set_kcal * len(days) / len(free) if free else 0.0
    cap = DAY_CAP_FACTOR * set_kcal
    rows, capped = [], False
    for day in days:
        if day in protected:
            rows.append((day, 0, True, dict(protected[day])))
            continue
        ceiling = ceilings.get(day)
        floor = cap if ceiling is None else max(0.0, ceiling)
        kcal = round(min(share, cap, floor))
        capped = capped or kcal < round(share)
        kind = "none"
        if floor < min(share, cap):
            kind = "availability"
        elif protected:
            kind = "balance"
        rows.append((day, kcal, False, {"kind": kind}))
    return {
        "days": [
            {
                "date": day.isoformat(),
                "deficit_kcal": kcal,
                "protected": is_protected,
                "reason": reason,
            }
            for day, kcal, is_protected, reason in rows
        ],
        "capped": capped,
        "mean_kcal": round(sum(row[1] for row in rows) / len(days)),
    }
