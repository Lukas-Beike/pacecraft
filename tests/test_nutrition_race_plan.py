"""Race week, the stored race fuelling plan and its undo (#4913)."""

from __future__ import annotations

import threading
import unittest
from dataclasses import replace
from datetime import date
from typing import Any
from unittest.mock import Mock

from support import dispatch_route, temp_database

from backend import change_history
from backend.coach.athlete_record_tools import CoachAthleteRecordToolService
from backend.coach.read_tools import CoachReadToolService
from backend.db import race_plan_store
from backend.db.repositories import NutritionProductRepository
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.http_api.nutrition import NutritionGetRoutes, NutritionPostRoutes
from backend.nutrition import race_plan as rp
from backend.nutrition.energy_inputs import EnergySources

TODAY = date(2027, 4, 20)
STAMP = "2027-04-20T08:00:00+00:00"
PLAN: dict[str, Any] = {
    "race_date": "2027-04-25",
    "race_name": "Marathon",
    "start_time": "09:30",
    "duration_s": 3.5 * 3600,
    "target_carbs_g_per_h": None,
    "items": [
        {"minute": -15, "product": "Gel", "carbs_g": 25},
        {"minute": 30, "product": "Gel", "carbs_g": 40, "volume_ml": 150},
        {"minute": 90, "product": "Gel", "carbs_g": 40},
        {"minute": 150, "product": "Gel", "carbs_g": 40},
        {"minute": 180, "product": "Gel", "carbs_g": 20},
    ],
}


NO_RACE: dict[str, Any] = {"race": None}
COMPOSITE: dict[str, Any] = {
    "kind": "composite",
    "components": [
        {
            "amount": 100,
            "nutrition_basis": {
                "kind": "local_product",
                "product": {"id": "pc", "fiber_g": 4.0, "basis_amount": 100},
                "amount": 100,
            },
        }
    ],
}


def food(
    description: str,
    carbs_g: float,
    fiber_g: float | None,
    *,
    fat_g: float | None = None,
    product: str | None = None,
) -> dict[str, Any]:
    """A diary entry of one product; without ``product`` a database food (no
    product id, so it has no identity of its own)."""
    if product is None:
        basis: dict[str, Any] = {
            "kind": "database",
            "amount": 100,
            "food": {"per_100": {"fiber_g": fiber_g}},
        }
    else:
        item = {"id": product, "name": description, "basis_amount": 100}
        basis = {
            "kind": "local_product",
            "product": item | ({} if fiber_g is None else {"fiber_g": fiber_g}),
            "amount": 100,
        }
    return {
        "description": description,
        "carbs_g": carbs_g,
        "fat_g": fat_g,
        "nutrition_basis": basis,
    }


def run(
    day: str,
    g_per_h: float | None,
    sport: str = "run",
    hours: float = 2.0,
    mark: str | None = None,
):
    return {
        "sport": sport,
        "started_at_local": f"{day}T09:00:00",
        "duration_s": hours * 3600,
        "during": {"carbs_g_per_h": g_per_h},
        "tolerance": None if mark is None else {"mark": mark, "symptoms": []},
    }


def sources(diary: dict[date, list[dict[str, Any]]], weights: dict[date, float]):
    return EnergySources(
        diary=lambda _db, s, _e: diary.get(s, []),
        daily_health=lambda _db, _s, _e: {},
        weights=lambda _db, _s, _e: weights,
        sessions=lambda _db, _s, _e: [],
        resting=lambda _db, _d: None,
        body_fat=lambda _db, _s, _e: {},
    )


