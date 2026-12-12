"""Fuelling of long sessions and the diary's Garmin activity link (#4912)."""

from __future__ import annotations

import threading
import unittest
from datetime import UTC, date, datetime
from typing import Any
from unittest.mock import Mock

from nutrition_service_support import build_nutrition_services
from support import dispatch_route, temp_database

from backend import change_history
from backend.coach.read_tools import CoachReadToolService
from backend.db import garmin_activity_store
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.http_api.nutrition import NutritionGetRoutes, NutritionPostRoutes
from backend.http_api.route_table import Access
from backend.nutrition import session_fuelling as sf
from backend.nutrition.energy_inputs import EnergySources

_COLUMNS = (
    "started_at",
    "started_at_local",
    "local_date",
    "sport",
    "environment",
    "moving_duration_s",
    "elapsed_duration_s",
    "distance_m",
    "elevation_gain_m",
    "avg_hr",
    "avg_power",
    "avg_cadence",
    "steps",
    "step_length_m",
    "energy_kcal",
    "water_estimated_ml",
    "workout_rpe",
    "high_zone_s",
)


def session(sid: str, start: str, seconds: float, sport: str = "run", **extra: Any):
    return {
        "id": sid,
        "sport": sport,
        "started_at_local": start,
        "elapsed_duration_s": seconds,
        **extra,
    }


def entry(at: str, meal_type: str = "snack", **extra: Any) -> dict[str, Any]:
    return {
        "id": at,
        "logged_at": at,
        "meal_type": meal_type,
        "logged_time_known": True,
        "carbs_g": 0.0,
        "volume_ml": None,
        "session_id": None,
        "session_chosen": False,
        "nutrition_basis": {"kind": "manual"},
        **extra,
    }


def advised(seconds: float) -> dict[str, Any]:
    step = sf.carbohydrate_per_hour(seconds)
    if step is None:
        raise AssertionError(seconds)
    return step


GEL: dict[str, Any] = {
    "meal_date": "2026-12-06",
    "logged_at": "2026-12-06T10:00:00",
    "meal_type": "during_session",
    "description": "Gel",
    "kcal": 100,
    "carbs_g": 25,
}
READ: dict[str, Any] = {"weeks": 8, "source": sf.POSITION_STAND, "sessions": []}


def salted(salt_g: float) -> dict[str, Any]:
    product = {"basis_amount": 100, "salt_g": salt_g}
    return {"kind": "local_product", "amount": 100, "product": product}


