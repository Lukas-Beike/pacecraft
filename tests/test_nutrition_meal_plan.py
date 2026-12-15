"""Meal plan facts and the check of a proposed day (#4932)."""

from __future__ import annotations

import unittest
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from backend.coach.context import coach_context_json_size
from backend.coach.mcp_packs import PACK_CHARS, McpContextPacks
from backend.errors import AppError
from backend.nutrition import meal_plan as mp
from backend.nutrition.food_database import FoodDatabaseService

TODAY = date(2026, 12, 12)
RIDE = {
    "date": "2026-12-13",
    "start": "16:00",
    "sport": "ride",
    "duration_s": 7200.0,
    "name": "Endurance",
    "intensity": 70.0,
}


def _entry(day: str, clock: str, **values: Any) -> dict[str, Any]:
    return {
        "id": f"{day}-{clock}",
        "meal_date": day,
        "logged_at": f"{day}T{clock}:00",
        "logged_time_known": True,
        "meal_type": "breakfast",
        "description": "Oats",
        "kcal": 300,
        "carbs_g": 50.0,
        "protein_g": 10.0,
        "fat_g": 5.0,
        "nutrition_basis": {"kind": "manual"},
        **values,
    }


def _product_entry(day: str, amount: float) -> dict[str, Any]:
    return _entry(
        day,
        "07:00",
        description=f"Skyr · {amount:g} g",
        nutrition_basis={
            "kind": "local_product",
            "product": {"id": "p1", "name": "Skyr"},
            "amount": amount,
            "unit": "g",
        },
    )


SPINACH = "bls:G211100"
OIL = "bls:Q120000"
# "Hafer Flocken": 50 g are 174 kcal and 26.6 g carbohydrate (test_food_database).
OATS = "bls:C133000"


def _part(food_id: str, name: str, amount: float, **values: Any) -> dict[str, Any]:
    """One database food component of a composite meal."""
    return {
        "kind": "database",
        "name": name,
        "amount": amount,
        "unit": "g",
        "fat_g": None,
        "nutrition_basis": {"kind": "database", "food": {"id": food_id, "name": name}},
        **values,
    }


def _meal(
    day: str, clock: str, *parts: dict[str, Any], **values: Any
) -> dict[str, Any]:
    basis = {"kind": "composite", "components": list(parts)}
    return _entry(day, clock, nutrition_basis=basis, **values)


def _change(entity: str, action: str, at: str, **fields: Any) -> dict[str, Any]:
    """One diary change row as ``change_history.entity_changes`` returns it;
    each field is its (before, after)."""
    return {
        "entity_id": entity,
        "action": action,
        "created_at": at,
        "fields": {k: {"before": b, "after": a} for k, (b, a) in fields.items()},
    }


def _draft_rows(
    entity: str,
    day: str,
    ends: str | None,
    *,
    at: str = "2026-12-01T08:00:00+00:00",
    edit: str | None = None,
    product: str = "p1",
    name: str = "Skyr",
) -> list[dict[str, Any]]:
    """The change rows of one draft of a product planned at ``at`` for ``day``:
    it was ``edit``ed first (a field name) and ended "eaten", "expired",
    "removed" or, None, still open."""
    basis = {
        "kind": "local_product",
        "product": {"id": product, "name": name},
        "amount": 150,
        "unit": "g",
    }
    rows = [
        _change(
            entity,
            "create",
            at,
            planned=(None, True),
            meal_date=(None, day),
            description=(None, f"{name} · 150 g"),
            nutrition_basis=(None, basis),
        )
    ]
    if edit:
        rows.append(_change(entity, "update", at, **{edit: (1, 2)}))
    if ends == "eaten":
        rows.append(
            _change(entity, "update", f"{day}T12:00:00+00:00", planned=(True, False))
        )
    elif ends == "expired":
        nightly = f"{date.fromisoformat(day) + timedelta(days=1)}T00:30:00+00:00"
        rows.append(_change(entity, "delete", nightly, meal_date=(day, None)))
    elif ends == "removed":
        rows.append(
            _change(entity, "delete", f"{day}T09:00:00+00:00", meal_date=(day, None))
        )
    return rows