class RuleTests(unittest.TestCase):
    def test_a_plan_is_validated_and_sorted(self) -> None:
        plan = rp.validated_plan(PLAN, TODAY)
        self.assertEqual([i["minute"] for i in plan["items"]], [-15, 30, 90, 150, 180])
        self.assertIsNone(plan["items"][0]["volume_ml"])
        self.assertEqual(plan["start_time"], "09:30")

    def test_invalid_plans_are_refused(self) -> None:
        for change in (
            {"race_date": "2027-04-19"},
            {"race_date": "25.04.2027"},
            {"race_name": ""},
            {"start_time": "9.30"},
            {"duration_s": 0},
            {"target_carbs_g_per_h": 151},
            {"items": [{"minute": 1.5, "product": "Gel"}]},
            {"items": [{"minute": 10, "product": ""}]},
            {"items": [{"minute": 10, "product": "Gel", "carbs_g": -1}]},
            {"items": [{"minute": 10, "product": "Gel", "note": "x"}]},
            {"items": [{"minute": 1, "product": "Gel"}] * 61},
            {"unknown": 1},
        ):
            with self.subTest(change=change), self.assertRaises(AppError) as raised:
                rp.validated_plan({**PLAN, **change}, TODAY)
            self.assertEqual(raised.exception.reason, "invalid_race_plan")

    def test_plan_rate_from_its_items_or_its_target(self) -> None:
        plan = rp.validated_plan(PLAN, TODAY)
        # 140 g from the start to the end (the gel before it does not count) over 3.5 h.
        self.assertEqual(rp.plan_g_per_h(plan), 40.0)
        self.assertEqual(rp.plan_g_per_h({**plan, "target_carbs_g_per_h": 75}), 75.0)
        self.assertIsNone(rp.plan_g_per_h({**plan, "duration_s": None}))

    def test_rehearsal_needs_a_long_run_at_90_percent(self) -> None:
        sessions = [
            run("2027-04-04", 66.0, mark="good"),
            run("2027-04-11", 80.0, sport="ride", mark="good"),
            run("2027-04-12", 90.0, hours=1.4, mark="good"),
        ]
        self.assertEqual(rp.rehearsal(75.0, sessions)["status"], "not_rehearsed")
        self.assertEqual(rp.rehearsal(75.0, sessions)["best_g_per_h"], 66.0)
        found = rp.rehearsal(73.0, sessions)
        self.assertEqual(
            (found["status"], found["best_date"]), ("rehearsed", "2027-04-04")
        )
        self.assertEqual(rp.rehearsal(None, sessions)["status"], "no_target")
        self.assertIsNone(rp.rehearsal(60.0, [])["best_g_per_h"])

    def test_rehearsal_counts_only_a_run_marked_good(self) -> None:
        # #4925: 70 g/h reaches 90 % of 75 g/h (67.5), but only a "good" run counts.
        for mark, status in (
            ("good", "rehearsed"),
            ("mild", "not_rehearsed"),
            ("stopped", "not_rehearsed"),
            (None, "not_rehearsed"),
        ):
            with self.subTest(mark=mark):
                found = rp.rehearsal(75.0, [run("2027-04-04", 70.0, mark=mark)])
                self.assertEqual(
                    (found["status"], found["best_g_per_h"], found["best_tolerance"]),
                    (status, 70.0, mark),
                )
        # A lower run marked good below 90 % does not rehearse, a higher unmarked
        # one is the best run reported.
        found = rp.rehearsal(
            75.0,
            [run("2027-04-04", 60.0, mark="good"), run("2027-04-11", 72.0)],
        )
        self.assertEqual(
            (found["status"], found["best_g_per_h"], found["best_tolerance"]),
            ("not_rehearsed", 72.0, None),
        )
        # A good run at 90 % rehearses even when a higher run was not tolerated;
        # the best run is then the one that counts.
        found = rp.rehearsal(
            75.0,
            [
                run("2027-04-04", 68.0, mark="good"),
                run("2027-04-11", 80.0, mark="mild"),
            ],
        )
        self.assertEqual(
            (found["status"], found["best_g_per_h"], found["best_date"]),
            ("rehearsed", 68.0, "2027-04-04"),
        )
        self.assertEqual(found["best_tolerance"], "good")

    def test_race_week_fills_loading_and_the_pre_race_meal(self) -> None:
        manager = temp_database(self, "race_week.db", schema=True)
        with manager.unit_of_work() as db:
            race_plan_store.put(
                db, {**rp.validated_plan(PLAN, TODAY), "updated_at": STAMP}
            )
        diary: dict[date, list[dict[str, Any]]] = {
            date(2027, 4, 23): [{"carbs_g": 500.0}, {"carbs_g": None}],
            date(2027, 4, 25): [
                {"carbs_g": 150.0, "logged_at": "2027-04-25T06:30:00"},
                {"carbs_g": 30.0, "logged_at": "2027-04-25T09:00:00"},
                {
                    "carbs_g": 99.0,
                    "logged_at": "2027-04-25T05:00:00",
                    "logged_time_known": False,
                },
            ],
        }
        with manager.reader() as db:
            week = rp.read_race_week(
                db,
                sources(diary, {date(2027, 4, 18): 70.0}),
                lambda _db, _day: (date(2027, 4, 25), "Hannover Marathon"),
                lambda: {"sessions": [run("2027-04-04", 38.0, mark="good")]},
                list,
                TODAY,
            )
        self.assertEqual(week["race"]["name"], "Hannover Marathon")
        self.assertEqual(
            [
                (d["date"], d["target_g"], d["carbs_g"], d["entries_without_carbs"])
                for d in week["loading"]
            ],
            [("2027-04-23", [700, 840], 500.0, 1), ("2027-04-24", [700, 840], None, 0)],
        )
        self.assertEqual(week["pre_race_meal"]["target_g"], [70, 280])
        self.assertEqual(week["pre_race_meal"]["carbs_g"], 150.0)
        self.assertEqual(week["plan_g_per_h"], 40.0)
        self.assertEqual(week["advised"]["step"], "high")
        self.assertEqual(week["rehearsal"]["status"], "rehearsed")

    def test_caffeine_scales_a_product_by_the_steps_carbohydrates(self) -> None:
        # #4930: a gel with 30 mg caffeine and 25 g carbohydrate per basis.
        gel = {"caffeine_mg": 30.0, "carbs_g": 25.0}
        products: dict[str, dict[str, Any]] = {
            "gel": gel,
            "plain": {"caffeine_mg": None, "carbs_g": 20.0},
            "nocarbs": {"caffeine_mg": 80.0, "carbs_g": None},
            "zero": {"caffeine_mg": 0.0, "carbs_g": 10.0},
        }
        steps = [
            {"minute": -60, "product": "Gel", "product_id": "gel", "carbs_g": 50},
            {"minute": 30, "product": "Gel", "product_id": "gel", "carbs_g": 12.5},
            {"minute": 60, "product": "Gel", "product_id": "gel"},  # no amount
            {"minute": 90, "product": "Riegel", "product_id": "plain", "carbs_g": 30},
            {"minute": 120, "product": "Pille", "product_id": "nocarbs", "carbs_g": 5},
            {"minute": 150, "product": "Cola", "carbs_g": 30},  # no link
            {"minute": 160, "product": "Gel", "product_id": "gone", "carbs_g": 30},
            {"minute": 170, "product": "Iso", "product_id": "zero", "carbs_g": 40},
        ]
        plan = {**PLAN, "items": steps}
        result = rp.caffeine(plan, 60.0, products)
        assert result is not None
        # 50 g = 2 x 30 mg; 12.5 g = 0.5 x 30 mg; a 0 mg product is known.
        self.assertEqual(
            [s["mg"] for s in result["steps"]],
            [60.0, 15.0, None, None, None, None, None, 0.0],
        )
        self.assertEqual((result["total_mg"], result["unknown_steps"]), (75.0, 5))
        self.assertEqual((result["mg_per_kg"], result["above_max"]), (1.2, False))
        self.assertEqual(
            result["reference"],
            {
                "pre_mg_per_kg": 3,
                "pre_minutes_before": 60,
                "late_mg_per_kg": [1, 2],
                "max_mg_per_kg": 6,
                "efsa_single_mg": 200,
                "efsa_day_mg": 400,
            },
        )

    def test_caffeine_flags_and_the_cases_without_a_value(self) -> None:
        products = {"gel": {"caffeine_mg": 110.0, "carbs_g": 25.0}}
        step = {"product": "Gel", "product_id": "gel"}
        plan = {
            **PLAN,
            "duration_s": 5400,
            "items": [
                {**step, "minute": -60, "carbs_g": 50},
                {**step, "minute": 30, "carbs_g": 25},
            ],
        }
        # 220 + 110 mg at 55 kg: 6.0 mg/kg is no excess, 330 > 6 x 50 is.
        result = rp.caffeine(plan, 55.0, products)
        assert result is not None
        self.assertEqual(
            [s["above_efsa_single"] for s in result["steps"]], [True, False]
        )
        self.assertEqual((result["total_mg"], result["mg_per_kg"]), (330.0, 6.0))
        self.assertFalse(result["above_max"])
        self.assertIsNone(result["reference"]["late_mg_per_kg"])  # under 2 h
        heavy = rp.caffeine(plan, 50.0, products)
        assert heavy is not None
        self.assertTrue(heavy["above_max"])
        # Without a weight there is no mg/kg and no excess.
        nowhere = rp.caffeine(plan, None, products)
        assert nowhere is not None
        self.assertEqual((nowhere["mg_per_kg"], nowhere["above_max"]), (None, False))
        self.assertEqual(nowhere["total_mg"], 330.0)
        # "At once" is per intake: two steps of one minute count together (EFSA).
        pair = {"carbs_g": 25}
        together = rp.caffeine(
            {
                **plan,
                "items": [
                    {"minute": -60, "product": "A", "product_id": "a", **pair},
                    {"minute": -60, "product": "B", "product_id": "b", **pair},
                    {"minute": 30, "product": "A", "product_id": "a", **pair},
                    {
                        "minute": 30,
                        "product": "C",
                        "carbs_g": 25,
                    },  # unknown, 100 mg alone
                ],
            },
            70.0,
            {
                "a": {"caffeine_mg": 100.0, "carbs_g": 25.0},
                "b": {"caffeine_mg": 150.0, "carbs_g": 25.0},
            },
        )
        assert together is not None
        # -60: 100 + 150 = 250 mg at once, so both are flagged; 30: 100 mg, not.
        self.assertEqual(
            [(s["mg"], s["above_efsa_single"]) for s in together["steps"]],
            [(100.0, True), (150.0, True), (100.0, False), (None, False)],
        )
        # Exactly 2 h counts as long; no known step leaves the total unknown.
        two_hours = rp.caffeine({**plan, "duration_s": 7200, "items": []}, 70.0, {})
        assert two_hours is not None
        self.assertEqual(two_hours["reference"]["late_mg_per_kg"], [1, 2])
        self.assertEqual((two_hours["total_mg"], two_hours["steps"]), (None, []))
        self.assertIsNone(rp.caffeine(None, 70.0, {}))

    def test_a_step_without_a_link_takes_the_one_active_own_product_of_its_name(
        self,
    ) -> None:
        # #4930: the app's editor sets no product_id, so the name links the step.
        manager = temp_database(self, "race_caffeine_names.db", schema=True)

        def product(ident: str, name: str, status: str = "active") -> dict[str, Any]:
            return {
                "id": ident,
                "name": name,
                "brand": "",
                "source_url": "",
                "external_id": "",
                "basis_amount": 100,
                "basis_unit": "g",
                "carbs_g": 50.0,
                "caffeine_mg": 100.0,
                "source": "manual",
                "provenance": {},
                "status": status,
                "created_at": STAMP,
                "updated_at": STAMP,
            }

        names = ["Koffein-Gel", "Twin", "Twin", "Altes Gel", "Gel Orange", "Gel Orange"]
        items = [
            {"minute": n * 10, "product": f" {name.upper()} ", "carbs_g": 25}
            for n, name in enumerate(names)
        ]
        with manager.unit_of_work() as db:
            products = NutritionProductRepository()
            for ident, name, status in (
                ("gel", "Koffein-Gel", "active"),
                ("twin1", "Twin", "active"),
                ("twin2", "twin", "active"),
                ("old", "Altes Gel", "archived"),
                # An archived product does not make a second match.
                ("orange1", "Gel Orange", "active"),
                ("orange2", "Gel Orange", "archived"),
            ):
                products.save(db, product(ident, name, status))
            race_plan_store.put(
                db,
                {
                    **rp.validated_plan({**PLAN, "items": items}, TODAY),
                    "updated_at": STAMP,
                },
            )
        with manager.reader() as db:
            week = rp.read_race_week(
                db,
                sources({}, {date(2027, 4, 18): 70.0}),
                lambda _db, _day: (date(2027, 4, 25), "Marathon"),
                lambda: {"sessions": []},
                list,
                TODAY,
            )
        # Name match (case and spaces ignored); two of one name, an archived
        # product and an unknown name stay unknown; a second archived one
        # does not block the active match.
        self.assertEqual(
            [s["mg"] for s in week["caffeine"]["steps"]],
            [50.0, None, None, None, 50.0, 50.0],
        )
        # The stored plan is read unchanged: no link is written into it.
        self.assertIsNone(week["plan"]["items"][0]["product_id"])

    def test_the_race_week_reads_caffeine_from_the_linked_own_products(self) -> None:
        manager = temp_database(self, "race_caffeine.db", schema=True)
        with manager.unit_of_work() as db:
            NutritionProductRepository().save(
                db,
                {
                    "id": "gel",
                    "name": "Koffein-Gel",
                    "brand": "",
                    "source_url": "",
                    "external_id": "",
                    "basis_amount": 100,
                    "basis_unit": "g",
                    "carbs_g": 50.0,
                    "caffeine_mg": 100.0,
                    "source": "manual",
                    "provenance": {},
                    "status": "active",
                    "created_at": STAMP,
                    "updated_at": STAMP,
                },
            )
            items = [
                {"minute": -60, "product": "Gel", "product_id": "gel", "carbs_g": 25},
                {"minute": 60, "product": "Cola", "carbs_g": 30},
            ]
            race_plan_store.put(
                db,
                {
                    **rp.validated_plan({**PLAN, "items": items}, TODAY),
                    "updated_at": STAMP,
                },
            )
        with manager.reader() as db:
            week = rp.read_race_week(
                db,
                sources({}, {date(2027, 4, 18): 70.0}),
                lambda _db, _day: (date(2027, 4, 25), "Marathon"),
                lambda: {"sessions": []},
                list,
                TODAY,
            )
        caffeine = week["caffeine"]
        # 25 g of a gel with 50 g carbohydrate and 100 mg per basis: 50 mg.
        self.assertEqual([s["mg"] for s in caffeine["steps"]], [50.0, None])
        self.assertEqual(
            (caffeine["total_mg"], caffeine["unknown_steps"], caffeine["mg_per_kg"]),
            (50.0, 1, 0.7),
        )
        with manager.unit_of_work() as db:
            race_plan_store.delete(db, "2027-04-25")
        with manager.reader() as db:
            planless = rp.read_race_week(
                db,
                sources({}, {}),
                lambda _db, _day: (date(2027, 4, 25), "Marathon"),
                lambda: {"sessions": []},
                list,
                TODAY,
            )
        self.assertIsNone(planless["caffeine"])

    def test_loading_water_runs_from_the_first_loading_day_to_three_days_after(
        self,
    ) -> None:
        # Athlete F10 (#4913): race on the 25th, loading from the 23rd, water to the 28th.
        days = rp.loading_water_days(
            [date(2027, 4, 25)], date(2027, 4, 20), date(2027, 4, 27)
        )
        self.assertEqual(sorted(days), [date(2027, 4, d) for d in range(23, 28)])
        self.assertEqual(
            rp.loading_water_days(
                [date(2027, 4, 25)], date(2027, 5, 1), date(2027, 5, 9)
            ),
            set(),
        )

    def test_without_race_or_plan_there_is_no_race(self) -> None:
        manager = temp_database(self, "no_race.db", schema=True)
        with manager.reader() as db:
            week = rp.read_race_week(
                db, sources({}, {}), lambda _db, _day: None, dict, list, TODAY
            )
        self.assertEqual(week, {"race": None})

    def test_loading_days_sum_fibre_and_fat_and_keep_unknown_null(self) -> None:
        manager = temp_database(self, "loading_sums.db", schema=True)
        diary: dict[date, list[dict[str, Any]]] = {
            date(2027, 4, 23): [
                food("Reis", 90.0, 3.0, fat_g=2.0),
                food("Brot", 60.0, 5.5, fat_g=None),
                food("Saft", 30.0, None),
            ],
            date(2027, 4, 24): [food("Saft", 30.0, None, fat_g=None)],
        }
        with manager.reader() as db:
            week = rp.read_race_week(
                db,
                sources(diary, {}),
                lambda _db, _day: (date(2027, 4, 25), "Marathon"),
                dict,
                list,
                TODAY,
            )
        first, second = week["loading"]
        self.assertEqual((first["fiber_g"], first["fat_g"]), (8.5, 2.0))
        # The known sum names the entries without a value: not the day's total.
        self.assertEqual(
            (first["entries_without_fiber"], first["entries_without_fat"]), (1, 2)
        )
        self.assertEqual((second["fiber_g"], second["fat_g"]), (None, None))

    def test_loading_foods_rank_by_carbohydrate_per_fibre(self) -> None:
        templates = [{"id": "t1", "name": "Nudeln"}]
        entries = [
            food("Reis", 60.0, 1.0, product="p1"),
            food("Reis", 80.0, 1.0, product="p1"),
            food("Haferflocken", 60.0, 6.0, product="p2"),
            food("Zuckerwasser", 40.0, 0.0, product="p3"),
            food("Weißbrot", 45.0, 0.0, product="p4"),
            # Below 20 g, unknown fibre and unknown carbohydrate never rank.
            food("Apfel", 15.0, 3.0, product="p5"),
            food("Müsli", 50.0, None, product="p6"),
            {**food("Brei", 0.0, 1.0, product="p7"), "carbs_g": None},
            # A saved meal by its name, a free text entry never.
            {**food("Nudeln · 1 Portion", 90.0, 4.0), "nutrition_basis": COMPOSITE},
            food("Irgendwas", 70.0, 1.0),
        ]
        found = rp.loading_foods(entries, templates)
        self.assertEqual(
            [
                (f["name"], f["carbs_g"], f["fiber_g"], f["carbs_per_fiber_g"])
                for f in found
            ],
            [
                ("Weißbrot", 45.0, 0.0, None),
                ("Zuckerwasser", 40.0, 0.0, None),
                ("Reis", 70.0, 1.0, 70.0),
                ("Nudeln", 90.0, 4.0, 22.5),
                ("Haferflocken", 60.0, 6.0, 10.0),
            ],
        )

    def test_loading_foods_keep_the_best_ten_of_twelve_weeks(self) -> None:
        entries = [food(f"Food {n}", 30.0 + n, 1.0, product=f"p{n}") for n in range(12)]
        self.assertEqual(
            [f["name"] for f in rp.loading_foods(entries, [])],
            [f"Food {n}" for n in range(11, 1, -1)],
        )
        manager = temp_database(self, "loading_foods.db", schema=True)
        asked: list[tuple[date, date]] = []

        def diary(_db: Any, start: date, end: date) -> list[dict[str, Any]]:
            asked.append((start, end))
            return entries

        source = replace(sources({}, {}), diary=diary)
        with manager.reader() as db:
            week = rp.read_race_week(
                db,
                source,
                lambda _db, _day: (date(2027, 4, 25), "Marathon"),
                dict,
                list,
                TODAY,
            )
        self.assertEqual(len(week["loading_foods"]), 10)
        self.assertIn((date(2027, 1, 26), TODAY), asked)


