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
from backend.db import garmin_activity_store, session_tolerance_store
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.http_api.nutrition import NutritionGetRoutes, NutritionPostRoutes
from backend.http_api.route_table import Access
from backend.nutrition import session_fuelling as sf
from backend.nutrition import session_tolerance as st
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


def undo_changes(manager: Any, records: dict[str, Any], write: Any) -> Any:
    """Undo the changes ``write`` records, as the history's undo does."""
    with change_history.collect_changes() as changes:
        result = write()
    unused: Any = None
    undo = HistoryUndoService(
        manager,
        ChangeHistoryService(manager, unused, record_services=records),
        unused,
        record_services=records,
        profile_mutation_coordinator=threading.RLock(),
    )
    with manager.unit_of_work() as db:
        undo.apply_many(db, changes)
    return result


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
        return undo_changes(self.manager, {"nutrition_entry": self.service}, write)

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


class SessionToleranceTests(unittest.TestCase):
    """The gut tolerance of a fuelled session and the per-product table (#4925)."""

    def setUp(self) -> None:
        self.manager = temp_database(self, "session_tolerance.db", schema=True)
        self.stamps = iter(f"2026-12-06T12:00:0{n}+00:00" for n in range(10))
        self.service = st.SessionToleranceService(
            self.manager, lambda: next(self.stamps)
        )
        with self.manager.unit_of_work() as db:
            store_activity(db, "g1", "2026-12-06T09:00:00", 9000)
            store_activity(db, "g2", "2026-12-01T09:00:00", 7200)

    def stored(self, activity_id: str = "g1") -> Any:
        with self.manager.reader() as db:
            return session_tolerance_store.get(db, activity_id)

    def undo(self, write: Any) -> Any:
        return undo_changes(self.manager, {"session_tolerance": self.service}, write)

    def test_a_mark_is_created_changed_and_kept_when_identical(self) -> None:
        # The symptoms are stored in their fixed order, once each.
        created = self.service.save(
            {
                "garmin_activity_id": "g1",
                "mark": "mild",
                "symptoms": ["stitch", "nausea", "stitch"],
            }
        )
        self.assertEqual(
            (created["changed"], created["tolerance"]["symptoms"]),
            (True, ["nausea", "stitch"]),
        )
        same = self.service.save(
            {
                "garmin_activity_id": "g1",
                "mark": "mild",
                "symptoms": ["nausea", "stitch"],
            }
        )
        self.assertEqual(
            (same["changed"], same["tolerance"]["updated_at"]),
            (False, created["tolerance"]["updated_at"]),
        )
        changed = self.service.save({"garmin_activity_id": "g1", "mark": "good"})
        self.assertEqual(
            (changed["changed"], self.stored()["mark"], self.stored()["symptoms"]),
            (True, "good", []),
        )

    def test_invalid_marks_symptoms_and_activities_are_refused(self) -> None:
        good = {"garmin_activity_id": "g1", "mark": "good", "symptoms": []}
        for change in (
            {"mark": "great"},
            {"mark": None},
            {"symptoms": "nausea"},
            {"symptoms": ["cramp"]},
            {"symptoms": [["nausea"]]},
            {"garmin_activity_id": ""},
            {"garmin_activity_id": 7},
            {"garmin_activity_id": "x" * 65},
            {"note": "free text"},
        ):
            with self.subTest(change=change), self.assertRaises(AppError) as raised:
                self.service.save({**good, **change})
            self.assertEqual(raised.exception.reason, "invalid_tolerance")
        with self.assertRaises(AppError) as raised:
            self.service.save({**good, "garmin_activity_id": "nope"})
        self.assertEqual(raised.exception.reason, "session_not_found")
        self.assertIsNone(self.stored("nope"))

    def test_undo_of_a_creation_removes_the_mark_and_of_a_change_restores_it(
        self,
    ) -> None:
        first = {"garmin_activity_id": "g1", "mark": "mild", "symptoms": ["reflux"]}
        # The change names its session's day, so the history line says which.
        with self.manager.reader() as db:
            self.assertIsNone(self.service.current(db, "g1")[0])
        self.assertEqual(self.service.save(first)["tolerance"]["date"], "2026-12-06")
        self.undo(lambda: self.service.save({**first, "mark": "good"}))
        self.undo(lambda: self.service.save({**first, "symptoms": []}))
        with self.manager.unit_of_work() as db:
            self.service.restore_in_transaction(db, "g1", None, None)
        self.undo(lambda: self.service.save(first))
        self.assertIsNone(self.stored())
        self.service.save(first)
        self.undo(
            lambda: self.service.save({"garmin_activity_id": "g1", "mark": "stopped"})
        )
        restored = self.stored()
        self.assertEqual((restored["mark"], restored["symptoms"]), ("mild", ["reflux"]))

    def test_the_route_saves_with_csrf_and_names_the_change(self) -> None:
        routes = NutritionPostRoutes(
            Mock(), Mock(), session_tolerance=lambda: self.service
        )
        path = "/api/nutrition/session-tolerance"
        route = next(r for r in routes.routes() if r.path == path)
        self.assertEqual(Access.SESSION_CSRF, route.access)
        handler = Mock()
        handler.read_json.return_value = {"garmin_activity_id": "g2", "mark": "good"}
        dispatch_route(routes, handler, path, method="POST")
        status, body = handler.send_json.call_args.args
        self.assertEqual(
            (status, body["ok"], body["tolerance"]["mark"]), (200, True, "good")
        )
        self.assertEqual(body["change"]["entity_type"], "session_tolerance")
        handler.read_json.return_value = {"garmin_activity_id": "g2", "mark": "bad"}
        with self.assertRaises(AppError):
            dispatch_route(routes, handler, path, method="POST")

    def test_the_read_carries_each_sessions_mark_and_a_table_per_product(self) -> None:
        def eaten(at: str, name: str, carbs: float, **extra: Any) -> dict[str, Any]:
            return entry(at, "during_session", description=name, carbs_g=carbs, **extra)

        gel = {"kind": "local_product", "product": {"id": "p-gel", "name": "Gel"}}
        diary = [
            eaten("2026-12-06T09:30:00", "Gel 1", 50.0, nutrition_basis=gel),
            eaten("2026-12-06T10:30:00", "Gel 2", 25.0, nutrition_basis=gel),
            eaten("2026-12-06T11:00:00", "Riegel · 1 Stück", 30.0),
            # A gel logged together with a drink counts for both (Fable on #4925).
            eaten(
                "2026-12-01T09:30:00",
                "Gel 3 + Iso",
                40.0,
                nutrition_basis={
                    "kind": "composite",
                    "components": [
                        {"name": "Gel", "amount": 1, "nutrition_basis": gel},
                        {
                            "name": "Iso",
                            "amount": 1,
                            "nutrition_basis": {
                                "kind": "database",
                                "food": {"id": "off:iso", "name": "Iso"},
                            },
                        },
                    ],
                },
            ),
            eaten("2026-12-01T10:00:00", "Banane", 20.0),
            # Before the start: not a product of the session.
            entry("2026-12-06T07:00:00", "pre_session", description="Toast"),
        ]
        sources = EnergySources(
            diary=lambda _db, _s, _e: diary,
            daily_health=lambda _db, _s, _e: {},
            weights=lambda _db, _s, _e: {},
            sessions=lambda _db, _s, _e: [
                session("g1", "2026-12-06T09:00:00", 9000),
                session("g2", "2026-12-01T09:00:00", 7200),
            ],
            resting=lambda _db, _day: None,
            body_fat=lambda _db, _s, _e: {},
        )
        with self.manager.unit_of_work() as db:
            for sid, mark in (("g1", "good"), ("g2", "mild")):
                session_tolerance_store.put(
                    db,
                    {
                        "garmin_activity_id": sid,
                        "mark": mark,
                        "symptoms": ["bloating"] if mark == "mild" else [],
                        "updated_at": "2026-12-07T00:00:00+00:00",
                    },
                )
        with self.manager.reader() as db:
            read = st.read_session_fuelling(
                db, sources, date(2026, 12, 12), [{"id": "t-bar", "name": "Riegel"}]
            )
        self.assertEqual(
            {s["id"]: s["tolerance"] for s in read["sessions"]},
            {
                "g1": {"mark": "good", "symptoms": []},
                "g2": {"mark": "mild", "symptoms": ["bloating"]},
            },
        )
        # 105 g in 2.5 h and 60 g in 2 h are 42 and 30 g/h.
        self.assertEqual(
            [
                (p["name"], p["sessions"], p["max_g_per_h"], p["good"])
                for p in read["products"]
            ],
            [
                ("Gel", 2, 42.0, 1),
                ("Banane", 1, 30.0, 0),
                ("Iso", 1, 30.0, 0),
                ("Riegel", 1, 42.0, 1),
            ],
        )

    def test_an_unmarked_session_with_an_unknown_rate_keeps_both_unknown(self) -> None:
        sessions = [
            {
                "id": "a",
                "during": {"carbs_g_per_h": None},
                "entries": [
                    {
                        "side": "during",
                        "products": [{"key": "text:gel", "name": "Gel"}],
                    }
                ],
            }
        ]
        self.assertEqual(
            st.product_rows(sessions),
            [{"name": "Gel", "sessions": 1, "max_g_per_h": None, "good": 0}],
        )