class RuleTests(unittest.TestCase):
    RUN = session(
        "r1", "2026-12-06T09:00:00", 2 * 3600 + 30 * 60, water_estimated_ml=2000
    )

    def test_carbohydrate_steps_by_duration(self) -> None:
        self.assertEqual(advised(40 * 60)["step"], "none")
        self.assertEqual(advised(75 * 60)["step"], "mouth_rinse")
        self.assertEqual(advised(150 * 60)["high_g"], 60)
        high = advised(151 * 60)
        self.assertEqual((high["low_g"], high["high_g"]), (60, 120))
        self.assertEqual(high["established_max_g"], 90)
        self.assertIsNone(sf.carbohydrate_per_hour(None))

    def test_entries_count_by_time_around_the_session(self) -> None:
        entries = [
            entry("2026-12-06T05:00:00", carbs_g=1.0),  # exactly 4 h before
            entry("2026-12-06T04:59:00", carbs_g=2.0),  # too early
            entry("2026-12-06T08:44:00", carbs_g=1.5),  # before the tolerance
            entry("2026-12-06T08:45:00", carbs_g=2.5),  # 15 min before: during
            entry("2026-12-06T09:00:00", carbs_g=3.0),  # the start: during
            entry("2026-12-06T11:30:00", carbs_g=4.0),  # the end: during
            entry("2026-12-06T11:31:00", carbs_g=5.0),  # after: nowhere
            entry("2026-12-06T08:00:00", carbs_g=6.0, logged_time_known=False),
        ]
        found = sf.assign([self.RUN], entries)["r1"]
        self.assertEqual([e["carbs_g"] for e in found["before"]], [1.0, 1.5])
        self.assertEqual([e["carbs_g"] for e in found["during"]], [2.5, 3.0, 4.0])

    def test_an_entry_inside_another_session_belongs_to_it(self) -> None:
        ride = session("b1", "2026-12-06T06:00:00", 3600, sport="ride")
        found = sf.assign([self.RUN, ride], [entry("2026-12-06T06:30:00")])
        self.assertEqual(found["r1"], {"before": [], "during": []})
        self.assertEqual(len(found["b1"]["during"]), 1)

    def test_the_start_tolerance_yields_to_a_session_still_running(self) -> None:
        # Run 07:00-08:55, then RUN from 09:00: a gel at 08:52 is the first's only.
        first = session("a1", "2026-12-06T07:00:00", 115 * 60)
        found = sf.assign([first, self.RUN], [entry("2026-12-06T08:52:00")])
        self.assertEqual(len(found["a1"]["during"]), 1)
        self.assertEqual(found["r1"], {"before": [], "during": []})

    def test_two_start_tolerances_give_an_entry_to_the_nearer_start(self) -> None:
        # Gitar on #4936: A 08:50-08:52, RUN from 09:00, a gel at 08:47.
        short = session("a1", "2026-12-06T08:50:00", 120)
        found = sf.assign([short, self.RUN], [entry("2026-12-06T08:47:00")])
        self.assertEqual(len(found["a1"]["during"]), 1)
        self.assertEqual(found["r1"], {"before": [], "during": []})

    def test_equal_starts_give_an_entry_to_one_session(self) -> None:
        # Gitar on #4936: two sessions starting at the same time.
        twin = session("r2", "2026-12-06T09:00:00", 2 * 3600)
        found = sf.assign([self.RUN, twin], [entry("2026-12-06T08:50:00")])
        self.assertEqual(
            sorted(len(found[sid]["during"]) for sid in ("r1", "r2")), [0, 1]
        )

    def test_a_chosen_link_wins_over_the_time(self) -> None:
        other = session("r2", "2026-12-07T09:00:00", 3600)
        linked = entry(
            "2026-12-06T10:00:00",
            "during_session",
            session_id="r2",
            session_chosen=True,
        )
        cleared = entry("2026-12-06T10:05:00", "during_session", session_chosen=True)
        found = sf.assign([self.RUN, other], [linked, cleared])
        self.assertEqual(found["r1"]["during"], [])
        self.assertEqual(found["r2"]["during"], [linked])

    def test_a_link_to_an_activity_that_left_the_list_counts_by_time(self) -> None:
        linked = entry(
            "2026-12-06T10:00:00",
            "during_session",
            session_id="gone",
            session_chosen=True,
        )
        found = sf.assign([self.RUN], [linked])
        self.assertEqual(found["r1"]["during"], [linked])

    def test_one_session_values(self) -> None:
        during = [
            entry(
                "2026-12-06T09:40:00",
                carbs_g=50.0,
                volume_ml=500.0,
                nutrition_basis=salted(1.0),
            ),
            entry("2026-12-06T10:40:00", carbs_g=50.0, nutrition_basis=salted(0.27)),
        ]
        before = [
            entry("2026-12-06T06:30:00", carbs_g=105.0),
            entry("2026-12-06T08:30:00", carbs_g=35.0),
        ]
        result = sf.session_fuelling(self.RUN, before, during, 70.0)
        self.assertEqual(result["during"]["carbs_g_per_h"], 40.0)
        self.assertEqual(result["during"]["ml_per_h"], 200.0)
        self.assertEqual(result["during"]["entries_without_volume"], 1)
        self.assertEqual(result["during"]["sweat_loss_ml_per_h"], 800.0)
        # 1.3 g salt is 511 mg sodium over 2.5 h.
        self.assertEqual(result["during"]["sodium_mg_per_h"], 204.4)
        self.assertEqual(result["before"]["carbs_g_per_kg"], 2.0)
        self.assertEqual(result["before"]["minutes_before"], 150)
        # Exactly 2.5 h is still the 30-60 g/h step.
        self.assertEqual(result["advised"]["step"], "moderate")
        # The 90 g/h flag holds below 2.5 h too.
        self.assertEqual(result["advised"]["established_max_g"], 90)

    def test_unknown_values_stay_unknown(self) -> None:
        result = sf.session_fuelling(
            self.RUN,
            [entry("2026-12-06T08:00:00", carbs_g=None)],
            [entry("2026-12-06T10:00:00", carbs_g=None)],
            None,
        )
        self.assertIsNone(result["during"]["carbs_g_per_h"])
        self.assertIsNone(result["during"]["sodium_mg_per_h"])
        self.assertIsNone(result["before"]["carbs_g_per_kg"])
        empty = sf.session_fuelling(self.RUN, [], [], 70.0)
        self.assertIsNone(empty["during"]["carbs_g_per_h"])
        self.assertIsNone(empty["during"]["ml_per_h"])
        self.assertIsNone(empty["before"]["minutes_before"])

    def test_every_sport_from_90_minutes_or_linked_newest_first(self) -> None:
        sessions = [
            self.RUN,
            session("r0", "2026-12-07T09:00:00", 90 * 60 - 1),
            session("s1", "2026-12-08T09:00:00", 90 * 60, sport="swim"),
            session("b1", "2026-12-09T09:00:00", 3600, sport="ride"),
        ]
        linked = entry(
            "2026-12-09T09:30:00",
            "during_session",
            session_id="b1",
            session_chosen=True,
        )
        found = sf.long_session_fuelling(sessions, [linked], {date(2026, 12, 1): 71.0})
        self.assertEqual([s["id"] for s in found], ["b1", "s1", "r1"])

    def test_weight_is_the_last_weighin_up_to_the_day(self) -> None:
        weights = {date(2026, 12, 1): 71.0, date(2026, 12, 8): 70.0}
        self.assertEqual(sf.weight_on(weights, date(2026, 12, 6)), 71.0)
        self.assertIsNone(sf.weight_on(weights, date(2026, 11, 30)))

    def test_no_lead_time_without_a_known_time_before_the_start(self) -> None:
        anchored = entry(
            "2026-12-06T12:00:00",
            "pre_session",
            carbs_g=80.0,
            logged_time_known=False,
            session_id="r1",
            session_chosen=True,
        )
        result = sf.session_fuelling(self.RUN, [anchored], [], 70.0)
        self.assertIsNone(result["before"]["minutes_before"])
        self.assertEqual(result["before"]["carbs_g_per_kg"], 1.14)

    def test_read_covers_the_weeks_up_to_today(self) -> None:
        old = session("old", "2026-10-17T09:00:00", 7200)
        sources = EnergySources(
            diary=lambda _db, _s, _e: [],
            daily_health=lambda _db, _s, _e: {},
            weights=lambda _db, _s, _e: {},
            sessions=lambda _db, _s, _e: [old, self.RUN],
            resting=lambda _db, _day: None,
            body_fat=lambda _db, _s, _e: {},
            profile=lambda: {"weight_kg": "70"},
        )
        read = sf.read_long_session_fuelling(None, sources, date(2026, 12, 12))
        self.assertEqual(read["weeks"], 8)
        self.assertEqual([s["id"] for s in read["sessions"]], ["r1"])