class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, "race_plan.db", schema=True)
        self.service = rp.RaceFuellingPlanService(
            self.manager, lambda: STAMP, lambda: TODAY
        )

    def undo(self, write: Any) -> None:
        with change_history.collect_changes() as changes:
            write()
        self.undo_changes(changes)

    def undo_changes(self, changes: list[dict[str, Any]]) -> None:
        unused: Any = None
        records = {rp.ENTITY_TYPE: self.service}
        undo = HistoryUndoService(
            self.manager,
            ChangeHistoryService(self.manager, unused, record_services=records),
            unused,
            record_services=records,
            profile_mutation_coordinator=threading.RLock(),
        )
        with self.manager.unit_of_work() as db:
            undo.apply_many(db, changes)

    def stored(self) -> dict[str, Any] | None:
        with self.manager.reader() as db:
            return race_plan_store.get(db, PLAN["race_date"])

    def test_save_replaces_and_undo_restores(self) -> None:
        self.service.save(PLAN)
        self.undo(lambda: self.service.save({**PLAN, "target_carbs_g_per_h": 80}))
        stored = self.stored()
        assert stored is not None
        self.assertIsNone(stored["target_carbs_g_per_h"])
        self.assertEqual(len(stored["items"]), 5)

    def test_a_long_plan_replaced_and_trimmed_is_undone_with_every_step(self) -> None:
        # Fable review: a 60-step plan exceeds the default audit field limit.
        step = {"minute": 1, "product": "Gel " + "x" * 190, "product_id": "p" * 150}
        long = {**PLAN, "items": [{**step, "minute": n} for n in range(60)]}
        self.service.save(long)
        self.undo(lambda: self.service.save({**long, "items": long["items"][:3]}))
        stored = self.stored()
        assert stored is not None
        self.assertEqual(len(stored["items"]), 60)

    def test_an_identical_save_changes_nothing(self) -> None:
        self.assertTrue(self.service.save(PLAN)["changed"])
        self.assertFalse(self.service.save(PLAN)["changed"])

    def test_control_characters_and_huge_numbers_are_refused(self) -> None:
        for change in ({"race_name": "Mara\x00thon"}, {"duration_s": 10**400}):
            with self.subTest(change=change), self.assertRaises(AppError):
                rp.validated_plan({**PLAN, **change}, TODAY)

    def test_undo_of_a_new_plan_removes_it(self) -> None:
        self.undo(lambda: self.service.save(PLAN))
        self.assertIsNone(self.stored())

    def test_route_saves_undoes_and_refuses_an_invalid_plan(self) -> None:
        routes = NutritionPostRoutes(Mock(), Mock(), race_plan=lambda: self.service)
        path = "/api/nutrition/race-plan"

        def post(payload: Any) -> Mock:
            handler = Mock()
            handler.read_json.return_value = payload
            dispatch_route(routes, handler, path, method="POST")
            return handler

        first = post(PLAN).send_json.call_args.args
        self.assertEqual(first[0], 200)
        self.assertEqual(first[1]["plan"]["race_name"], "Marathon")
        self.assertEqual(first[1]["change"]["entity_type"], rp.ENTITY_TYPE)
        # The same plan again writes nothing: no change to undo.
        self.assertIsNone(post(PLAN).send_json.call_args.args[1]["change"])
        self.undo_changes([first[1]["change"]])
        self.assertIsNone(self.stored())
        refused: list[Any] = [
            {**PLAN, "race_date": "2027-04-01"},
            {**PLAN, "extra": 1},
            [],
        ]
        for bad in refused:
            with self.subTest(bad=bad), self.assertRaises(AppError) as raised:
                post(bad)
            self.assertEqual(raised.exception.status, 400)
        self.assertIsNone(self.stored())

    def test_the_app_deletes_a_plan_and_undo_puts_it_back(self) -> None:
        # Athlete (#4913): in the app only, with a receipt and undo; no MCP tool.
        self.service.save(PLAN)
        routes = NutritionPostRoutes(Mock(), Mock(), race_plan=lambda: self.service)

        def delete(payload: Any) -> Mock:
            handler = Mock()
            handler.read_json.return_value = payload
            dispatch_route(
                routes, handler, "/api/nutrition/race-plan/delete", method="POST"
            )
            return handler

        answer = delete({"race_date": PLAN["race_date"]}).send_json.call_args.args[1]
        self.assertEqual(answer["deleted"]["race_name"], "Marathon")
        self.assertIsNone(self.stored())
        self.undo_changes([answer["change"]])
        stored = self.stored()
        assert stored is not None
        self.assertEqual(len(stored["items"]), 5)
        for bad, status in (
            ({"race_date": "2027-05-01"}, 404),
            ({"race_date": "x"}, 400),
        ):
            with self.subTest(bad=bad), self.assertRaises(AppError) as raised:
                delete(bad)
            self.assertEqual(raised.exception.status, status)

    def test_mcp_tool_needs_the_race_plan_scope(self) -> None:
        tools = CoachAthleteRecordToolService(
            nutrition_services=Mock(race_plan=lambda: self.service)
        )
        allowed = {
            "operation": "save_race_fuelling_plan",
            "authorization_scope": ["local_race_plan"],
        }
        for intent in (
            {
                "operation": "save_race_fuelling_plan",
                "authorization_scope": ["local_nutrition"],
            },
            {
                "operation": "save_nutrition_entry",
                "authorization_scope": ["local_race_plan"],
            },
        ):
            with self.subTest(intent=intent), self.assertRaises(AppError):
                tools.execute("save_race_fuelling_plan", dict(PLAN), intent)
        self.assertIsNone(self.stored())
        result = tools.execute(
            "save_race_fuelling_plan", {**PLAN, "_request": {}}, allowed
        )
        assert result is not None
        self.assertEqual(result["plan"]["race_name"], "Marathon")


class ReadSurfaceTests(unittest.TestCase):
    def test_route_and_mcp_read(self) -> None:
        routes = NutritionGetRoutes(Mock(), Mock(), Mock(), race_week=lambda: NO_RACE)
        handler = Mock()
        dispatch_route(routes, handler, "/api/nutrition/race-week")
        handler.send_json.assert_called_once_with(200, {"ok": True, "race": None})
        reads = CoachReadToolService(Mock(), Mock(), race_week=lambda: NO_RACE)
        self.assertEqual(
            reads.execute("read_nutrition", {"race": True}),
            {"ok": True, "race_week": NO_RACE},
        )


if __name__ == "__main__":
    unittest.main()