def _oldest_first(*drafts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted((r for rows in drafts for r in rows), key=lambda r: r["created_at"])


VIEW = {
    "goal": {"goal": "lose", "goal_kcal": 300},
    "plan_days": [
        # A protected day takes no deficit; the next week's day its own.
        {"date": "2026-12-12", "expected_total_kcal": 2600, "deficit_kcal": 0},
        {"date": "2026-12-13", "expected_total_kcal": 3100, "deficit_kcal": 400},
        {"date": "2026-12-14", "expected_total_kcal": 2900, "deficit_kcal": 350},
        {"date": "2026-12-15", "expected_total_kcal": None, "deficit_kcal": 300},
    ],
}


def _reads(**overrides: Any) -> mp.PlanReads:
    template = {
        "id": "t1",
        "name": "Chili",
        "meal_type": "dinner",
        "kcal": 1600,
        "carbs_g": 160.0,
        "protein_g": 100.0,
        "fat_g": None,
        "cooked_weight_g": 1600.0,
    }

    def entries(start: date, end: date) -> list[dict[str, Any]]:
        if start == end:
            return [_entry(TODAY.isoformat(), "08:00")] if start == TODAY else []
        return [
            _product_entry((TODAY - timedelta(days=n)).isoformat(), 150) for n in (1, 2)
        ]

    def product(product_id: str, amount: Any, unit: str) -> dict[str, Any]:
        if product_id != "p1":
            raise AppError(404, "Produkt nicht gefunden.")
        factor = amount / 100
        return {
            "product": {"name": "Skyr"},
            "kcal": round(63 * factor, 1),
            "carbs_g": round(4 * factor, 1),
            "protein_g": round(11 * factor, 1),
            "fat_g": round(0.2 * factor, 1),
        }

    def template_by_id(template_id: str) -> dict[str, Any]:
        if template_id != "t1":
            raise AppError(404, "Mahlzeit nicht gefunden.")
        return template

    def food_by_id(food_id: str, amount: Any, unit: str) -> dict[str, Any]:
        # The food database's own calculation, as the check resolves it: no
        # fetch, no write (a fetch would call the Mock client).
        off = Mock()
        found = FoodDatabaseService(off).calculate(
            [{"food_id": food_id, "amount": amount, "unit": unit}], offline=True
        )
        off.product.assert_not_called()
        return found

    values: dict[str, Any] = {
        "today": lambda: TODAY,
        # Late evening: no draft of the test days is past yet (#5032).
        "now": lambda: datetime(2026, 12, 12, 23, 59, tzinfo=UTC),
        "weight_kg": lambda: 70.0,
        "energy_goal": lambda: "lose",
        "workouts": lambda day: [RIDE] if day.isoformat() == RIDE["date"] else [],
        "training": lambda day: (
            [{"date": day.isoformat(), "duration_s": 7200.0, "hard": False}]
            if day.isoformat() == RIDE["date"]
            else []
        ),
        "energy_view": lambda: VIEW,
        "entries": entries,
        "drafts": lambda start, end: [
            _entry("2026-12-13", "19:00", id="d1", description="Chili", kcal=400)
        ],
        "templates": lambda: [template],
        "product": product,
        "template": template_by_id,
        "planned_targets": lambda: None,
        "profile": dict,
        "race_days": lambda start, end: [],
        "food_hints": lambda ids: {},
        # Every food in the fixtures was eaten before; a test names the new ones.
        "used_foods": lambda: {"p1", SPINACH, OIL},
        "marked": list,
        "food": food_by_id,
        "history": lambda since: [],
    }
    merged = values | overrides
    # The lazy read asks about the day's foods only; by default the same set.
    merged.setdefault("used_among", lambda ids: set(ids) & set(merged["used_foods"]()))
    return mp.PlanReads(**merged)


class MealPlanRuleTests(unittest.TestCase):
    def test_usual_meals_group_a_product_by_its_id(self) -> None:
        entries = [_product_entry("2026-12-10", 150), _product_entry("2026-12-11", 250)]
        entries.append(
            _entry(
                "2026-12-11",
                "12:30",
                meal_type="lunch",
                description="Chili · 1 Portion: Topf",
            )
        )
        found = mp.usual_meals(entries, [{"id": "t1", "name": "Chili"}])
        self.assertEqual("p1", found[0]["product_id"])
        self.assertEqual(2, found[0]["count"])
        self.assertEqual(200, found[0]["amount"])
        self.assertEqual("07:00", found[0]["usual_time"])
        self.assertEqual("t1", found[1]["template_id"])
        self.assertEqual("lunch", found[1]["meal_type"])

    def test_a_habit_ranks_by_weeks_and_a_one_week_spike_is_recent(self) -> None:
        # The athlete's case (#4993): wheat rolls, a gift, eaten six times on 2
        # days of one week, rank after oats eaten once a week for 3 weeks.
        rolls = [
            _entry(
                f"2026-12-{day:02d}",
                f"{7 + n:02d}:00",
                description="Weizenbrötchen",
                nutrition_basis={"kind": "manual"},
            )
            for day in (8, 9)
            for n in range(3)
        ]
        oats = [
            _entry(day, "07:00", description="Haferflocken")
            for day in ("2026-11-24", "2026-12-01", "2026-12-08")
        ]
        found = mp.usual_meals([*rolls, *oats], [])
        self.assertEqual(
            [("Haferflocken", 3, 3, 3), ("Weizenbrötchen", 1, 2, 6)],
            [(m["name"], m["weeks"], m["days"], m["count"]) for m in found],
        )
        self.assertNotIn("recent", found[0])
        self.assertIs(True, found[1]["recent"])
        # Equal weeks: more days, then more meals, then the name.
        tied = [
            _entry("2026-12-08", "07:00", description="B"),
            _entry("2026-12-08", "08:00", description="B"),
            _entry("2026-12-08", "09:00", description="A"),
            _entry("2026-12-09", "09:00", description="C"),
            _entry("2026-12-10", "09:00", description="C"),
        ]
        self.assertEqual(["C", "B", "A"], [m["name"] for m in mp.usual_meals(tied, [])])

    def test_plan_counters_count_each_draft_once_by_how_it_ended(self) -> None:
        # #5006, hand-counted: 7 drafts of Skyr; a changed time is no change of
        # the dish, an edited draft that expired is an expiry.
        now = datetime(2026, 12, 12, 23, 59, tzinfo=UTC)
        ignored = [
            # The creation of this draft left the capped history.
            _change("x", "update", "2026-12-02T12:00:00+00:00", planned=(True, False)),
            # A meal entered as eaten is no draft.
            _change("y", "create", "2026-12-02T12:00:00+00:00", planned=(None, False)),
        ]
        rows = _oldest_first(
            _draft_rows("a", "2026-12-02", "eaten"),
            _draft_rows("b", "2026-12-03", "eaten", edit="meal_type"),
            _draft_rows("c", "2026-12-04", "eaten", edit="kcal"),
            _draft_rows("d", "2026-12-05", "expired"),
            _draft_rows("e", "2026-12-06", "removed"),
            _draft_rows("f", "2026-12-14", None),
            _draft_rows("g", "2026-12-07", "expired", edit="description"),
            ignored,
        )
        found = mp.plan_counters(rows, [], now)
        self.assertEqual({("product_id", "p1")}, set(found))
        self.assertEqual("Skyr", found[("product_id", "p1")]["name"])
        self.assertEqual(
            {"planned": 7, "eaten": 2, "changed": 1, "expired": 2, "removed": 1},
            dict(found[("product_id", "p1")]["all"]),
        )

    def test_an_undo_reopens_or_drops_a_draft(self) -> None:
        # undo_service records the entry before and after the undo: an undone
        # confirmation or delete sets planned true again, an undone creation
        # takes the planned entry away. Hand-counted: a (confirmed, undone,
        # then expired) and c (deleted, undone, still open) are 2 plans with one
        # expiry; b (created, undone) is no plan.
        now = datetime(2026, 12, 12, 23, 59, tzinfo=UTC)
        rows = _oldest_first(
            _draft_rows("a", "2026-12-02", "eaten"),
            [_change("a", "undo", "2026-12-02T13:00:00+00:00", planned=(False, True))],
            [
                _change(
                    "a",
                    "delete",
                    "2026-12-03T00:30:00+00:00",
                    meal_date=("2026-12-02", None),
                )
            ],
            _draft_rows("b", "2026-12-03", None),
            [_change("b", "undo", "2026-12-03T09:00:00+00:00", planned=(True, None))],
            _draft_rows("c", "2026-12-04", "removed"),
            [_change("c", "undo", "2026-12-04T10:00:00+00:00", planned=(None, True))],
        )
        found = mp.plan_counters(rows, [], now)
        self.assertEqual(
            {"planned": 2, "expired": 1}, dict(found[("product_id", "p1")]["all"])
        )

    def test_a_composite_draft_counts_for_its_foods_and_its_saved_meal(self) -> None:
        basis = {
            "kind": "composite",
            "components": [_part(SPINACH, "Spinat", 100), _part(OIL, "Öl", 10)],
        }
        rows = [
            _change(
                "a",
                "create",
                "2026-12-01T08:00:00+00:00",
                planned=(None, True),
                description=(None, "Chili · 1 Portion: Topf"),
                nutrition_basis=(None, basis),
            ),
            _change("a", "update", "2026-12-01T12:00:00+00:00", planned=(True, False)),
        ]
        now = datetime(2026, 12, 12, 23, 59, tzinfo=UTC)
        found = mp.plan_counters(rows, [{"id": "t1", "name": "Chili"}], now, {OIL})
        self.assertEqual({("food_id", SPINACH), ("template_id", "t1")}, set(found))
        self.assertEqual(
            [("Chili", {"planned": 1, "eaten": 1})],
            [
                (
                    found[("template_id", "t1")]["name"],
                    dict(found[("template_id", "t1")]["all"]),
                )
            ],
        )

    def test_a_delete_after_the_drafts_local_day_is_an_expiry(self) -> None:
        # 23:30 UTC is 00:30 of the next day in Berlin: the nightly expiry there,
        # a removal on the day itself for a clock in UTC.
        rows = [
            *_draft_rows("a", "2026-12-05", None),
            _change(
                "a",
                "delete",
                "2026-12-05T23:30:00+00:00",
                meal_date=("2026-12-05", None),
            ),
        ]
        for zone, ended in ((ZoneInfo("Europe/Berlin"), "expired"), (UTC, "removed")):
            now = datetime(2026, 12, 12, 23, 59, tzinfo=zone)
            found = mp.plan_counters(rows, [], now)
            self.assertEqual(
                {"planned": 1, ended: 1}, dict(found[("product_id", "p1")]["all"])
            )

    def test_an_item_planned_three_times_and_never_eaten_ranks_behind_habits(
        self,
    ) -> None:
        # #5006: Skyr is eaten in 3 weeks, oats in 2; three Skyr drafts of
        # 2026-12-01 to 03 were lost and Skyr was not eaten since, so oats rank
        # first, until Skyr is eaten as planned or logged directly.
        def meal(day: str, product: str, name: str) -> dict[str, Any]:
            return _entry(
                day,
                "07:00",
                description=name,
                nutrition_basis={
                    "kind": "local_product",
                    "product": {"id": product, "name": name},
                    "amount": 100,
                    "unit": "g",
                },
            )

        diary = [
            *(
                meal(day, "p1", "Skyr")
                for day in ("2026-11-17", "2026-11-24", "2026-11-30")
            ),
            *(meal(day, "o1", "Oats") for day in ("2026-11-24", "2026-12-01")),
        ]

        def order(
            rows: list[dict[str, Any]], logged: tuple[dict[str, Any], ...] = ()
        ) -> dict[str, Any]:
            facts = mp.MealPlanService(
                _reads(
                    entries=lambda start, end: (
                        [] if start == end else [*diary, *logged]
                    ),
                    history=lambda since: rows,
                )
            ).facts()
            return {
                "meals": [m.get("planned_not_eaten") for m in facts["usual_meals"]],
                "foods": [f.get("planned_not_eaten") for f in facts["usual_foods"]],
                "names": [m["name"] for m in facts["usual_meals"]],
                "food_names": [f["name"] for f in facts["usual_foods"]],
            }

        lost = [
            _draft_rows(
                f"d{n}", f"2026-12-0{n}", "expired", at=f"2026-12-0{n}T08:00:00+00:00"
            )
            for n in (1, 2, 3)
        ]
        found = order(_oldest_first(*lost))
        self.assertEqual(["Oats", "Skyr"], found["names"])
        self.assertEqual([None, 3], found["meals"])
        self.assertEqual(["Oats", "Skyr"], found["food_names"])
        self.assertEqual([None, 3], found["foods"])
        # Twice, or once of them ended open, or planned before the last 4 weeks:
        # no mark and the habit order.
        for rows in (
            _oldest_first(*lost[:2]),
            _oldest_first(*lost[:2], _draft_rows("o", "2026-12-14", None)),
            _oldest_first(
                *(
                    _draft_rows(
                        f"e{n}",
                        f"2026-11-0{n}",
                        "expired",
                        at=f"2026-11-0{n}T08:00:00+00:00",
                    )
                    for n in (1, 2, 3)
                )
            ),
        ):
            self.assertEqual(["Skyr", "Oats"], order(rows)["names"])
        # Logged directly on or after the oldest lost draft's day (a scan, a
        # relog): eaten, so no mark and no demotion; a day before it changes
        # nothing.
        direct = order(_oldest_first(*lost), (meal("2026-12-04", "p1", "Skyr"),))
        self.assertEqual(["Skyr", "Oats"], direct["names"])
        self.assertEqual([None, None], direct["meals"])
        self.assertEqual([None, None], direct["foods"])
        before = order(_oldest_first(*lost), (meal("2026-11-30", "p1", "Skyr"),))
        self.assertEqual(["Oats", "Skyr"], before["names"])
        # Eaten once as planned: the mark goes.
        eaten = _oldest_first(*lost, _draft_rows("a", "2026-12-08", "eaten"))
        self.assertEqual(["Skyr", "Oats"], order(eaten)["names"])
        self.assertEqual([None, None], order(eaten)["meals"])

    def test_usual_foods_come_from_composite_and_saved_meal_components(self) -> None:
        # A food is a saved product or database food id, whatever meal held it.
        meals = [
            _meal(
                "2026-11-24",
                "12:00",
                _part(SPINACH, "Spinat roh", 150, kcal=34.5, fat_g=0.5),
                _part(OIL, "Olivenöl", 10, kcal=88, fat_g=10),
            ),
            _meal("2026-12-01", "12:00", _part(SPINACH, "Spinat roh", 250, kcal=57.5)),
            # A saved product used on its own: product_id, not food_id.
            _product_entry("2026-12-08", 200),
            _product_entry("2026-12-08", 100),
            _entry("2026-12-09", "09:00"),
        ]
        hints = {"p1": {"categories": ["en:dairies"]}}
        found = mp.usual_foods(meals, hints)
        # Weeks, days, then meals: the 2 skyr meals of one day beat the oil.
        self.assertEqual(["Spinat roh", "Skyr", "Olivenöl"], [f["name"] for f in found])
        spinach = found[0]
        self.assertEqual(SPINACH, spinach["food_id"])
        self.assertEqual("vegetables", spinach["group"])
        self.assertEqual((2, 2, 200.0, "g"), (
            spinach["days"], spinach["weeks"], spinach["amount"], spinach["unit"]
        ))  # fmt: skip
        self.assertNotIn("recent", spinach)
        # 34.5 g of 150 g and 57.5 of 250 g: 23 kcal per 100 g.
        self.assertEqual(23.0, spinach["per_100"]["kcal"])
        self.assertIsNone(spinach["per_100"]["protein_g"])
        skyr = found[1]
        self.assertEqual(
            ("p1", "dairy", True), (skyr["product_id"], skyr["group"], skyr["recent"])
        )
        self.assertNotIn("food_id", skyr)
        # Without a hint the group of that product is unknown.
        self.assertIsNone(mp.usual_foods(meals, {})[1]["group"])

    def test_variety_names_main_meals_on_more_than_three_planned_days(self) -> None:
        def draft(day: int, kind: str, text: str) -> dict[str, Any]:
            return _entry(
                f"2026-12-{day:02d}", "19:00", meal_type=kind, description=text
            )

        saved: list[dict[str, Any]] = [
            {"id": "t1", "name": "Chili", "cooked_weight_g": 1600},
            {"id": "t2", "name": "Salat"},
        ]
        drafts = [
            # Salad: dinner on 4 days. The pot Chili: 5 days, exempt.
            *(draft(day, "dinner", "Salat · 1 Portion") for day in (12, 13, 14, 15)),
            *(draft(day, "dinner", "Chili · 1 Portion") for day in range(12, 17)),
            # Breakfast and snacks may repeat; 3 lunches are within the rule.
            *(draft(day, "breakfast", "Oats") for day in range(12, 17)),
            *(draft(day, "snack", "Riegel") for day in range(12, 17)),
            *(draft(day, "lunch", "Suppe") for day in (12, 13, 14)),
        ]
        found = mp.variety(drafts, saved)
        self.assertEqual(3, found["max_days"])
        self.assertEqual(
            [("Salat", ["2026-12-12", "2026-12-13", "2026-12-14", "2026-12-15"])],
            [(r["name"], r["planned_days"]) for r in found["repeated"]],
        )
        self.assertEqual("t2", found["repeated"][0]["template_id"])
        # A third day fewer, or a pot saved without its cooked weight: changes it.
        self.assertEqual([], mp.variety(drafts[:3] + drafts[4:], saved)["repeated"])
        no_pot = [{"id": "t1", "name": "Chili"}, saved[1]]
        self.assertEqual(
            ["Chili", "Salat"],
            [r["name"] for r in mp.variety(drafts, no_pot)["repeated"]],
        )

    def test_an_unknown_time_gives_no_usual_time(self) -> None:
        found = mp.usual_meals(
            [_entry("2026-12-10", "09:00", logged_time_known=False)], []
        )
        self.assertIsNone(found[0]["usual_time"])
        self.assertEqual("2026-12-10-09:00", found[0]["entry_id"])

    def test_a_long_session_has_both_windows(self) -> None:
        session = mp.session_windows(date(2026, 12, 13), RIDE, 70.0)
        self.assertEqual("2026-12-13T12:00", session["before"]["from"])
        self.assertEqual("2026-12-13T15:00", session["before"]["to"])
        self.assertEqual([70, 280], session["before"]["carbs_g"])
        self.assertEqual("2026-12-13T18:00", session["end"])
        self.assertEqual(
            (30, 60), (session["during"]["low_g"], session["during"]["high_g"])
        )

    def test_a_short_session_without_start_has_no_pre_target(self) -> None:
        session = mp.session_windows(
            date(2026, 12, 13), {"sport": "run", "duration_s": 2400.0}, 70.0
        )
        self.assertIsNone(session["start"])
        self.assertIsNone(session["before"]["carbs_g"])
        self.assertNotIn("from", session["before"])
        self.assertIsNone(session["during"])

    def test_kcal_targets_take_the_week_deficit_and_keep_a_protected_day(self) -> None:
        days = [TODAY + timedelta(days=n) for n in range(4)]
        found = mp.kcal_targets(VIEW, days)
        self.assertEqual(2600, found[days[0]]["kcal"])
        self.assertEqual(2700, found[days[1]]["kcal"])
        self.assertEqual(2550, found[days[2]]["kcal"])
        self.assertIsNone(found[days[3]]["kcal"])
        self.assertEqual(-300, found[days[3]]["goal_change_kcal"])
        build = {**VIEW, "goal": {"goal": "build", "goal_kcal": 250}}
        self.assertEqual(3350, mp.kcal_targets(build, days)[days[1]]["kcal"])
        self.assertEqual(
            3100, mp.kcal_targets({**VIEW, "goal": None}, days)[days[1]]["kcal"]
        )

    def test_the_check_keeps_an_unknown_sum_unknown(self) -> None:
        facts = {
            "date": "2026-12-13",
            "targets": {"kcal": 2700, "carbs_g": [420, 700]},
            "sessions": [mp.session_windows(date(2026, 12, 13), RIDE, 70.0)],
        }
        items = [
            {
                "at": "2026-12-13T13:00",
                "kcal": 700,
                "carbs_g": 140.0,
                "protein_g": 20.0,
                "fat_g": 10.0,
            },
            {
                "at": "2026-12-13T17:00",
                "kcal": 400,
                "carbs_g": 100.0,
                "protein_g": None,
                "fat_g": 0.0,
            },
        ]
        result = mp.check_day(facts, items, [], 70.0)
        self.assertEqual(1100, result["total"]["kcal"])
        self.assertIsNone(result["total"]["protein_g"])
        self.assertEqual(-1600, result["against_targets"]["kcal"]["difference"])
        self.assertEqual("below", result["against_targets"]["carbs_g"]["status"])
        self.assertEqual(180, result["against_targets"]["carbs_g"]["by"])
        ride = result["sessions"][0]
        self.assertEqual(2.0, ride["before"]["carbs_g_per_kg"])
        self.assertEqual("within", ride["before"]["check"]["status"])
        self.assertEqual(50.0, ride["during"]["carbs_g_per_h"])
        self.assertEqual("within", ride["during"]["check"]["status"])

    def test_the_after_window_adds_recovery_only_before_a_second_session(self) -> None:
        day = date(2026, 12, 13)
        morning = mp.session_windows(day, {**RIDE, "start": "08:00"}, 70.0)
        evening = mp.session_windows(day, {**RIDE, "start": "17:00"}, 70.0)
        alone = mp.session_windows(day + timedelta(days=2), RIDE, 70.0)
        mp.add_after_windows([morning, evening, alone], 70.0)
        self.assertEqual("2026-12-13T12:00", morning["after"]["to"])
        recovery = morning["after"]["recovery"]
        self.assertEqual("2026-12-13T14:00", recovery["until"])
        self.assertEqual([70, 84], recovery["carbs_g_per_h"])
        # The evening ride's next session is 2 days later: a window, no target.
        self.assertIsNone(evening["after"]["recovery"])
        self.assertIsNone(alone["after"]["recovery"])
        untimed = mp.session_windows(day, {"sport": "run", "duration_s": 3000}, 70.0)
        mp.add_after_windows([untimed], 70.0)
        self.assertIsNone(untimed["after"])

    def test_the_check_sums_the_after_window_and_its_recovery(self) -> None:
        day = date(2026, 12, 13)
        sessions = [
            mp.session_windows(day, {**RIDE, "start": "08:00"}, 70.0),
            mp.session_windows(day, {**RIDE, "start": "17:00"}, 70.0),
        ]
        mp.add_after_windows(sessions, 70.0)
        facts = {"date": day.isoformat(), "targets": {}, "sessions": sessions}
        items = [
            {
                "at": "2026-12-13T10:30",
                "kcal": 600,
                "carbs_g": 100.0,
                "protein_g": 30.0,
                "fat_g": 5.0,
            },
            {
                "at": "2026-12-13T13:30",
                "kcal": 400,
                "carbs_g": 80.0,
                "protein_g": 10.0,
                "fat_g": 2.0,
            },
        ]
        after = mp.check_day(facts, items, [], 70.0)["sessions"][0]["after"]
        self.assertEqual((100.0, 30.0), (after["carbs_g"], after["protein_g"]))
        # 180 g over the first 4 hours of a 70 kg athlete: 0.64 g/kg per hour.
        self.assertEqual(0.64, after["recovery"]["carbs_g_per_kg_h"])
        self.assertEqual("below", after["recovery"]["check"]["status"])

    def test_shares_and_fibre_describe_a_meal_before_a_session(self) -> None:
        self.assertEqual(
            {"carbs_g": 80, "protein_g": 10, "fat_g": 9},
            mp.energy_shares({"kcal": 400, "carbs_g": 80, "protein_g": 10, "fat_g": 4}),
        )
        self.assertEqual(
            {"carbs_g": None, "protein_g": None, "fat_g": None},
            mp.energy_shares({"kcal": 0, "carbs_g": 1}),
        )
        product = {
            "kind": "local_product",
            "product": {"id": "p", "basis_amount": 100, "fiber_g": 10},
            "amount": 50,
        }
        self.assertEqual(5.0, mp.fibre_g({"nutrition_basis": product}))
        # A composed meal as the component calculator stores it: each part's
        # origin under its own nutrition_basis.
        oats = {
            "kind": "local_product",
            "amount": 80,
            "nutrition_basis": product | {"amount": 80},
        }
        banana = {
            "kind": "database",
            "amount": 120,
            "nutrition_basis": {
                "kind": "database",
                "food": {"per_100": {"fiber_g": 2.0}},
            },
        }
        composite = {"kind": "composite", "components": [oats, banana]}
        self.assertEqual(10.4, mp.fibre_g({"nutrition_basis": composite}))
        unknown = {
            **banana,
            "nutrition_basis": {"kind": "database", "food": {"per_100": {}}},
        }
        self.assertIsNone(
            mp.fibre_g(
                {"nutrition_basis": {**composite, "components": [oats, unknown]}}
            )
        )
        self.assertIsNone(mp.fibre_g({"nutrition_basis": {"kind": "manual"}}))
        self.assertIsNone(
            mp.fibre_g({"nutrition_basis": {"kind": "composite", "components": [{}]}})
        )

    def test_untimed_items_leave_no_window_short(self) -> None:
        day = date(2026, 12, 13)
        facts = {
            "date": day.isoformat(),
            "targets": {"protein_target_g": 140},
            "sessions": [mp.session_windows(day, RIDE, 70.0)],
        }
        items = [
            {"at": None, "kcal": 700, "carbs_g": 140.0, "protein_g": 30.0, "fat_g": 5.0}
        ]
        result = mp.check_day(facts, items, [], 70.0)
        self.assertEqual(1, result["untimed_items"])
        ride = result["sessions"][0]
        self.assertEqual(0.0, ride["before"]["carbs_g"])
        self.assertEqual("unknown", ride["before"]["check"]["status"])
        self.assertEqual("unknown", ride["during"]["check"]["status"])
        self.assertEqual(-110, result["protein_target"]["difference"])
        timed = mp.check_day(facts, [{**items[0], "at": "2026-12-13T07:00"}], [], 70.0)
        self.assertEqual(0, timed["untimed_items"])
        self.assertEqual("below", timed["sessions"][0]["before"]["check"]["status"])

    def test_targets_follow_the_long_runs_and_rides_and_a_known_duration(self) -> None:
        day = date(2026, 12, 13)
        # The session list's rule (#4912): its duration, whatever the sport.
        long = {**RIDE, "sport": "strength", "duration_s": float(mp.LONG_SESSION_S)}
        self.assertEqual(
            [70, 280], mp.session_windows(day, long, 70.0)["before"]["carbs_g"]
        )
        short = mp.session_windows(
            day, {**long, "duration_s": mp.LONG_SESSION_S - 60.0}, 70.0
        )
        self.assertIsNone(short["before"]["carbs_g"])
        self.assertIsNone(short["during"])
        # Its time windows stay.
        self.assertEqual("2026-12-13T12:00", short["before"]["from"])
        # A duration of 0 is unknown.
        zero = mp.session_windows(day, {**RIDE, "duration_s": 0}, 70.0)
        self.assertIsNone(zero["end"])
        result = mp.check_day(
            {"date": day.isoformat(), "targets": {}, "sessions": [zero]}, [], [], 70.0
        )
        self.assertIsNone(result["sessions"][0]["during"]["carbs_g"])
        # A brick session that starts as the ride ends gives no recovery.
        brick = mp.session_windows(
            day, {**RIDE, "start": "18:00", "sport": "run"}, 70.0
        )
        ride = mp.session_windows(day, RIDE, 70.0)
        mp.add_after_windows([ride, brick], 70.0)
        self.assertIsNone(ride["after"]["recovery"])

    def test_the_pre_session_fit_decides_on_the_known_values(self) -> None:
        toast = mp.energy_shares(
            {"kcal": 300, "carbs_g": 60, "protein_g": 8, "fat_g": 3}
        )
        self.assertEqual(
            {"fits": True, "failed": [], "missing": []}, mp.pre_session_fit(toast, 2.0)
        )
        # At the limits it still fits: 50 % carbohydrate, 25 % fat and protein, 8 g.
        edge = {"carbs_g": 50, "fat_g": 25, "protein_g": 25}
        self.assertTrue(mp.pre_session_fit(edge, 8.0)["fits"])
        eggs = mp.energy_shares(
            {"kcal": 300, "carbs_g": 3, "protein_g": 20, "fat_g": 22}
        )
        self.assertEqual(
            ["carbs_g", "fat_g", "protein_g"], mp.pre_session_fit(eggs, None)["failed"]
        )
        self.assertEqual(["fiber_g"], mp.pre_session_fit(toast, None)["missing"])
        self.assertTrue(mp.pre_session_fit(toast, None)["fits"])
        self.assertEqual(
            ["fiber_g"], mp.pre_session_fit({**toast, "carbs_g": 60}, 9.0)["failed"]
        )
        unknown = mp.pre_session_fit(mp.energy_shares({"kcal": None}), None)
        self.assertIsNone(unknown["fits"])

    def test_invalid_items_are_refused(self) -> None:
        for items in (
            [],
            [{"product_id": "p1", "template_id": "t1"}],
            [{"product_id": "p1", "food_id": "bls:C133000"}],
            [{"name": "x"}],
            [{"kcal": 1, "time": "25:99"}],
            [{"kcal": 1, "meal_type": "brunch"}],
            [{"kcal": 1, "unknown": 1}],
            [{"kcal": 1, "meal_type": "during_session"}],
        ):
            with self.subTest(items=items), self.assertRaises(AppError):
                mp.proposed_items(items)


class MealPlanServiceTests(unittest.TestCase):
    def test_facts_cover_today_to_plus_seven(self) -> None:
        facts = mp.MealPlanService(_reads()).facts()
        self.assertEqual(
            [(TODAY + timedelta(days=n)).isoformat() for n in range(8)],
            [d["date"] for d in facts["days"]],
        )
        # #4994: today to today + 3 in full, the days after as a skeleton.
        self.assertEqual(
            ["full"] * 4 + ["skeleton"] * 4, [d["plan"] for d in facts["days"]]
        )
        self.assertTrue(all("target_changed" not in d for d in facts["days"]))
        today, ride_day = facts["days"][0], facts["days"][1]
        self.assertEqual(300, today["eaten"]["kcal"])
        self.assertNotIn("eaten", ride_day)
        self.assertEqual("Endurance", ride_day["sessions"][0]["name"])
        # 2 h of training: 6-10 g/kg (macro_ranges).
        self.assertEqual([420, 700], ride_day["targets"]["carbs_g"])
        self.assertEqual([60, 90], ride_day["targets"]["fat_g"])
        self.assertEqual(140, ride_day["targets"]["protein_target_g"])
        self.assertIsNone(ride_day["sessions"][0]["after"]["recovery"])
        self.assertEqual("p1", facts["usual_meals"][0]["product_id"])
        self.assertEqual("t1", facts["saved_meals"][0]["id"])

    def test_plan_vs_actual_names_the_window_and_the_most_planned_items(self) -> None:
        # #5006: the pack reads the history once, for the last 56 days.
        asked: list[str] = []

        def history(since: str) -> list[dict[str, Any]]:
            asked.append(since)
            return rows

        rows = _oldest_first(
            _draft_rows("a", "2026-12-02", "eaten", at="2026-11-20T08:00:00+00:00"),
            _draft_rows("b", "2026-12-03", "expired"),
            _draft_rows("c", "2026-12-04", "removed"),
            # Lost drafts rank before plans still open, then more plans.
            _draft_rows("d", "2026-12-05", None, product="p2", name="Reis"),
            _draft_rows("g", "2026-12-05", "removed", product="p5", name="Brot"),
            # An excluded item is left out.
            *(
                _draft_rows(f"e{n}", "2026-12-06", None, product="p3", name="Oats")
                for n in range(2)
            ),
            *(_draft_rows(f"f{n}", "2026-12-06", None, product="p4") for n in range(5)),
        )
        marked = [{"id": "p4", "origin": "own", "name": "X", "not_suggest": True}]
        service = mp.MealPlanService(_reads(history=history, marked=lambda: marked))
        found = service.facts()["plan_vs_actual"]
        self.assertEqual(["2026-10-17T23:59:00+00:00"], asked)
        self.assertEqual(56, found["window_days"])
        self.assertEqual("2026-11-20", found["since"])
        # Hand-counted: 3 plans with 2 lost, 1 plan with 1 lost, then 2 open and 1.
        self.assertEqual(
            [
                {
                    "name": "Skyr",
                    "product_id": "p1",
                    "planned": 3,
                    "eaten": 1,
                    "expired": 1,
                    "removed": 1,
                },
                {"name": "Brot", "product_id": "p5", "planned": 1, "removed": 1},
                {"name": "Oats", "product_id": "p3", "planned": 2},
                {"name": "Reis", "product_id": "p2", "planned": 1},
            ],
            found["items"],
        )
        # No history: the window alone.
        self.assertEqual(
            {"window_days": 56, "items": []},
            mp.MealPlanService(_reads()).facts()["plan_vs_actual"],
        )

    def test_a_target_changed_since_planning_shows_until_it_matches_again(
        self,
    ) -> None:
        # #4994: the ride day's target is 3100 - 400 = 2700 kcal, 420-700 g.
        def service(kcal: float, carbs: list[int], day: str = "2026-12-13") -> Any:
            kept = mp.snapshots_with(
                None,
                "d1",
                date.fromisoformat(day),
                {"kcal": kcal, "carbs_g": carbs},
                TODAY,
            )
            return mp.MealPlanService(_reads(planned_targets=lambda: kept))

        moved = service(2500, [420, 700])
        expected = {
            "planned_with": {"kcal": 2500, "carbs_g": [420, 700]},
            "now": {"kcal": 2700, "carbs_g": [420, 700]},
            "fields": ["kcal"],
        }
        self.assertEqual(expected, moved.facts()["days"][1]["target_changed"])
        found = moved.draft_day(date(2026, 12, 13))
        assert found is not None
        self.assertEqual(expected, found["target_changed"])
        # Within 5 %, also a weigh-in's few grams of range: nothing.
        for kcal, carbs in ((2650, [420, 700]), (2700, [418, 702])):
            with self.subTest(kcal=kcal, carbs=carbs):
                self.assertNotIn(
                    "target_changed", service(kcal, carbs).facts()["days"][1]
                )
        # Another range: changed, named as such.
        ranged = service(2700, [300, 500]).facts()["days"][1]["target_changed"]
        self.assertEqual(
            ([300, 500], ["carbs_g"]),
            (ranged["planned_with"]["carbs_g"], ranged["fields"]),
        )
        # A target kept for another day (a moved draft whose move was undone)
        # and the other days say nothing.
        self.assertNotIn(
            "target_changed", service(2500, [420, 700], "2026-12-14").facts()["days"][1]
        )
        self.assertTrue(
            all(
                "target_changed" not in d
                for i, d in enumerate(moved.facts()["days"])
                if i != 1
            )
        )

    def test_the_kept_target_is_none_outside_the_week_or_unreadable(self) -> None:
        service = mp.MealPlanService(_reads())
        self.assertEqual(
            {"kcal": 2700, "carbs_g": [420, 700]},
            service.day_target(date(2026, 12, 13)),
        )
        self.assertIsNone(service.day_target(date(2026, 12, 20)))

        def broken() -> Any:
            raise AppError(503, "Energie nicht lesbar.")

        self.assertIsNone(
            mp.MealPlanService(_reads(energy_view=broken)).day_target(TODAY)
        )

    def test_saving_a_draft_replans_its_day_and_past_days_drop(self) -> None:
        old = mp.snapshots_with(
            "not json", "d0", date(2026, 12, 11), {"kcal": 1, "carbs_g": None}, TODAY
        )
        kept = mp.snapshots_with(
            old, "d1", date(2026, 12, 13), {"kcal": 2, "carbs_g": [1, 2]}, TODAY
        )
        kept = mp.snapshots_with(
            kept, "d2", date(2026, 12, 14), {"kcal": 5, "carbs_g": None}, TODAY
        )
        # A new draft of 12-13 plans the day again: d1 takes its target too.
        kept = mp.snapshots_with(
            kept, "d3", date(2026, 12, 13), {"kcal": 3, "carbs_g": [1, 3]}, TODAY
        )
        again = {"date": "2026-12-13", "kcal": 3, "carbs_g": [1, 3]}
        self.assertEqual(
            {
                "d1": again,
                "d3": again,
                "d2": {"date": "2026-12-14", "kcal": 5, "carbs_g": None},
            },
            mp.json.loads(kept),
        )
        # An unreadable target keeps none for the saved draft, the rest as is.
        self.assertEqual(
            {"d1": again, "d2": {"date": "2026-12-14", "kcal": 5, "carbs_g": None}},
            mp.json.loads(
                mp.snapshots_with(kept, "d3", date(2026, 12, 13), None, TODAY)
            ),
        )

    def test_fibre_reads_its_floor_and_notes_from_known_grams_only(self) -> None:
        # #4998: 30 g on a normal day; a race day or the day before has no floor
        # and a note above 15 g; a day with 90 minutes or more a note above 25 g.
        def item(fibre: float | None) -> dict[str, Any]:
            return {"kcal": 100, "fiber_g": fibre}

        normal = mp.fibre_check([item(20), item(12)], False, False)
        self.assertEqual(
            {"known_g": 32.0, "unknown_entries": 0, "floor_g": 30, "status": "reached"},
            normal,
        )
        # An unknown entry is counted, never taken as 0; the floor stays open.
        partly = mp.fibre_check([item(20), item(None)], False, False)
        self.assertEqual((1, "open"), (partly["unknown_entries"], partly["status"]))
        race = mp.fibre_check([item(10), item(None)], True, False)
        self.assertEqual((None, 15), (race.get("floor_g"), race["note_above_g"]))
        # Below the note with an unknown entry: still unknown; over it: above.
        self.assertIsNone(race.get("above"))
        self.assertTrue(mp.fibre_check([item(16)], True, False)["above"])
        self.assertFalse(mp.fibre_check([item(14)], True, False)["above"])
        long_day = mp.fibre_check([item(26)], False, True)
        self.assertEqual(
            (30, 25, True),
            (long_day["floor_g"], long_day["note_above_g"], long_day["above"]),
        )

    def test_the_fibre_check_knows_race_days_and_long_sessions(self) -> None:
        # The ride day 12-13 has a 2 h session; a race on 12-15 makes 12-14 and
        # 12-15 race days for the fibre note.
        service = mp.MealPlanService(
            _reads(race_days=lambda start, end: [date(2026, 12, 15)])
        )
        days = {d["date"]: d["fibre"] for d in service.facts()["days"]}
        self.assertEqual(25, days["2026-12-13"]["note_above_g"])
        self.assertEqual(30, days["2026-12-13"]["floor_g"])
        for day in ("2026-12-14", "2026-12-15"):
            with self.subTest(day=day):
                self.assertNotIn("floor_g", days[day])
                self.assertEqual(15, days[day]["note_above_g"])
        self.assertNotIn("note_above_g", days["2026-12-16"])
        checked = service.check(
            {
                "date": "2026-12-14",
                "items": [{"kcal": 300, "fiber_g": 18, "name": "Müsli"}],
            }
        )["fibre"]
        self.assertEqual((18.0, True), (checked["known_g"], checked["above"]))

    def test_meals_and_snacks_per_day_type_reach_the_pack_and_the_check(self) -> None:
        # #5010: the ride day is a training day; snacks around it count.
        wish = {"meals_training": "3", "snacks_training": "2", "meals_rest": "3"}
        service = mp.MealPlanService(_reads(profile=lambda: wish))
        days = service.facts()["days"]
        self.assertEqual(
            [
                ("rest", {"meals": 3, "snacks": None}),
                ("training", {"meals": 3, "snacks": 2}),
            ],
            [(d["day_type"], d["meal_count"]) for d in days[:2]],
        )
        plan: list[tuple[str | None, str]] = [
            ("breakfast", "07:00"),
            ("lunch", "12:30"),
            ("pre_session", "14:30"),
            ("during_session", "16:30"),
            ("dinner", "19:00"),
        ]

        def check(slots: list[tuple[str | None, str]]) -> dict[str, Any]:
            items = [
                {"kcal": 100, "time": clock, **({"meal_type": kind} if kind else {})}
                for kind, clock in slots
            ]
            return service.check({"date": "2026-12-13", "items": items})["meal_count"]

        found = check(plan)
        self.assertEqual(
            ({"meals": 3, "snacks": 2}, True, "training"),
            (found["found"], found["matches"], found["day_type"]),
        )
        # Two foods of one meal are one meal; a missing dinner deviates.
        self.assertTrue(check([*plan, ("breakfast", "07:00")])["matches"])
        self.assertFalse(check(plan[:-1])["matches"])
        # An item without a meal type leaves the answer open.
        open_ = check([*plan, (None, "21:00")])
        self.assertEqual((1, None), (open_["without_type"], open_["matches"]))
        # Without a wish the pack carries none and the check only counts.
        plain = mp.MealPlanService(_reads())
        self.assertNotIn("meal_count", plain.facts()["days"][1])
        counted = plain.check(
            {"date": "2026-12-13", "items": [{"kcal": 1, "meal_type": "lunch"}]}
        )
        self.assertEqual(
            (None, None),
            (counted["meal_count"]["wanted"], counted["meal_count"]["matches"]),
        )

    def test_the_evening_before_a_long_or_hard_session_is_marked(self) -> None:
        # #4999: the next day's session of 90 minutes or 85 % intensity.
        def marks(duration_s: float, intensity: float, **reads: Any) -> list[Any]:
            session = {**RIDE, "duration_s": duration_s, "intensity": intensity}
            service = mp.MealPlanService(
                _reads(
                    workouts=lambda day: [session] if str(day) == RIDE["date"] else [],
                    **reads,
                )
            )
            return [d.get("evening_before") for d in service.facts()["days"]]

        long = marks(5400, 60)
        self.assertEqual({"reason": "long", "carbs_g_min": 105}, long[0])
        # Only the day before: not the session's own day nor the days after.
        self.assertEqual([None] * 7, long[1:])
        # A hard session under 90 minutes is hard.
        self.assertEqual("hard", marks(3600, 85)[0]["reason"])
        # A long session is named before an earlier hard one (#5060).
        hard = {**RIDE, "name": "VO2", "duration_s": 3600, "intensity": 95}
        first = mp.evening_session([hard, RIDE])
        assert first is not None
        self.assertEqual(("long", "Endurance"), (first[0], first[1]["name"]))
        # A short easy session marks nothing; each limit decides.
        self.assertIsNone(marks(5399, 84.9)[0])
        self.assertIsNone(marks(3600, 70)[0])
        # Without a weight the grams are unknown, the mark stays.
        self.assertIsNone(marks(5400, 60, weight_kg=lambda: None)[0]["carbs_g_min"])
        # The calendar's + 8 marks + 7.
        late = {**RIDE, "date": "2026-12-20", "duration_s": 7200.0}
        found = mp.MealPlanService(
            _reads(workouts=lambda day: [late] if str(day) == late["date"] else [])
        ).facts()["days"]
        self.assertEqual("long", found[7]["evening_before"]["reason"])

    def test_the_evening_check_sums_the_dinner_against_one_and_a_half_g_per_kg(
        self,
    ) -> None:
        service = mp.MealPlanService(_reads())

        def check(*dinner: float | None, day: str = "2026-12-12") -> dict[str, Any]:
            items = [
                {"name": "x", "kcal": 1, "carbs_g": g, "meal_type": "dinner"}
                for g in dinner
            ]
            # Other meals, proposed and eaten (08:00 breakfast), never count.
            items.append({"kcal": 1, "carbs_g": 300, "meal_type": "lunch"})
            return service.check({"date": day, "items": items})

        found = check(50, 45)["evening_carbs"]
        self.assertEqual(95.0, found["carbs_g"])
        self.assertEqual((1.36, 1.5, True), (
            found["g_per_kg"], found["min_g_per_kg"], found["below"]
        ))  # fmt: skip
        # The boundary: 105 g at 70 kg is 1.5 g/kg, not below.
        self.assertIs(False, check(105)["evening_carbs"]["below"])
        self.assertIs(True, check(104.9)["evening_carbs"]["below"])
        self.assertEqual(0.0, check()["evening_carbs"]["carbs_g"])
        # An unknown carbohydrate or weight is never guessed.
        unknown = check(50, None)["evening_carbs"]
        self.assertEqual((None, None, None), (
            unknown["carbs_g"], unknown["g_per_kg"], unknown["below"]
        ))  # fmt: skip
        unweighed = mp.MealPlanService(_reads(weight_kg=lambda: None)).check(
            {
                "date": "2026-12-12",
                "items": [{"kcal": 1, "carbs_g": 50, "meal_type": "dinner"}],
            }
        )["evening_carbs"]
        self.assertEqual(
            (50.0, None, None),
            (unweighed["carbs_g"], unweighed["g_per_kg"], unweighed["below"]),
        )

        # One gram threshold, rounded up so it never sits below 1.5 g/kg:
        # 70.2 kg (105.3 g) and 71 kg (106.5 g) need 106 g and 107 g.
        def dinner_at(weight_kg: float, grams: float) -> bool | None:
            service = mp.MealPlanService(_reads(weight_kg=lambda: weight_kg))
            items = [{"kcal": 1, "carbs_g": grams, "meal_type": "dinner"}]
            found = service.check({"date": "2026-12-12", "items": items})
            return found["evening_carbs"]["below"]

        self.assertEqual((False, True, False, True), (
            dinner_at(70.2, 106), dinner_at(70.2, 105.9),
            dinner_at(71.0, 107), dinner_at(71.0, 106.5),
        ))  # fmt: skip
        self.assertEqual(107, mp.evening_min_g(71.0))
        # An untyped item is typed by its time, as saving it would type it.
        timed = service.check(
            {
                "date": "2026-12-12",
                "items": [{"kcal": 1, "carbs_g": 120, "time": "19:00"}],
            }
        )["evening_carbs"]
        self.assertEqual((120.0, False), (timed["carbs_g"], timed["below"]))
        # One of unknown meal and time may be the dinner: no shortfall claimed.
        loose = [
            {"kcal": 1, "carbs_g": 50, "meal_type": "dinner"},
            {"kcal": 1, "carbs_g": 80},
        ]
        found = service.check({"date": "2026-12-12", "items": loose})["evening_carbs"]
        self.assertEqual((50.0, None), (found["carbs_g"], found["below"]))
        # A day without a long or hard session next has no such check.
        self.assertNotIn("evening_carbs", check(50, day="2026-12-13"))
        # The draft day computes it as the check does (the diary shows no tile:
        # a visual change waits for its mockup); eaten dinner counts.
        dinner = _entry(
            "2026-12-12", "19:00", id="d9", meal_type="dinner", carbs_g=80.0
        )
        early = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)
        drafted = mp.MealPlanService(
            _reads(drafts=lambda start, end: [dinner], now=lambda: early)
        )
        found = drafted.draft_day(TODAY)
        assert found is not None
        # The diary's line names the minimum in g and the session (#5060).
        self.assertEqual(
            (80.0, 105, "long", "Endurance"),
            tuple(
                found["evening_carbs"][k]
                for k in ("carbs_g", "min_g", "reason", "session")
            ),
        )

    def test_check_resolves_products_and_a_pot_by_cooked_grams(self) -> None:
        result = mp.MealPlanService(_reads()).check(
            {
                "date": "2026-12-13",
                "items": [
                    {"product_id": "p1", "amount": 200, "unit": "g", "time": "07:00"},
                    {"template_id": "t1", "cooked_g": 400, "time": "19:00"},
                ],
            }
        )
        self.assertEqual(126, result["items"][0]["kcal"])
        self.assertEqual(400, result["items"][1]["kcal"])
        self.assertIsNone(result["items"][1]["fat_g"])
        self.assertEqual(526, result["total"]["kcal"])
        self.assertIsNone(result["total"]["fat_g"])
        self.assertEqual(2700, result["targets"]["kcal"])

    def test_todays_past_drafts_count_nowhere_and_are_named_missed(self) -> None:
        # #5032: at 12:00 today the 08:00 draft was not taken over (the meal was
        # logged by hand); only the 19:00 and the untimed draft still count.
        today = TODAY.isoformat()
        drafts = [
            _entry(today, "08:00", id="past", kcal=700),
            _entry(today, "19:00", id="ahead", kcal=900),
            _entry(today, "10:00", id="untimed", kcal=100, logged_time_known=False),
        ]
        service = mp.MealPlanService(
            _reads(
                drafts=lambda start, end: drafts,
                now=lambda: datetime(2026, 12, 12, 12, 0, tzinfo=UTC),
            )
        )
        found = service.draft_day(TODAY)
        assert found is not None
        self.assertEqual(1000, found["proposed"]["kcal"])
        self.assertEqual(["past"], found["missed"])
        day = service.facts()["days"][0]
        self.assertEqual(
            ["ahead", "untimed"], [d["id"] for d in day["drafts"]["entries"]]
        )
        self.assertEqual(1000, day["drafts"]["kcal"])
        self.assertEqual(["past"], [d["id"] for d in day["missed_drafts"]])
        # Before 08:00 every draft still counts, and none is missed.
        early = mp.MealPlanService(
            _reads(
                drafts=lambda start, end: drafts,
                now=lambda: datetime(2026, 12, 12, 7, 59, tzinfo=UTC),
            )
        ).draft_day(TODAY)
        assert early is not None
        self.assertEqual((1700, []), (early["proposed"]["kcal"], early["missed"]))
        self.assertTrue(
            mp.past_draft(drafts[0], datetime(2026, 12, 12, 8, 1, tzinfo=UTC))
        )
        self.assertFalse(
            mp.past_draft(drafts[2], datetime(2026, 12, 12, 23, 0, tzinfo=UTC))
        )

    def test_a_draft_day_is_checked_exactly_like_the_same_proposal(self) -> None:
        # #4978: the diary's line and check_meal_plan give one answer.
        service = mp.MealPlanService(_reads())
        asked = service.check(
            {
                "date": "2026-12-13",
                "items": [
                    {"name": "Chili", "kcal": 400, "carbs_g": 50, "protein_g": 10,
                     "fat_g": 5, "time": "19:00"},
                ],
            }
        )  # fmt: skip
        found = service.draft_day(date(2026, 12, 13))
        assert found is not None
        for key in ("proposed", "eaten", "total", "against_targets", "targets"):
            self.assertEqual(asked[key], found[key], key)
        self.assertEqual(400, found["total"]["kcal"])
        # No drafts or a day outside today to today + 7: nothing to show.
        outside = mp.MealPlanService(_reads(drafts=lambda start, end: []))
        self.assertIsNone(outside.draft_day(date(2026, 12, 13)))
        self.assertIsNone(service.draft_day(date(2026, 12, 20)))

    def test_check_refuses_a_day_outside_the_horizon_and_unknown_records(self) -> None:
        service = mp.MealPlanService(_reads())
        for arguments in (
            {"date": "2026-12-20", "items": [{"kcal": 1}]},
            {"date": "2026-12-11", "items": [{"kcal": 1}]},
            {"date": "morgen", "items": [{"kcal": 1}]},
            {
                "date": "2026-12-12",
                "items": [{"product_id": "nope", "amount": 1, "unit": "g"}],
            },
            {"date": "2026-12-12", "items": [{"template_id": "t1"}]},
            # The diary's bounds of one entry.
            {"date": "2026-12-12", "items": [{"kcal": 1e300}]},
            {"date": "2026-12-12", "items": [{"kcal": 1, "carbs_g": 1001}]},
        ):
            with self.subTest(arguments=arguments), self.assertRaises(AppError):
                service.check(arguments)

    def test_week_floors_read_reached_from_known_grams_only(self) -> None:
        def week(grams: float) -> dict[str, Any]:
            drafts = [
                _meal("2026-12-14", "12:00", _part(SPINACH, "Spinat roh", grams)),
                # Own values and no food: unknown, never counted as vegetables.
                _entry("2026-12-15", "12:00", id="d2", kcal=900),
                # Past the week (today + 7) the meal belongs to no weekly sum.
                _meal("2026-12-19", "12:00", _part(SPINACH, "Spinat roh", 9999)),
            ]
            service = mp.MealPlanService(_reads(drafts=lambda start, end: drafts))
            return service.facts()["groups"]["week"]

        found = week(3800)
        floor = found["floors"]["vegetables_fruit"]
        self.assertEqual(
            (3850, 3800.0, "open"),
            (floor["floor_g"], floor["known_g"], floor["status"]),
        )
        # The oats eaten today and the 900 kcal draft are unknown.
        self.assertEqual({"entries": 2, "kcal": 1200}, found["unknown"])
        # More known grams: the floor reads reached; the unknown meals stay unknown.
        more = week(3900)
        self.assertEqual("reached", more["floors"]["vegetables_fruit"]["status"])
        self.assertEqual(found["unknown"], more["unknown"])
        self.assertEqual("2026-12-12", more["from"])
        self.assertEqual("2026-12-18", more["to"])
        for name in ("nuts_seeds", "plant_oil", "legumes", "fish"):
            self.assertEqual("open", more["floors"][name]["status"], name)

    def test_week_carriers_read_reached_from_known_portions_only(self) -> None:
        def week(milk_ml: float) -> dict[str, Any]:
            drafts = [
                _meal(
                    "2026-12-14",
                    "12:00",
                    _part("bls:M111300", "Vollmilch", milk_ml, unit="ml"),
                    _part("bls:T410100", "Lachs roh", 120),
                    _part("bls:T121100", "Thunfisch roh", 400),
                    _part("bls:U205800", "Rind", 150),
                    _part("bls:H725100", "Linse reif", 70),
                    _part(OATS, "Hafer Flocken", 60),
                    _part(SPINACH, "Spinat roh", 80),
                ),
                # Own values and no food: unknown, never counted as dairy.
                _entry("2026-12-15", "12:00", id="d2", kcal=900),
                # Past the week (today + 7) the meal belongs to no weekly sum.
                _meal(
                    "2026-12-19",
                    "12:00",
                    _part("bls:M111300", "Milch", 9999, unit="ml"),
                ),
            ]
            service = mp.MealPlanService(_reads(drafts=lambda start, end: drafts))
            return service.facts()["groups"]["week"]

        found = week(3250)
        carriers = found["carriers"]
        # 3250 ml of milk are 13 portions of 250 g: one short of the 14.
        self.assertEqual(
            {"target_portions": 14, "known_portions": 13.0, "status": "open"},
            carriers["dairy"],
        )
        # 120 g of salmon are one portion; 400 g of tuna are none.
        self.assertEqual(
            {"target_portions": 1, "known_portions": 1.0, "status": "reached"},
            carriers["oily_fish"],
        )
        # Iron carriers are counted in grams (dry lentils as cooked), no target.
        self.assertEqual(
            {"meat": 150.0, "legumes": 126.0, "whole_grain": 60.0, "leafy": 80.0},
            carriers["iron_g"],
        )
        self.assertEqual({"entries": 2, "kcal": 1200}, found["unknown"])
        # A value change flips the status; the unknown meals stay unknown.
        more = week(3500)
        self.assertEqual("reached", more["carriers"]["dairy"]["status"])
        self.assertEqual(14.0, more["carriers"]["dairy"]["known_portions"])
        self.assertEqual(found["unknown"], more["unknown"])
        # The 9999 ml past the week count nowhere; no food: nothing reached.
        empty = mp.MealPlanService(_reads(drafts=lambda start, end: []))
        none = empty.facts()["groups"]["week"]["carriers"]
        self.assertEqual("open", none["dairy"]["status"])
        self.assertEqual(("open", {}), (none["oily_fish"]["status"], none["iron_g"]))

    def test_a_carrier_target_is_reached_by_whole_portions_not_by_rounding(
        self,
    ) -> None:
        def fish(grams: float) -> dict[str, Any]:
            drafts = [
                _meal("2026-12-14", "12:00", _part("bls:T410100", "Lachs", grams))
            ]
            service = mp.MealPlanService(_reads(drafts=lambda start, end: drafts))
            return service.facts()["groups"]["week"]["carriers"]["oily_fish"]

        # 114 g are 0.95 portions: open, and never shown as a whole one.
        self.assertEqual(
            ("open", 0.9), (fish(114)["status"], fish(114)["known_portions"])
        )
        self.assertEqual(
            ("reached", 1.0), (fish(120)["status"], fish(120)["known_portions"])
        )

    def test_the_last_seven_days_carry_their_carriers(self) -> None:
        past = [
            _meal("2026-12-06", "12:00", _part("bls:M141300", "Joghurt", 300)),
            _meal("2026-12-03", "12:00", _part("bls:M141300", "Joghurt", 9999)),
        ]
        service = mp.MealPlanService(
            _reads(entries=lambda start, end: [] if start == end else past)
        )
        last = service.facts()["groups"]["last_7_days"]["carriers"]
        self.assertEqual(2.0, last["dairy"]["known_portions"])

    def test_a_spread_never_fulfils_the_oil_floor_and_dry_pulses_count_cooked(
        self,
    ) -> None:
        def week(*parts: dict[str, Any]) -> dict[str, Any]:
            drafts = [_meal("2026-12-14", "12:00", *parts)]
            service = mp.MealPlanService(_reads(drafts=lambda start, end: drafts))
            return service.facts()["groups"]["week"]

        # 80 g margarine: a fat source, but plant oil (floor 70 g) stays open.
        margarine = week(_part("bls:Q4A4000", "Sonnenblumenmargarine", 80, fat_g=64))
        self.assertEqual(
            (0.0, "open"),
            (
                margarine["floors"]["plant_oil"]["known_g"],
                margarine["floors"]["plant_oil"]["status"],
            ),
        )
        self.assertEqual(80.0, margarine["fat_sources"]["g"])
        oil = week(_part(OIL, "Olivenöl", 70, fat_g=70))
        self.assertEqual("reached", oil["floors"]["plant_oil"]["status"])
        # 60 g dry lentils are 108 g cooked (open); 70 g are 126 g (reached).
        for grams, known, status in ((60, 108.0, "open"), (70, 126.0, "reached")):
            floor = week(_part("bls:H725100", "Linse reif", grams))["floors"]["legumes"]
            self.assertEqual((known, status), (floor["known_g"], floor["status"]))

    def test_the_last_seven_days_and_the_rest_day_whole_grain_share(self) -> None:
        oats = _part("bls:C133000", "Hafer Flocken", 60)
        rice = _part("bls:C352000", "Reis poliert, roh", 60)
        bread = _part("bls:B511000", "Weizenbrötchen", 60)
        past = [
            _meal("2026-12-05", "12:00", _part(SPINACH, "Spinat roh", 500), oats),
            _meal("2026-12-06", "12:00", _part(SPINACH, "Spinat roh", 700)),
            # 9 days before today: outside the 7.
            _meal("2026-12-03", "12:00", _part(SPINACH, "Spinat roh", 9999)),
        ]
        drafts = [
            # 12-13 has the ride (a training day); 12-14 is a rest day.
            _meal("2026-12-13", "12:00", rice),
            _meal("2026-12-14", "12:00", oats, bread),
        ]
        service = mp.MealPlanService(
            _reads(
                entries=lambda start, end: [] if start == end else past,
                drafts=lambda start, end: drafts,
            )
        )
        groups = service.facts()["groups"]
        last = groups["last_7_days"]
        self.assertEqual(("2026-12-05", "2026-12-11"), (last["from"], last["to"]))
        self.assertEqual(1200.0, last["floors"]["vegetables_fruit"]["known_g"])
        # All days: 60 g oats of 60 g grain.
        self.assertEqual(
            (60.0, 100, "all_days"),
            (
                last["information"]["grain_g"],
                last["information"]["whole_grain_share_pct"],
                last["whole_grain_basis"],
            ),
        )
        week = groups["week"]
        # The rest day 12-14 holds oats (whole grain) and a roll: half. The
        # ride day's rice counts in the week's grain, not in the share.
        self.assertEqual(
            (180.0, 50, "rest_days"),
            (
                week["information"]["grain_g"],
                week["information"]["whole_grain_share_pct"],
                week["whole_grain_basis"],
            ),
        )

    def test_each_day_keeps_its_groups_and_the_fat_sources_share(self) -> None:
        # The oil states 14 g saturated fat per 100 g (#5045); the rest does not.
        oil = {"id": OIL, "name": "Olivenöl", "per_100": {"saturated_fat_g": 14}}
        eaten = _meal(
            "2026-12-12",
            "08:00",
            _part(
                OIL,
                "Olivenöl",
                10,
                fat_g=10,
                nutrition_basis={"kind": "database", "food": oil},
            ),
            _part(SPINACH, "Spinat roh", 100, fat_g=0.5),
            _part("bls:W211200", "Wiener Würstchen", 50, fat_g=15),
        )
        service = mp.MealPlanService(
            _reads(entries=lambda s, e: [eaten] if s == e == TODAY else [])
        )
        today = service.facts()["days"][0]["groups"]
        self.assertEqual(
            {"plant_oil": 10.0, "sausage": 50.0, "vegetables": 100.0}, today["grams"]
        )
        self.assertEqual(10.0, today["fat_sources_g"])
        # 10 g of the known 25.5 g fat comes from the oil.
        self.assertEqual(39, today["fat_from_sources_pct"])
        # 1.4 g of the oil's 10 g fat is saturated (14 %); the meal holds two
        # more components that state none, so it is named, not counted as 0.
        self.assertEqual(
            {
                "g": 1.4,
                "known_fat_g": 10.0,
                "share_of_known_fat_pct": 14,
                "entries_without": 1,
            },
            today["saturated"],
        )
        # The next day holds the default draft (own values): unknown only.
        tomorrow = service.facts()["days"][1]["groups"]
        self.assertEqual(({}, 1), (tomorrow["grams"], tomorrow["unknown"]["entries"]))
        self.assertEqual(
            ({"leafy_vegetables_g": 100.0}, {}),
            (today["carriers"], tomorrow["carriers"]),
        )
        # The week adds the 5 g fat of tomorrow's draft: 10 of 30.5 g.
        week = service.facts()["groups"]["week"]
        self.assertEqual({"g": 10.0, "share_of_fat_pct": 33}, week["fat_sources"])
        # The tomorrow's draft states no saturated fat either: two entries are
        # without it, the week and the 7 days before carry the same fields.
        self.assertEqual(
            (1.4, 14, 2),
            tuple(
                week["saturated"][k]
                for k in ("g", "share_of_known_fat_pct", "entries_without")
            ),
        )
        # Nothing of the 7 days before states it: left out, not 0.
        self.assertNotIn("saturated", service.facts()["groups"]["last_7_days"])
        self.assertNotIn("saturated", tomorrow)

    def test_a_hint_gives_a_frozen_snapshot_the_products_current_group(self) -> None:
        # The snapshot of an old meal knows no category; the product does now.
        skyr = _product_entry("2026-12-10", 200)
        found = mp.MealPlanService(
            _reads(
                entries=lambda s, e: [skyr] if s != e else [],
                food_hints=lambda ids: (
                    {"p1": {"food_group": "dairy"}} if "p1" in ids else {}
                ),
            )
        ).facts()
        self.assertEqual("dairy", found["usual_foods"][0]["group"])
        self.assertEqual("p1", found["usual_foods"][0]["product_id"])

    def test_the_check_reports_each_items_group_and_the_days_groups(self) -> None:
        pot = {
            "id": "t1",
            "name": "Spinat Topf",
            "kcal": 1600,
            "cooked_weight_g": 1600.0,
            "nutrition_basis": {
                "kind": "composite",
                "components": [_part(SPINACH, "Spinat roh", 800, fat_g=4)],
            },
        }
        skyr = {
            "product": {"name": "Skyr"},
            "kcal": 126,
            "fat_g": 0.4,
            "nutrition_basis": {
                "kind": "local_product",
                "product": {"id": "p1", "name": "Skyr"},
                "amount": 200,
                "unit": "g",
            },
        }
        service = mp.MealPlanService(
            _reads(
                product=lambda product_id, amount, unit: skyr,
                template=lambda template_id: pot,
                food_hints=lambda ids: {"p1": {"food_group": "dairy"}},
            )
        )
        result = service.check(
            {
                "date": "2026-12-13",
                "items": [
                    {"product_id": "p1", "amount": 200, "unit": "g"},
                    {"template_id": "t1", "cooked_g": 400},
                    {"name": "Riegel", "kcal": 200},
                ],
            }
        )
        # A product has its group; a pot item its components' (scaled by the
        # share of the pot); own values and no food have none.
        self.assertEqual(
            ["dairy", "vegetables", None], [i["group"] for i in result["items"]]
        )
        groups = result["groups"]
        self.assertEqual({"dairy": 200.0, "vegetables": 200.0}, groups["grams"])
        self.assertEqual({"entries": 1, "kcal": 200}, groups["unknown"])
        # The day's carriers: 200 g of skyr are 1.3 portions of 150 g.
        self.assertEqual(
            {"dairy_portions": 1.3, "leafy_vegetables_g": 200.0}, groups["carriers"]
        )
        # The existing sums stay as they were.
        self.assertEqual(126 + 400 + 200, result["total"]["kcal"])

    def test_the_diary_day_read_adds_no_group_or_usage_read(self) -> None:
        # The diary's day read calls draft_day on every request (#4978); the
        # usage of foods (new_foods, #4993) is read by the pack's facts only.
        reads: list[Any] = []

        def food_hints(ids: Any) -> dict[str, Any]:
            reads.append(ids)
            return {}

        def noted(name: str, value: Any) -> Any:
            def read() -> Any:
                reads.append(name)
                return value

            return read

        service = mp.MealPlanService(
            _reads(
                food_hints=food_hints,
                used_foods=noted("used_foods", set()),
                marked=noted("marked", []),
                # The change history (#5006) is read by the pack's facts only.
                history=lambda since: noted("history", [])(),
            )
        )
        found = service.draft_day(date(2026, 12, 13))
        assert found is not None
        self.assertNotIn("groups", found)
        self.assertEqual([], reads)
        service.facts()
        self.assertEqual(1, reads.count("used_foods"))
        self.assertEqual(1, reads.count("history"))

    def test_the_lazy_group_read_gives_the_plan_week_and_one_days_new_foods(
        self,
    ) -> None:
        # Today's eaten 300 g spinach and the drafts of today to today + 6 count;
        # the draft of today + 7 is outside the week. Hand-summed from the fixtures.
        chard = "bls:G211200"
        eaten = _meal(
            "2026-12-12", "08:00", _part(SPINACH, "Spinat", 300), id="e1", kcal=60
        )
        dishes = [
            _meal(
                "2026-12-13",
                "19:00",
                _part(SPINACH, "Spinat", 200),
                _part(
                    OIL,
                    "Öl",
                    10,
                    fat_g=10.0,
                    nutrition_basis={
                        "kind": "database",
                        "food": {"id": OIL, "per_100": {"saturated_fat_g": 14}},
                    },
                ),
                id="d1",
            ),
            _meal("2026-12-13", "20:00", _part(chard, "Mangold", 100), id="d2"),
            _meal("2026-12-19", "19:00", _part(SPINACH, "Spinat", 1000), id="d3"),
        ]
        reads: list[str] = []

        def hints(ids: Any) -> dict[str, Any]:
            reads.append("hints")
            return {}

        service = mp.MealPlanService(
            _reads(
                entries=lambda start, end: [eaten] if start == TODAY else [],
                drafts=lambda start, end: dishes,
                food_hints=hints,
                used_foods=lambda: {SPINACH, OIL},
            )
        )
        found = service.draft_groups(date(2026, 12, 13))
        self.assertEqual(("2026-12-12", "2026-12-18"), (found["from"], found["to"]))
        # 300 + 200 + 100 g vegetables, 10 g oil; the 1000 g of day 7 stay out.
        vegetables = found["floors"]["vegetables_fruit"]
        self.assertEqual((3850, 600.0, "open"), tuple(vegetables.values()))
        self.assertEqual(10.0, found["floors"]["plant_oil"]["known_g"])
        self.assertEqual(0.0, found["floors"]["fish"]["known_g"])
        self.assertEqual({"g": 10.0, "share_of_fat_pct": 100}, found["fat_sources"])
        self.assertEqual({"entries": 0, "kcal": 0}, found["unknown"])
        # Only the oil states saturated fat (#5045): 1.4 g of its 10 g fat; the
        # 3 meals of the week hold a component that does not.
        self.assertEqual(
            {
                "g": 1.4,
                "known_fat_g": 10.0,
                "share_of_known_fat_pct": 14,
                "entries_without": 3,
            },
            found["saturated"],
        )
        # Only the draft with a never-eaten food is new, named by that food.
        self.assertEqual({"d2": ["Mangold"]}, found["new_foods"])
        self.assertEqual(["hints"], reads)
        # The usage is asked for the day's own foods only, never the whole diary's;
        # a day without drafts names none and asks nothing.
        asked: list[set[str]] = []

        def used_among(ids: Any) -> set[str]:
            asked.append(set(ids))
            return set()

        def whole_diary() -> set[str]:
            raise AssertionError("the lazy read scans no whole-diary usage")

        quiet = mp.MealPlanService(
            _reads(
                drafts=lambda start, end: dishes,
                used_foods=whole_diary,
                used_among=used_among,
            )
        )
        self.assertEqual({}, quiet.draft_groups(date(2026, 12, 15))["new_foods"])
        self.assertEqual([], asked)
        quiet.draft_groups(date(2026, 12, 13))
        self.assertEqual([{SPINACH, OIL, chard}], asked)

    def test_the_check_names_a_database_food_and_labels_every_value(self) -> None:
        service = mp.MealPlanService(_reads())
        result = service.check(
            {
                "date": "2026-12-13",
                "items": [
                    {"food_id": OATS, "amount": 50, "unit": "g", "time": "07:00"},
                    {"product_id": "p1", "amount": 200, "unit": "g"},
                    {"template_id": "t1", "cooked_g": 400},
                    {"name": "Brot", "kcal": 200, "carbs_g": 40, "protein_g": 6},
                ],
            }
        )
        oats, skyr, chili, bread = result["items"]
        # The database's exact values of 50 g (test_food_database).
        self.assertEqual((174, 26.6), (oats["kcal"], oats["carbs_g"]))
        self.assertEqual((OATS, "Hafer Flocken"), (oats["food_id"], oats["name"]))
        self.assertEqual(
            ["referenced"] * 3 + ["own"], [i["values"] for i in result["items"]]
        )
        self.assertNotIn("food_id", skyr | chili | bread)
        self.assertEqual(174 + 126 + 400 + 200, result["total"]["kcal"])
        for items in (
            [{"food_id": "bls:X999999", "amount": 50, "unit": "g"}],
            [{"food_id": OATS, "unit": "g"}],
            [{"food_id": OATS, "amount": 50, "unit": "ml"}],
        ):
            with self.subTest(items=items), self.assertRaises(AppError) as raised:
                service.check({"date": "2026-12-13", "items": items})
            self.assertIn(raised.exception.status, (400, 404))

    def test_favorites_and_exclusions_shape_the_pack(self) -> None:
        skyr = {
            "id": "p1",
            "origin": "own",
            "name": "Skyr",
            "basis_amount": 100,
            "basis_unit": "g",
            "kcal": 63,
            "carbs_g": 4,
            "protein_g": 11,
            "fat_g": 0.2,
            "favorite": 1,
            "food_group": "dairy",
        }
        oats = {**skyr, "id": OATS, "origin": "bls", "name": "Hafer Flocken"}
        spinach = {"id": SPINACH, "origin": "bls", "name": "Spinat", "favorite": 0}
        chili = {
            "id": "t1",
            "name": "Chili",
            "meal_type": "dinner",
            "kcal": 400,
            "carbs_g": 40.0,
            "protein_g": 30.0,
            "fat_g": 10.0,
            "favorite": True,
        }

        def facts(flagged: bool) -> dict[str, Any]:
            def entries(start: date, end: date) -> list[dict[str, Any]]:
                if start == end:
                    return []
                day = (TODAY - timedelta(days=1)).isoformat()
                return [
                    _product_entry(day, 150),
                    _entry(day, "19:00", description="Chili · 1 Portion"),
                    _meal(day, "12:00", _part(SPINACH, "Spinat", 100)),
                ]

            marks = {"not_suggest": True} if flagged else {}
            reads = _reads(
                entries=entries,
                templates=lambda: [{**chili, **marks}],
                marked=lambda: [
                    {**skyr, **marks},
                    oats,
                    {**spinach, **marks},
                ],
            )
            return mp.MealPlanService(reads).facts()

        shown = facts(False)
        # Saved meals first, then products and database foods.
        self.assertEqual(
            [("template_id", "t1"), ("product_id", "p1"), ("food_id", OATS)],
            [
                next((k, v) for k, v in f.items() if k.endswith("_id"))
                for f in shown["favorites"]
            ],
        )
        self.assertEqual(400, shown["favorites"][0]["per_portion"]["kcal"])
        self.assertEqual(
            {"kcal": 63.0, "carbs_g": 4.0, "protein_g": 11.0, "fat_g": 0.2},
            shown["favorites"][1]["per_100"],
        )
        self.assertEqual(
            ("g", "dairy"), tuple(shown["favorites"][2][k] for k in ("unit", "group"))
        )
        self.assertEqual([], shown["not_suggested"])
        referenced = {
            m.get("product_id") or m.get("template_id") for m in shown["usual_meals"]
        }
        self.assertEqual({"p1", "t1"}, referenced - {None})
        self.assertEqual(
            {"p1", SPINACH},
            {f.get("food_id") or f.get("product_id") for f in shown["usual_foods"]},
        )
        self.assertEqual(["t1"], [t["id"] for t in shown["saved_meals"]])
        hidden = facts(True)
        # The star stays, but never beside "nicht vorschlagen".
        self.assertEqual([OATS], [f["food_id"] for f in hidden["favorites"]])
        # The meal made only of the excluded spinach goes too (as a composite).
        self.assertEqual([], hidden["usual_meals"])
        self.assertEqual([], hidden["usual_foods"])
        self.assertNotIn("not_suggested_more", hidden)
        self.assertEqual([], hidden["saved_meals"])
        self.assertEqual(
            [
                {"product_id": "p1", "name": "Skyr"},
                {"food_id": SPINACH, "name": "Spinat"},
                {"template_id": "t1", "name": "Chili"},
            ],
            hidden["not_suggested"],
        )

    def test_a_meal_with_an_excluded_ingredient_stays_and_names_it(self) -> None:
        day = (TODAY - timedelta(days=1)).isoformat()
        mixed = _meal(
            day,
            "12:00",
            _part(SPINACH, "Spinat", 100),
            _part(OIL, "Öl", 10),
            description="Spinatpfanne",
        )
        entries = [mixed, _meal(day, "19:00", _part(SPINACH, "Spinat", 80))]
        spinach = {"id": SPINACH, "origin": "bls", "name": "Spinat"}

        def meals(excluded: list[dict[str, Any]]) -> list[Any]:
            service = mp.MealPlanService(
                _reads(
                    entries=lambda s, e: [] if s == e else entries,
                    marked=lambda: excluded,
                )
            )
            return service.facts()["usual_meals"]

        self.assertEqual(["Oats", "Spinatpfanne"], sorted(m["name"] for m in meals([])))
        found = meals([{**spinach, "not_suggest": True}])
        # The meal of spinach alone is gone; the pan stays, naming the part.
        self.assertEqual(["Spinatpfanne"], [m["name"] for m in found])
        self.assertEqual(["Spinat"], found[0]["not_suggested_parts"])
        # The flag cleared: back to both meals, none naming a part.
        self.assertTrue(all("not_suggested_parts" not in m for m in meals([spinach])))
        self.assertEqual(2, len(meals([spinach])))

    def test_a_draft_with_a_never_eaten_food_is_new_until_a_meal_uses_it(self) -> None:
        def dish(draft_id: str, day: str, food: str, name: str) -> dict[str, Any]:
            return _entry(
                day,
                "19:00",
                id=draft_id,
                meal_type="dinner",
                description=name,
                nutrition_basis={
                    "kind": "local_product",
                    "product": {"id": food, "name": name},
                    "amount": 200,
                    "unit": "g",
                },
            )

        week = [
            dish("d1", "2026-12-13", "p9", "Quark"),
            dish("d2", "2026-12-14", "p9", "Quark"),
            dish("d3", "2026-12-15", "p8", "Linsen"),
            dish("d4", "2026-12-16", "p1", "Skyr"),
            _entry("2026-12-17", "19:00", id="d5", description="Reis"),
        ]

        def facts(used: set[str]) -> dict[str, Any]:
            return mp.MealPlanService(
                _reads(drafts=lambda start, end: week, used_foods=lambda: used)
            ).facts()

        found = facts({"p1"})
        names = [
            [e.get("new_foods") for e in day["drafts"]["entries"]]
            for day in found["days"][1:6]
        ]
        self.assertEqual(
            [[["Quark"]], [["Quark"]], [["Linsen"]], [None], [None]], names
        )
        # One dish on two days counts once; the budget is two per plan week.
        self.assertEqual(
            (2, 2), (found["new_dishes_planned"], found["new_dishes_budget"])
        )
        # A confirmed meal that used the product ends its newness.
        eaten = facts({"p1", "p9"})
        self.assertEqual(1, eaten["new_dishes_planned"])
        self.assertNotIn("new_foods", eaten["days"][1]["drafts"]["entries"][0])

    def test_the_plan_pack_stays_within_its_budget(self) -> None:
        many = [
            _meal(
                (TODAY - timedelta(days=n % 28 + 1)).isoformat(),
                "12:00",
                _part(f"bls:G2{n:05d}", f"Food {n} " + "x" * 80, 100),
                description=f"Meal {n} " + "x" * 80,
            )
            for n in range(300)
        ]
        # #4994: a full week of drafts, six a day, beside a large catalog.
        week = [
            _entry(
                (TODAY + timedelta(days=n // 6)).isoformat(),
                f"{8 + n % 6 * 2:02d}:00",
                id=f"d{n}",
                description=f"Draft {n} " + "y" * 80,
            )
            for n in range(48)
        ]
        # #4993: more favourites and exclusions than the pack names.
        marked = [
            {
                "id": f"f{n}",
                "origin": "own",
                "name": f"Fav {n} " + "q" * 80,
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 100,
                "carbs_g": 10,
                "protein_g": 5,
                "fat_g": 2,
                "favorite": 1,
                "not_suggest": n >= 60,
            }
            for n in range(120)
        ]
        saved = [
            {
                "id": f"s{n}",
                "name": f"Saved {n} " + "r" * 80,
                "meal_type": "dinner",
                "kcal": 500,
                "carbs_g": 50.0,
                "protein_g": 30.0,
                "fat_g": 10.0,
                "favorite": True,
                "not_suggest": n >= 20,
            }
            for n in range(60)
        ]
        # #5006: more planned items than the pack names, with long names.
        history = _oldest_first(
            *(
                _draft_rows(
                    f"h{n}",
                    "2026-12-03",
                    ("eaten", "expired", "removed", None)[n % 4],
                    product=f"q{n % 40}",
                    name=f"Plan {n % 40} " + "w" * 80,
                )
                for n in range(120)
            )
        )
        service = mp.MealPlanService(
            _reads(
                entries=lambda start, end: many,
                drafts=lambda start, end: week,
                marked=lambda: marked,
                templates=lambda: saved,
                history=lambda since: history,
            )
        )
        catalog = {"products": [{"id": f"p{n}", "name": "z" * 200} for n in range(300)]}
        reads: Any = SimpleNamespace(
            context_sections=lambda sections: (
                sections,
                {k: catalog if k == "nutrition_products" else {} for k in sections},
            )
        )
        pack = McpContextPacks(lambda: reads, lambda: TODAY, plan=service.facts).build(
            {"task": "plan"}
        )
        self.assertLessEqual(coach_context_json_size(pack), PACK_CHARS)
        self.assertEqual(mp.USUAL_LIMIT, len(pack["facts"]["usual_meals"]))
        self.assertEqual(mp.USUAL_FOODS_LIMIT, len(pack["facts"]["usual_foods"]))
        self.assertEqual(
            mp.PLAN_ITEMS_LIMIT, len(pack["facts"]["plan_vs_actual"]["items"])
        )
        self.assertEqual(8, len(pack["facts"]["days"]))
        # #4998: every day carries its fibre check; draft names are cut.
        self.assertTrue(all("fibre" in day for day in pack["facts"]["days"]))
        self.assertTrue(
            all(
                len(entry["description"]) <= mp.NAME_CHARS
                for day in pack["facts"]["days"]
                for entry in day["drafts"]["entries"]
            )
        )
        self.assertEqual({"week", "last_7_days"}, set(pack["facts"]["groups"]))
        self.assertIn("variety", pack["facts"])
        self.assertEqual(mp.FAVORITES_LIMIT, len(pack["facts"]["favorites"]))
        self.assertEqual(mp.NOT_SUGGESTED_LIMIT, len(pack["facts"]["not_suggested"]))
        # 60 products and 40 saved meals are excluded: the rest is counted.
        self.assertEqual(
            100 - mp.NOT_SUGGESTED_LIMIT, pack["facts"]["not_suggested_more"]
        )
        # Nothing the plan reads is cut but the catalog beside it.
        cut = pack["projection"]["truncated_sections"]
        self.assertEqual([], [name for name in cut if name != "nutrition_products"])
        self.assertIn("check_meal_plan", pack["more"])
        last = pack["facts"]["days"][7]
        self.assertEqual(
            [f"d{n}" for n in range(42, 48)],
            [d["id"] for d in last["drafts"]["entries"]],
        )

    def test_the_plan_task_needs_its_read(self) -> None:
        reads: Any = SimpleNamespace()
        packs = McpContextPacks(lambda: reads, lambda: TODAY)
        with self.assertRaises(AppError) as raised:
            packs.build({"task": "plan"})
        self.assertEqual("unknown_pack", raised.exception.reason)


# #4997: the energy view with a fat-free mass of 60 kg, the planned units' net
# kcal and each day's deficit with its protection (``plan_days``).
EA_VIEW: dict[str, Any] = {
    "goal": {"goal": "lose", "goal_kcal": 300},
    "body": {"lean_mass_kg": 60.0},
    "plan_days": [
        {
            "date": "2026-12-12",
            "expected_total_kcal": 2600,
            "training_kcal": 0,
            "deficit_kcal": 0,
            "protected": True,
            "reason": {"kind": "competition", "in_days": 1},
        },
        {
            "date": "2026-12-13",
            "expected_total_kcal": 3100,
            "training_kcal": 900,
            "deficit_kcal": 400,
            "protected": False,
            "reason": {"kind": "none"},
        },
        {
            "date": "2026-12-14",
            "expected_total_kcal": 2900,
            "training_kcal": None,
            "deficit_kcal": 350,
            "protected": False,
            "reason": {"kind": "availability"},
        },
        {
            "date": "2026-12-15",
            "expected_total_kcal": 2800,
            "training_kcal": 0,
            "deficit_kcal": 300,
        },
        {
            "date": "2026-12-16",
            "expected_total_kcal": 2800,
            "training_kcal": 0,
            "deficit_kcal": 300,
        },
    ],
}


MEALS = ("breakfast", "lunch", "dinner")


def _meals_of(day: str, kcal: Any, kinds: tuple[str, ...] = MEALS) -> list[Any]:
    """Drafts of ``day`` with ``kcal`` in all: 500 for breakfast, 700 for lunch,
    the rest for dinner (unknown when ``kcal`` is)."""
    clocks = {"breakfast": "08:00", "lunch": "12:30", "dinner": "19:00"}
    fixed = {"breakfast": 500, "lunch": 700}
    return [
        _entry(
            day,
            clocks[kind],
            id=f"{day}-{kind}",
            meal_type=kind,
            kcal=None if kcal is None else fixed.get(kind, kcal - 1200),
        )
        for kind in kinds
    ]


class PlannedEnergyAvailabilityTests(unittest.TestCase):
    def service(self, kcal: Any = 2700, **overrides: Any) -> mp.MealPlanService:
        """The ride day (900 kcal of training) holds a breakfast, a lunch and a
        dinner of ``kcal`` in all."""
        values: dict[str, Any] = {
            "energy_view": lambda: EA_VIEW,
            "drafts": lambda start, end: _meals_of("2026-12-13", kcal),
        }
        return mp.MealPlanService(_reads(**values | overrides))

    def day(self, kcal: Any = 2700, **overrides: Any) -> dict[str, Any]:
        found = self.service(kcal, **overrides).draft_day(date(2026, 12, 13))
        assert found is not None
        return found

    def test_the_day_gives_its_availability_per_kg_fat_free_mass(self) -> None:
        # (2700 - 900) / 60 = 30 kcal/kg: the floor itself is not below it.
        self.assertEqual(
            {
                "kcal_per_kg_ffm": 30,
                "training_kcal_estimate": 900,
                "status": "below_45",
            },
            self.day()["energy_availability"],
        )

    def test_the_status_flips_with_the_intake(self) -> None:
        for kcal, value, status in (
            (2699, 29, "below_30"),
            (1300, 6, "below_30"),
            (3599, 44, "below_45"),
            (3600, 45, None),
            (4200, 55, None),
        ):
            with self.subTest(kcal=kcal):
                found = self.day(kcal)["energy_availability"]
                self.assertEqual(
                    (value, status), (found["kcal_per_kg_ffm"], found["status"])
                )

    def test_unknown_inputs_leave_it_out_and_are_never_guessed(self) -> None:
        no_body = {**EA_VIEW, "body": None}
        for name, found in (
            ("fat-free mass", self.day(energy_view=lambda: no_body)),
            ("intake", self.day(None)),
        ):
            with self.subTest(name):
                self.assertNotIn("energy_availability", found)
        # A ride day whose session cannot be priced has no availability.
        unpriced = {
            **EA_VIEW,
            "plan_days": [{**EA_VIEW["plan_days"][1], "training_kcal": None}],
        }
        self.assertNotIn("energy_availability", self.day(energy_view=lambda: unpriced))

    def test_a_day_with_a_planned_deficit_names_its_protection(self) -> None:
        # ``protected`` stands only where it holds, to keep the pack small.
        self.assertEqual({"kcal": 400}, self.day()["planned_deficit"])
        days = self.service().facts()["days"]
        # Today is protected, its reason named; a cap by the floor is a reason too.
        self.assertEqual(
            {
                "kcal": 0,
                "protected": True,
                "reason": {"kind": "competition", "in_days": 1},
            },
            days[0]["planned_deficit"],
        )
        self.assertEqual(
            {"kcal": 350, "reason": {"kind": "availability"}},
            days[2]["planned_deficit"],
        )
        # Other goals have no deficit, a day outside the view neither.
        hold = {
            **EA_VIEW,
            "plan_days": [{**d, "deficit_kcal": None} for d in EA_VIEW["plan_days"]],
        }
        self.assertNotIn("planned_deficit", self.day(energy_view=lambda: hold))
        self.assertNotIn("planned_deficit", days[7])

    def test_only_a_full_day_with_breakfast_lunch_and_dinner_has_it(self) -> None:
        # F1 (athlete, 2026-12-15): a day missing a main meal would read low.
        two = ("breakfast", "dinner")
        found = self.day(drafts=lambda start, end: _meals_of("2026-12-13", 2700, two))
        self.assertNotIn("energy_availability", found)
        # An item typed by its time as saving it would: 12:30 is a lunch.
        untyped = [{**d, "meal_type": None} for d in _meals_of("2026-12-13", 2700)]
        found = self.day(drafts=lambda start, end: untyped)
        self.assertEqual(30, found["energy_availability"]["kcal_per_kg_ffm"])
        # A snack does not stand for a main meal.
        snacks = _meals_of("2026-12-13", 2700, ("breakfast", "dinner"))
        snacks.append(_entry("2026-12-13", "12:30", meal_type="snack", kcal=700))
        found = self.day(drafts=lambda start, end: snacks)
        self.assertNotIn("energy_availability", found)
        # The pack: the full day with all three has it, a skeleton day (+4)
        # with a dinner has none, a full day missing its lunch has none.
        every = [
            *_meals_of("2026-12-13", 2700),
            *_meals_of("2026-12-14", 2700, ("breakfast", "dinner")),
            *_meals_of("2026-12-16", 2700, ("dinner",)),
        ]
        days = self.service(drafts=lambda start, end: every).facts()["days"]
        self.assertEqual(
            [False, True, False, False, False],
            ["energy_availability" in d for d in days[:5]],
        )
        # A skeleton day holding all three still has none: only today to + 3.
        every = _meals_of("2026-12-16", 2700)
        skeleton = self.service(drafts=lambda start, end: every).facts()["days"][4]
        self.assertNotIn("energy_availability", skeleton)
        self.assertIn("planned_deficit", skeleton)

    def test_the_check_reads_the_proposal_with_what_is_eaten(self) -> None:
        # Proposed plus eaten, the saved drafts do not count: breakfast, lunch
        # and dinner of 900 kcal in all against 900 kcal of training.
        items = [
            {"name": n, "meal_type": n, "kcal": k}
            for n, k in (("breakfast", 300), ("lunch", 300), ("dinner", 300))
        ]
        checked = self.service().check({"date": "2026-12-13", "items": items})
        self.assertEqual(
            {"kcal_per_kg_ffm": 0, "training_kcal_estimate": 900, "status": "below_30"},
            checked["energy_availability"],
        )
        self.assertEqual({"kcal": 400}, checked["planned_deficit"])
        # A proposal without a lunch has no availability, its deficit stays.
        partial = self.service().check({"date": "2026-12-13", "items": items[::2]})
        self.assertNotIn("energy_availability", partial)
        self.assertEqual({"kcal": 400}, partial["planned_deficit"])

    def test_today_counts_the_eaten_breakfast_with_the_drafted_lunch_and_dinner(
        self,
    ) -> None:
        # The default diary holds a breakfast of 300 kcal eaten at 08:00; the
        # lunch and the dinner are drafted, ahead of the time now (07:00 UTC).
        ahead = datetime(2026, 12, 12, 7, 0, tzinfo=UTC)
        today = _meals_of("2026-12-12", 2700, ("lunch", "dinner"))
        service = mp.MealPlanService(
            _reads(
                energy_view=lambda: EA_VIEW,
                drafts=lambda start, end: today,
                now=lambda: ahead,
            )
        )
        found = service.draft_day(TODAY)
        assert found is not None
        # 300 + 700 + 1500 = 2500 kcal, no training: 41 kcal/kg.
        self.assertEqual(
            {"kcal_per_kg_ffm": 41, "training_kcal_estimate": 0, "status": "below_45"},
            found["energy_availability"],
        )
        self.assertEqual(
            found["energy_availability"],
            service.facts()["days"][0]["energy_availability"],
        )

    def test_a_missed_draft_of_today_does_not_count(self) -> None:
        # #5032: a draft past its time counts nowhere: at 20:00 the 19:00 dinner
        # is missed, so today lacks its dinner and has no availability.
        evening = datetime(2026, 12, 12, 20, 0, tzinfo=UTC)
        today = _meals_of("2026-12-12", 2700, ("lunch", "dinner"))
        found = mp.MealPlanService(
            _reads(
                energy_view=lambda: EA_VIEW,
                drafts=lambda start, end: today,
                now=lambda: evening,
            )
        ).draft_day(TODAY)
        assert found is not None
        self.assertEqual(["2026-12-12-lunch", "2026-12-12-dinner"], found["missed"])
        self.assertNotIn("energy_availability", found)

    def test_an_unplanned_session_today_lowers_todays_availability(self) -> None:
        # F2: the view's training energy of today is the planned net kcal or the
        # sport logged so far; the meal plan takes it as it is.
        ahead = datetime(2026, 12, 12, 7, 0, tzinfo=UTC)
        today = _meals_of("2026-12-12", 2700, ("lunch", "dinner"))

        def available(training: float) -> int:
            row = {**EA_VIEW["plan_days"][0], "training_kcal": training}
            view = {**EA_VIEW, "plan_days": [row]}
            found = mp.MealPlanService(
                _reads(
                    energy_view=lambda: view,
                    drafts=lambda start, end: today,
                    now=lambda: ahead,
                )
            ).draft_day(TODAY)
            assert found is not None
            return int(found["energy_availability"]["kcal_per_kg_ffm"])

        self.assertEqual((41, 26), (available(0), available(900)))

    def test_the_energy_view_is_read_once_per_day_read(self) -> None:
        reads = Mock(return_value=EA_VIEW)
        self.service(energy_view=reads).draft_day(date(2026, 12, 13))
        self.assertEqual(1, reads.call_count)
        reads.reset_mock()
        self.service(energy_view=reads).facts()
        self.assertEqual(1, reads.call_count)


if __name__ == "__main__":
    unittest.main()