def store_activity(db: Any, sid: str, start: str, seconds: float) -> None:
    row = dict.fromkeys(_COLUMNS)
    row.update(
        garmin_activity_id=sid,
        started_at=start + "+00:00",
        started_at_local=start,
        local_date=start[:10],
        sport="run",
        elapsed_duration_s=seconds,
    )
    garmin_activity_store.upsert(db, row, fetched_at="2026-12-06T12:00:00+00:00")


class DiaryLinkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, "session_link.db", schema=True)
        self.service, _ = build_nutrition_services(
            self.manager,
            lambda: "2026-12-06T12:00:00+00:00",
            lambda: datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
        )
        with self.manager.unit_of_work() as db:
            store_activity(db, "g1", "2026-12-06T09:00:00", 9000)
            store_activity(db, "g2", "2026-12-06T16:00:00", 3600)

    def test_an_unlinked_entry_stays_unlinked(self) -> None:
        created = self.service.log_meal(GEL)
        self.assertIsNone(created["session_id"])
        self.assertFalse(created["session_chosen"])

    def test_a_chosen_activity_is_stored_and_kept(self) -> None:
        created = self.service.log_meal({**GEL, "session_id": "g2"})
        self.assertEqual(
            (created["session_id"], created["session_chosen"]), ("g2", True)
        )
        corrected = self.service.correct_meal(created["id"], {"carbs_g": 30})
        self.assertEqual(
            (corrected["session_id"], corrected["session_chosen"]), ("g2", True)
        )
        cleared = self.service.correct_meal(created["id"], {"session_id": None})
        self.assertEqual(
            (cleared["session_id"], cleared["session_chosen"]), (None, True)
        )

    def test_an_unknown_activity_is_refused(self) -> None:
        with self.assertRaises(AppError) as raised:
            self.service.log_meal({**GEL, "session_id": "nope"})
        self.assertEqual(raised.exception.reason, "session_not_found")

    def test_leaving_the_session_slot_drops_the_link(self) -> None:
        created = self.service.log_meal({**GEL, "session_id": "g1"})
        moved = self.service.correct_meal(created["id"], {"meal_type": "snack"})
        self.assertEqual((moved["session_id"], moved["session_chosen"]), (None, False))

    def undo(self, write: Any) -> dict[str, Any]:
        """Undo the changes ``write`` records, as the history's undo does."""
        with change_history.collect_changes() as changes:
            result = write()
        unused: Any = None
        records = {"nutrition_entry": self.service}
        undo = HistoryUndoService(
            self.manager,
            ChangeHistoryService(self.manager, unused, record_services=records),
            unused,
            record_services=records,
            profile_mutation_coordinator=threading.RLock(),
        )
        with self.manager.unit_of_work() as db:
            undo.apply_many(db, changes)
        return result

    def link(self, entry_id: str) -> tuple[Any, Any]:
        stored = self.service.get_meal(entry_id)
        return stored["session_id"], stored["session_chosen"]

    def test_undo_restores_the_link(self) -> None:
        created = self.service.log_meal({**GEL, "session_id": "g1"})
        self.undo(
            lambda: self.service.correct_meal(created["id"], {"session_id": "g2"})
        )
        self.assertEqual(self.link(created["id"]), ("g1", True))
        # Undoing an unrelated correction keeps the link.
        self.undo(lambda: self.service.correct_meal(created["id"], {"carbs_g": 30}))
        self.assertEqual(self.link(created["id"]), ("g1", True))

    def test_undo_of_a_create_and_relink_turn(self) -> None:
        def turn() -> dict[str, Any]:
            created = self.service.log_meal({**GEL, "session_id": "g1"})
            self.service.correct_meal(created["id"], {"session_id": "g2"})
            return created

        created = self.undo(turn)
        with self.assertRaises(AppError):
            self.service.get_meal(created["id"])

    def test_null_on_create_is_a_chosen_no_session(self) -> None:
        created = self.service.log_meal({**GEL, "session_id": None})
        self.assertEqual(
            (created["session_id"], created["session_chosen"]), (None, True)
        )

    def test_the_diary_route_links_and_clears_with_csrf(self) -> None:
        entry = self.service.log_meal(GEL)
        routes = NutritionPostRoutes(lambda: self.service, Mock)
        path = "/api/nutrition/entry/session"
        route = next(r for r in routes.routes() if r.path == path)
        self.assertEqual(Access.SESSION_CSRF, route.access)
        handler = Mock()
        for choice in ("g2", None):
            handler.read_json.return_value = {"id": entry["id"], "session_id": choice}
            dispatch_route(routes, handler, path, method="POST")
            status, body = handler.send_json.call_args.args
            self.assertEqual(
                (200, choice, True),
                (status, body["entry"]["session_id"], body["entry"]["session_chosen"]),
            )
            self.assertIn("change", body)
        handler.read_json.return_value = {"id": entry["id"]}
        with self.assertRaises(AppError):
            dispatch_route(routes, handler, path, method="POST")

    def day(self) -> dict[str, Any]:
        return self.service.sync_status.get_day_summary("2026-12-06")

    def test_the_day_names_its_activities_and_each_slot_entrys_session(self) -> None:
        timed = self.service.log_meal(GEL)
        before = self.service.log_meal(
            {**GEL, "meal_type": "pre_session", "logged_at": "2026-12-06T06:00:00"}
        )
        snack = self.service.log_meal({**GEL, "meal_type": "snack"})
        day = self.day()
        self.assertEqual(
            day["sessions"],
            [
                {
                    "id": "g1",
                    "sport": "run",
                    "started_at_local": "2026-12-06T09:00:00",
                    "elapsed_duration_s": 9000,
                },
                {
                    "id": "g2",
                    "sport": "run",
                    "started_at_local": "2026-12-06T16:00:00",
                    "elapsed_duration_s": 3600,
                },
            ],
        )
        sessions = {e["id"]: e.get("session") for e in day["entries"]}
        # By time: the 10:00 gel during g1, the 06:00 meal 3 h before it.
        for found in (timed, before):
            self.assertEqual(sessions[found["id"]]["id"], "g1")
            self.assertTrue(sessions[found["id"]]["automatic"])
        self.assertEqual(sessions[timed["id"]]["elapsed_duration_s"], 9000)
        # Only a session slot carries the key.
        self.assertNotIn(
            "session", next(e for e in day["entries"] if e["id"] == snack["id"])
        )

    def test_a_chosen_link_wins_over_the_time_in_the_day(self) -> None:
        chosen = self.service.log_meal({**GEL, "session_id": "g2"})
        cleared = self.service.log_meal({**GEL, "session_id": None})
        sessions = {e["id"]: e["session"] for e in self.day()["entries"]}
        self.assertEqual(sessions[chosen["id"]]["id"], "g2")
        self.assertFalse(sessions[chosen["id"]]["automatic"])
        self.assertIsNone(sessions[cleared["id"]])

    def test_an_entry_far_from_any_session_has_none(self) -> None:
        early = self.service.log_meal({**GEL, "logged_at": "2026-12-06T02:00:00"})
        self.assertIsNone(self.day()["entries"][0]["session"])
        self.assertEqual(self.day()["entries"][0]["id"], early["id"])

    def test_a_link_mark_from_before_v36_means_nothing(self) -> None:
        created = self.service.log_meal(GEL)
        with self.manager.unit_of_work() as db:
            db.execute(
                "UPDATE nutrition_logs SET nutrition_basis = ? WHERE id = ?",
                ('{"kind": "manual", "session_chosen": true}', created["id"]),
            )
        self.assertEqual(self.link(created["id"]), (None, False))


class ReadSurfaceTests(unittest.TestCase):
    def test_route_answers_the_read(self) -> None:
        routes = NutritionGetRoutes(
            Mock(), Mock(), Mock(), session_fuelling=lambda: READ
        )
        handler = Mock()
        dispatch_route(routes, handler, "/api/nutrition/session-fuelling")
        handler.send_json.assert_called_once_with(200, {"ok": True, **READ})

    def test_mcp_read_nutrition_sessions(self) -> None:
        reads = CoachReadToolService(Mock(), Mock(), session_fuelling=lambda: READ)
        self.assertEqual(
            reads.execute("read_nutrition", {"sessions": True}),
            {"ok": True, "session_fuelling": READ},
        )


if __name__ == "__main__":
    unittest.main()
