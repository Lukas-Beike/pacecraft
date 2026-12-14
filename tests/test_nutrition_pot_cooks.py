"""The cook of a saved pot and its remainder (#5000)."""

from __future__ import annotations

import threading
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock

from nutrition_service_support import build_nutrition_services
from support import dispatch_route, temp_database

from backend import change_history
from backend.db import pot_cook_store
from backend.db.repositories import NutritionRepository
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.http_api.nutrition import NutritionGetRoutes, NutritionPostRoutes
from backend.http_api.route_table import Access
from backend.nutrition.frequent_meals import FrequentMealsService
from backend.nutrition.pot_cooks import NOTE, PotCookService, read_pot_remainders

COOK_DAY = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
POT = {
    "name": "Chili sin Carne",
    "description": "Bohnen, Mais, Reis",
    "kcal": 2880,
    "carbs_g": 300,
    "protein_g": 150,
    "fat_g": 90,
    "cooked_weight_g": 2400,
}


class PotCookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, "pot_cooks.db", schema=True)
        self.now = COOK_DAY
        self.stamps = iter(f"2026-12-14T12:00:{n:02d}+00:00" for n in range(60))
        utc_now = lambda: next(self.stamps)
        local_now = lambda: self.now
        self.diary, self.library = build_nutrition_services(
            self.manager, utc_now, local_now
        )
        self.service = PotCookService(
            self.manager,
            utc_now,
            lambda: self.now.date(),
            lambda db, template_id: self.library.get_template_in_transaction(
                db, template_id
            ),
        )
        self.repository = NutritionRepository(utc_now)
        self.pot = self.library.save_template(dict(POT))
        self.plain = self.library.save_template(
            {"name": "Haferbrei", "description": "Hafer", "kcal": 400}
        )

    def remainders(self, template_id: str | None = None) -> dict[str, Any]:
        with self.manager.reader() as db:
            return read_pot_remainders(
                db,
                self.now.date(),
                self.library.list_templates(),
                self.repository,
                template_id,
            )

    def pots(self) -> list[dict[str, Any]]:
        return self.remainders()["pots"]

    def only(self) -> dict[str, Any]:
        (found,) = self.pots()
        return found

    def stored(self, template_id: str | None = None) -> dict[str, Any]:
        """The stored cook of a pot, empty without one."""
        with self.manager.reader() as db:
            return pot_cook_store.get(db, template_id or self.pot["id"]) or {}

    def next_day(self, days: int = 1) -> None:
        self.now += timedelta(days=days)

    def undo(self, write: Any, between: Any = None) -> Any:
        """Undo the changes ``write`` records, as the history's undo does, after
        ``between`` ran unrecorded."""
        records: dict[str, Any] = {
            "pot_cook": self.service,
            "nutrition_entry": self.diary,
        }
        with change_history.collect_changes() as changes:
            result = write()
        if between is not None:
            between()
        unused: Any = None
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

    def cook(self, weight: Any = None) -> dict[str, Any]:
        payload = {"id": self.pot["id"]}
        if weight is not None:
            payload["cooked_weight_g"] = weight
        return self.service.save(payload)

    # The cook

    def test_a_cook_is_stored_replaced_and_kept_when_identical(self) -> None:
        first = self.cook()
        self.assertEqual(
            ("2026-12-14", 2400.0, True, "Chili sin Carne"),
            (
                first["pot_cook"]["cooked_on"],
                first["pot_cook"]["cooked_weight_g"],
                first["changed"],
                first["pot_cook"]["name"],
            ),
        )
        self.assertFalse(self.cook()["changed"])
        self.assertFalse(self.cook(2400)["changed"])
        self.assertTrue(self.cook(2310.5)["changed"])
        self.assertEqual(2310.5, self.stored()["cooked_weight_g"])
        self.next_day()
        self.assertTrue(self.cook(2310.5)["changed"])
        self.assertEqual(
            ("2026-12-15", 2310.5),
            (self.stored()["cooked_on"], self.stored()["cooked_weight_g"]),
        )
        with self.manager.reader() as db:
            self.assertEqual(1, len(pot_cook_store.read_all(db)))

    def test_a_bad_cook_is_refused_and_stores_nothing(self) -> None:
        cases: list[tuple[Any, int, str | None]] = [
            ({"id": "nope"}, 404, None),
            ({"id": self.plain["id"]}, 400, "not_a_pot"),
            ({"id": self.pot["id"], "cooked_weight_g": 0}, 400, "invalid_pot_cook"),
            ({"id": self.pot["id"], "cooked_weight_g": -3}, 400, "invalid_pot_cook"),
            ({"id": self.pot["id"], "cooked_weight_g": 50001}, 400, "invalid_pot_cook"),
            ({"id": self.pot["id"], "cooked_weight_g": True}, 400, "invalid_pot_cook"),
            (
                {"id": self.pot["id"], "cooked_weight_g": "2400"},
                400,
                "invalid_pot_cook",
            ),
            (
                {"id": self.pot["id"], "cooked_weight_g": float("nan")},
                400,
                "invalid_pot_cook",
            ),
            (
                {"id": self.pot["id"], "cooked_on": "2026-12-01"},
                400,
                "invalid_pot_cook",
            ),
            ({"id": ""}, 400, "invalid_pot_cook"),
            ({"id": 7}, 400, "invalid_pot_cook"),
            ({}, 400, "invalid_pot_cook"),
            ("x", 400, "invalid_pot_cook"),
        ]
        for payload, status, reason in cases:
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.service.save(payload)
            self.assertEqual(
                (status, reason), (raised.exception.status, raised.exception.reason)
            )
        self.assertEqual({}, self.stored())
        self.assertEqual({}, self.stored(self.plain["id"]))
        self.assertTrue(self.cook(50000)["changed"])

    def test_each_cook_is_recorded_and_undo_restores_the_previous_cook(self) -> None:
        with self.manager.reader() as db:
            self.assertEqual((None, None), self.service.current(db, self.pot["id"]))
        with change_history.collect_changes() as changes:
            self.cook()
            self.next_day()
            self.cook(2000)
        self.assertEqual(["pot_cook"] * 2, [c["entity_type"] for c in changes])
        # An undone replacement brings the earlier cook back; an undone first
        # cook removes the row.
        self.undo(lambda: self.cook(1900))
        self.assertEqual(
            ("2026-12-15", 2000.0),
            (self.stored()["cooked_on"], self.stored()["cooked_weight_g"]),
        )
        self.undo(lambda: self.cook(1800))
        self.assertEqual(2000.0, self.stored()["cooked_weight_g"])
        other = self.library.save_template({**POT, "name": "Dal", "kcal": 1000})
        self.undo(lambda: self.service.save({"id": other["id"]}))
        self.assertEqual({}, self.stored(other["id"]))
        with self.manager.reader() as db:
            value, projection = self.service.current(db, self.pot["id"])
        self.assertEqual(
            {"cooked_on": "2026-12-15", "cooked_weight_g": 2000.0},
            projection,
        )
        self.assertEqual(projection, value)

    def test_undo_of_a_cook_holds_after_its_saved_meal_is_renamed_or_deleted(
        self,
    ) -> None:
        # The history keeps the day and the weight only: the meal's name is not hashed.
        def rename(name: str) -> Any:
            return lambda: self.library.save_template(
                {"id": self.pot["id"], "name": name}
            )

        # A first cook, a cook replacing one, then the saved meal renamed or
        # deleted before the undo.
        self.undo(lambda: self.cook(2000), rename("Dal"))
        self.assertEqual({}, self.stored())
        self.cook(2100)
        self.next_day()
        self.undo(lambda: self.cook(2000), rename("Dal 2"))
        self.assertEqual(
            ("2026-12-14", 2100.0),
            (self.stored()["cooked_on"], self.stored()["cooked_weight_g"]),
        )
        self.undo(
            lambda: self.cook(1900),
            lambda: self.library.delete_template(self.pot["id"]),
        )
        self.assertEqual(2100.0, self.stored()["cooked_weight_g"])

    def test_an_undone_first_cook_goes_after_its_saved_meal_is_deleted(self) -> None:
        self.undo(
            lambda: self.cook(), lambda: self.library.delete_template(self.pot["id"])
        )
        self.assertEqual({}, self.stored())

    def test_the_cook_route_saves_with_csrf_and_names_the_change(self) -> None:
        routes = NutritionPostRoutes(Mock(), Mock(), pot_cook=lambda: self.service)
        path = "/api/nutrition/pot-cook"
        route = next(r for r in routes.routes() if r.path == path)
        self.assertEqual((Access.SESSION_CSRF, "POST"), (route.access, route.method))
        handler = Mock()
        handler.read_json.return_value = {"id": self.pot["id"], "cooked_weight_g": 2350}
        dispatch_route(routes, handler, path, method="POST")
        status, body = handler.send_json.call_args.args
        self.assertEqual(
            (200, True, 2350.0, "pot_cook"),
            (
                status,
                body["ok"],
                body["pot_cook"]["cooked_weight_g"],
                body["change"]["entity_type"],
            ),
        )
        # The same cook again changes nothing and has no undo reference.
        dispatch_route(routes, handler, path, method="POST")
        self.assertIsNone(handler.send_json.call_args.args[1]["change"])
        handler.read_json.return_value = ["not", "an", "object"]
        with self.assertRaises(AppError):
            dispatch_route(routes, handler, path, method="POST")

    def test_the_read_route_names_the_pot_or_null(self) -> None:
        routes = NutritionGetRoutes(
            Mock(), Mock(), Mock(), pot_remainders=self.remainders
        )
        path = "/api/nutrition/pot-cook"
        route = next(r for r in routes.routes() if r.path == path)
        self.assertEqual((Access.SESSION, "GET"), (route.access, route.method))
        handler = Mock()
        handler.path = f"{path}?id={self.pot['id']}"
        dispatch_route(routes, handler, handler.path)
        self.assertIsNone(handler.send_json.call_args.args[1]["pot"])
        self.cook()
        self.diary.log_template(self.pot["id"], cooked_g=400)
        dispatch_route(routes, handler, handler.path)
        body = handler.send_json.call_args.args[1]
        self.assertEqual((2000.0, NOTE), (body["pot"]["remaining_g"], body["note"]))
        handler.path = path
        with self.assertRaises(AppError):
            dispatch_route(routes, handler, handler.path)

    # The pot link of an entry

    def test_only_an_entry_logged_from_a_pot_carries_its_id(self) -> None:
        by_grams = self.diary.log_template(self.pot["id"], cooked_g=350)
        by_share = self.diary.log_template(self.pot["id"], 0.25)
        tomorrow = (self.now + timedelta(days=1)).date().isoformat()
        draft = self.diary.log_template(
            self.pot["id"], cooked_g=450, planned=True, meal_date=tomorrow
        )
        plain = self.diary.log_template(self.plain["id"], 1)
        manual = self.diary.log_meal(
            {"description": "Chili sin Carne · 100 g von 2400 g: Hand", "kcal": 10}
        )
        for entry in (by_grams, by_share, draft):
            self.assertEqual(self.pot["id"], entry["template_id"])
            self.assertEqual(
                self.pot["id"], self.diary.get_meal(entry["id"])["template_id"]
            )
        self.assertTrue(draft["planned"])
        self.assertIsNone(plain["template_id"])
        self.assertIsNone(manual["template_id"])

    def test_the_link_survives_an_edit_a_confirmation_a_copy_and_an_undone_delete(
        self,
    ) -> None:
        entry = self.diary.log_template(self.pot["id"], cooked_g=350)
        edited = self.diary.update_meal(
            entry["id"], {"kcal": 500, "meal_type": "lunch"}
        )
        self.assertEqual((500, self.pot["id"]), (edited["kcal"], edited["template_id"]))
        # An edit cannot name or clear the link.
        forged = self.diary.update_meal(
            entry["id"],
            {
                "template_id": "other",
                "description": "Chili sin Carne · 350 g von 2400 g: x",
            },
        )
        self.assertEqual(self.pot["id"], forged["template_id"])
        draft = self.diary.log_template(self.pot["id"], cooked_g=200, planned=True)
        eaten = self.diary.confirm_draft(draft["id"])
        self.assertEqual(
            (False, self.pot["id"]), (eaten["planned"], eaten["template_id"])
        )
        copies = FrequentMealsService(
            self.manager, self.repository, lambda: self.now, None
        ).relog({"id": entry["id"]})["entries"]
        self.assertEqual(self.pot["id"], copies[0]["template_id"])
        self.undo(lambda: self.diary.delete_meal(entry["id"]))
        self.assertEqual(
            self.pot["id"], self.diary.get_meal(entry["id"])["template_id"]
        )

    # The remainder

    def test_the_remainder_is_the_cooked_weight_minus_the_pot_eaten_since_the_cook(
        self,
    ) -> None:
        self.assertEqual([], self.pots())
        self.cook()
        found = self.only()
        # A worked example: 2400 g cooked, nothing eaten yet.
        self.assertEqual(
            {
                "name": "Chili sin Carne",
                "template_id": self.pot["id"],
                "cooked_on": "2026-12-14",
                "cooked_weight_g": 2400.0,
                "remaining_g": 2400.0,
                "planned_g": 0.0,
                "use_by": "2026-12-17",
                "name_derived_g": 0.0,
                "unknown_entries": 0,
            },
            found,
        )
        self.assertEqual(NOTE, self.remainders()["note"])
        self.diary.log_template(self.pot["id"], cooked_g=350)
        self.assertEqual(2050.0, self.only()["remaining_g"])
        # A quarter of the pot is 600 g of its cooked weight.
        self.diary.log_template(self.pot["id"], 0.25)
        self.assertEqual(1450.0, self.only()["remaining_g"])
        self.assertEqual(0.0, self.only()["name_derived_g"])

    def test_every_logged_portion_lowers_the_rest_and_a_new_cook_resets_it(
        self,
    ) -> None:
        self.cook()
        before = self.only()["remaining_g"]
        for grams in (150, 275.5):
            self.diary.log_template(self.pot["id"], cooked_g=grams)
            after = self.only()["remaining_g"]
            self.assertEqual(grams, before - after)
            before = after
        # The next cook, a day later with a new weight, starts from that weight.
        self.next_day()
        self.cook(2000)
        self.assertEqual(2000.0, self.only()["remaining_g"])
        self.assertEqual("2026-12-15", self.only()["cooked_on"])
        self.assertEqual("2026-12-18", self.only()["use_by"])
        # A cook weighed the same day keeps the grams eaten that day.
        self.diary.log_template(self.pot["id"], cooked_g=100)
        self.cook(2100)
        self.assertEqual(2000.0, self.only()["remaining_g"])

    def test_entries_before_the_cook_day_and_other_pots_do_not_count(self) -> None:
        other = self.library.save_template({**POT, "name": "Dal"})
        self.diary.log_template(self.pot["id"], cooked_g=500, meal_date="2026-12-13")
        self.cook()
        self.diary.log_template(other["id"], cooked_g=700)
        self.diary.log_template(self.plain["id"], 1)
        self.assertEqual(2400.0, self.only()["remaining_g"])
        self.service.save({"id": other["id"], "cooked_weight_g": 2000})
        self.assertEqual(
            {"Chili sin Carne": 2400.0, "Dal": 1300.0},
            {pot["name"]: pot["remaining_g"] for pot in self.pots()},
        )
        self.assertEqual(
            ["Dal"], [p["name"] for p in self.remainders(other["id"])["pots"]]
        )

    def test_drafts_are_planned_apart_and_never_subtracted(self) -> None:
        self.cook()
        tomorrow = (self.now + timedelta(days=1)).date().isoformat()
        self.diary.log_template(
            self.pot["id"], cooked_g=450, planned=True, meal_date=tomorrow
        )
        self.diary.log_template(self.pot["id"], 0.25, planned=True)
        found = self.only()
        self.assertEqual((2400.0, 1050.0), (found["remaining_g"], found["planned_g"]))
        self.assertEqual(0, found["unknown_entries"])

    def test_an_entry_before_the_link_counts_by_the_saved_meals_name(self) -> None:
        self.cook()
        old = [
            "Chili sin Carne · 200 g von 2400 g: Bohnen",
            "chili SIN carne · 0,5 Portionen: Bohnen",
        ]
        for description in old:
            self.diary.log_meal({"description": description, "kcal": 100})
        # No link and another name: not this pot's.
        self.diary.log_meal(
            {"description": "Chilisauce · 100 g von 2400 g: x", "kcal": 5}
        )
        found = self.only()
        # 200 g as written and half of the 2400 g cook.
        self.assertEqual(1400.0, found["name_derived_g"])
        self.assertEqual(1000.0, found["remaining_g"])
        self.assertEqual(0, found["unknown_entries"])

    def test_an_entry_whose_grams_cannot_be_read_is_counted_unknown(self) -> None:
        self.cook()
        linked = self.diary.log_template(self.pot["id"], cooked_g=300)
        self.diary.update_meal(linked["id"], {"description": "Mein Chili"})
        self.diary.log_meal({"description": "Chili sin Carne · viel", "kcal": 100})
        self.diary.log_template(self.pot["id"], cooked_g=100, planned=True)
        draft = self.diary.log_template(self.pot["id"], cooked_g=100, planned=True)
        self.diary.update_meal(draft["id"], {"description": "Chili später"})
        found = self.only()
        self.assertEqual(3, found["unknown_entries"])
        self.assertEqual((2400.0, 100.0), (found["remaining_g"], found["planned_g"]))

    def test_a_pot_is_gone_when_eaten_up_or_past_its_use_by_day(self) -> None:
        self.cook()
        self.diary.log_template(self.pot["id"], cooked_g=2399)
        self.assertEqual(1.0, self.only()["remaining_g"])
        self.diary.log_template(self.pot["id"], cooked_g=1)
        self.assertEqual([], self.pots())
        self.next_day()
        self.cook(2400)
        # The cook day + 3 days is the last day it is listed.
        self.next_day(3)
        self.assertEqual("2026-12-18", self.only()["use_by"])
        self.next_day()
        self.assertEqual([], self.pots())
        # A saved meal that is no pot any more is not listed either.
        self.library.save_template({"id": self.pot["id"], "cooked_weight_g": None})
        self.now = COOK_DAY + timedelta(days=1)
        self.assertEqual([], self.pots())

    def test_a_pot_with_under_a_gram_left_is_gone(self) -> None:
        # 0.2 g left would read "Rest 0 g"; 1 g is still listed.
        self.cook(1000)
        self.diary.log_template(self.pot["id"], cooked_g=999)
        self.assertEqual(1.0, self.only()["remaining_g"])
        self.diary.log_template(self.pot["id"], cooked_g=0.8)
        self.assertEqual([], self.pots())

    def test_the_pots_are_listed_by_their_use_by_day(self) -> None:
        other = self.library.save_template({**POT, "name": "Dal"})
        self.service.save({"id": other["id"]})
        self.next_day()
        self.cook()
        self.assertEqual(
            [("Dal", "2026-12-17"), ("Chili sin Carne", "2026-12-18")],
            [(pot["name"], pot["use_by"]) for pot in self.pots()],
        )


if __name__ == "__main__":
    unittest.main()
