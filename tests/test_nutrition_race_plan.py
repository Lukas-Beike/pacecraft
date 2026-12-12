"""Race week, the stored race fuelling plan and its undo (#4913)."""

from __future__ import annotations

import threading
import unittest
from datetime import date
from typing import Any
from unittest.mock import Mock

from support import dispatch_route, temp_database

from backend import change_history
from backend.coach.athlete_record_tools import CoachAthleteRecordToolService
from backend.coach.read_tools import CoachReadToolService
from backend.db import race_plan_store
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.http_api.nutrition import NutritionGetRoutes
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


def run(day: str, g_per_h: float | None, sport: str = "run", hours: float = 2.0):
    return {
        "sport": sport,
        "started_at_local": f"{day}T09:00:00",
        "duration_s": hours * 3600,
        "during": {"carbs_g_per_h": g_per_h},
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
            run("2027-04-04", 66.0),
            run("2027-04-11", 80.0, sport="ride"),
            run("2027-04-12", 90.0, hours=1.4),
        ]
        self.assertEqual(rp.rehearsal(75.0, sessions)["status"], "not_rehearsed")
        self.assertEqual(rp.rehearsal(75.0, sessions)["best_g_per_h"], 66.0)
        found = rp.rehearsal(73.0, sessions)
        self.assertEqual(
            (found["status"], found["best_date"]), ("rehearsed", "2027-04-04")
        )
        self.assertEqual(rp.rehearsal(None, sessions)["status"], "no_target")
        self.assertIsNone(rp.rehearsal(60.0, [])["best_g_per_h"])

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
                lambda: {"sessions": [run("2027-04-04", 38.0)]},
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

    def test_without_race_or_plan_there_is_no_race(self) -> None:
        manager = temp_database(self, "no_race.db", schema=True)
        with manager.reader() as db:
            week = rp.read_race_week(
                db, sources({}, {}), lambda _db, _day: None, dict, TODAY
            )
        self.assertEqual(week, {"race": None})


class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, "race_plan.db", schema=True)
        self.service = rp.RaceFuellingPlanService(
            self.manager, lambda: STAMP, lambda: TODAY
        )

    def undo(self, write: Any) -> None:
        with change_history.collect_changes() as changes:
            write()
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