def meal(day: str, clock: str, meal_type: str, name: str, **extra: Any):
    return entry(
        f"{day}T{clock}:00", meal_type, meal_date=day, description=name, **extra
    )


OATS = {"kind": "local_product", "product": {"id": "p-oats", "name": "Haferflocken"}}


class ProvenMealTests(unittest.TestCase):
    """The dinners and breakfasts before long sessions marked good (#5001)."""

    def setUp(self) -> None:
        self.manager = temp_database(self, "proven_meals.db", schema=True)
        self.sessions = [
            session("a", "2026-12-06T09:00:00", 9000),
            session("b", "2026-11-29T09:00:00", 7200),
            session("c", "2026-11-22T09:00:00", 7200),
            session("d", "2026-11-15T09:00:00", 7200),
            # Shorter than 90 minutes: never counted, even when marked.
            session("short", "2026-12-10T09:00:00", 3600),
            # The day before the 16 weeks up to 2026-12-12 (from 2026-08-23).
            session("old", "2026-08-22T09:00:00", 9000),
        ]
        self.diary = []
        for day, eve in (
            ("2026-12-06", "2026-12-05"),
            ("2026-11-29", "2026-11-28"),
            ("2026-11-22", "2026-11-21"),
            ("2026-11-15", "2026-11-14"),
            ("2026-12-10", "2026-12-09"),
            ("2026-08-22", "2026-08-21"),
        ):
            self.diary += [
                meal(eve, "19:00", "dinner", "Pasta · 1 Portion"),
                meal(day, "07:00", "breakfast", "Hafer", nutrition_basis=OATS),
            ]
        # Logged twice the same evening: one session still counts once.
        self.diary.append(meal("2026-12-05", "20:00", "dinner", "Pasta · 1 Portion"))
        # A breakfast after the start is not before it; one without a time is.
        self.diary += [
            meal("2026-12-06", "12:00", "breakfast", "Rührei"),
            meal("2026-11-29", "12:00", "breakfast", "Rührei"),
            meal("2026-12-06", "12:00", "breakfast", "Toast", logged_time_known=False),
            meal("2026-11-29", "12:00", "breakfast", "Toast", logged_time_known=False),
            # Not a dinner and not the evening before.
            meal("2026-12-05", "12:00", "lunch", "Reis"),
            meal("2026-12-04", "19:00", "dinner", "Curry"),
            meal("2026-11-28", "19:00", "dinner", "Curry"),
        ]
        self.marks(a="good", b="good", c="mild", d="stopped", short="good", old="good")

    def marks(self, **marks: str) -> None:
        with self.manager.unit_of_work() as db:
            for sid, mark in marks.items():
                session_tolerance_store.put(
                    db,
                    {
                        "garmin_activity_id": sid,
                        "mark": mark,
                        "symptoms": [],
                        "updated_at": "2026-12-12T00:00:00+00:00",
                    },
                )

    def read(self) -> dict[str, Any]:
        def sessions(_db: Any, start: date, end: date) -> list[dict[str, Any]]:
            return [
                s
                for s in self.sessions
                if start.isoformat() <= s["started_at_local"][:10] <= end.isoformat()
            ]

        def diary(_db: Any, start: date, end: date) -> list[dict[str, Any]]:
            return [
                e
                for e in self.diary
                if start.isoformat() <= e["meal_date"] <= end.isoformat()
            ]

        sources = EnergySources(
            diary=diary,
            daily_health=lambda _db, _s, _e: {},
            weights=lambda _db, _s, _e: {},
            sessions=sessions,
            resting=lambda _db, _day: None,
            body_fat=lambda _db, _s, _e: {},
        )
        with self.manager.reader() as db:
            return st.read_proven_meals(
                db, sources, date(2026, 12, 12), [{"id": "t-pasta", "name": "Pasta"}]
            )

    def test_meals_before_two_good_sessions_carry_every_marks_count(self) -> None:
        read = self.read()
        self.assertEqual(
            (read["weeks"], read["min_good"], read["marked_sessions"]), (16, 2, 4)
        )
        self.assertEqual(
            read["dinner_before"],
            [
                {
                    "template_id": "t-pasta",
                    "name": "Pasta",
                    "good": 2,
                    "mild": 1,
                    "stopped": 1,
                    # The dinner's own day, the evening before.
                    "last_date": "2026-12-05",
                }
            ],
        )
        self.assertEqual(
            [
                (m["name"], m["good"], m["mild"], m["stopped"])
                for m in read["breakfast"]
            ],
            # Fewer mild and stopped sessions first.
            [("Toast", 2, 0, 0), ("Haferflocken", 2, 1, 1)],
        )
        self.assertEqual(read["breakfast"][1]["product_id"], "p-oats")

    def test_a_changed_mark_drops_the_meal(self) -> None:
        self.marks(b="mild")
        read = self.read()
        self.assertEqual((read["dinner_before"], read["breakfast"]), ([], []))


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
