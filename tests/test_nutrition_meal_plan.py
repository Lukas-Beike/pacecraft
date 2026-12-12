"""Meal plan facts for today to today + 3 (#4932)."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

from backend.coach.context import coach_context_json_size
from backend.coach.mcp_packs import PACK_CHARS, McpContextPacks
from backend.errors import AppError
from backend.nutrition import meal_plan as mp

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

    values: dict[str, Any] = {
        "today": lambda: TODAY,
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
        "templates": lambda: [template],
    }
    return mp.PlanReads(**(values | overrides))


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

    def test_targets_follow_the_long_sessions_and_a_known_duration(self) -> None:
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


class MealPlanServiceTests(unittest.TestCase):
    def test_facts_cover_today_to_plus_three(self) -> None:
        facts = mp.MealPlanService(_reads()).facts()
        self.assertEqual(
            ["2026-12-12", "2026-12-13", "2026-12-14", "2026-12-15"],
            [d["date"] for d in facts["days"]],
        )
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

    def test_the_plan_pack_stays_within_its_budget(self) -> None:
        many = [
            _entry(
                (TODAY - timedelta(days=n % 28 + 1)).isoformat(),
                "12:00",
                description=f"Meal {n} " + "x" * 80,
            )
            for n in range(300)
        ]
        service = mp.MealPlanService(_reads(entries=lambda start, end: many))
        reads: Any = SimpleNamespace(
            context_sections=lambda sections: (sections, {k: {} for k in sections})
        )
        pack = McpContextPacks(lambda: reads, lambda: TODAY, plan=service.facts).build(
            {"task": "plan"}
        )
        self.assertLessEqual(coach_context_json_size(pack), PACK_CHARS)
        self.assertEqual(mp.USUAL_LIMIT, len(pack["facts"]["usual_meals"]))
        self.assertEqual(4, len(pack["facts"]["days"]))
        self.assertIn("calculate_food_nutrition", pack["more"])

    def test_the_plan_task_needs_its_read(self) -> None:
        reads: Any = SimpleNamespace()
        packs = McpContextPacks(lambda: reads, lambda: TODAY)
        with self.assertRaises(AppError) as raised:
            packs.build({"task": "plan"})
        self.assertEqual("unknown_pack", raised.exception.reason)


if __name__ == "__main__":
    unittest.main()
