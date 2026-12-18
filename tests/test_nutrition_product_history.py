"""Saved food products record change history, so a Coach turn can undo them.

Temporary database and synthetic products only.
"""

from __future__ import annotations

import threading
import unittest
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

from nutrition_service_support import build_nutrition_services
from support import temp_database

from backend import change_history
from backend.coach.change_receipts import change_summary
from backend.db.repositories import FoodDatabaseEntryRepository
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.nutrition.food_mirror import FoodDatabaseMirror

PRODUCT: dict[str, Any] = {
    "name": "Skyr",
    "brand": "Arla",
    "barcode": "5711953068011",
    "basis_amount": 100,
    "basis_unit": "g",
    "kcal": 63,
    "carbs_g": 4,
    "protein_g": 11,
    "fat_g": 0.2,
    "source": "manual",
}


class NutritionProductHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, "product_history.db", schema=True)
        self.diary, self.library = build_nutrition_services(
            self.manager,
            lambda: "2026-09-24T12:00:00+00:00",
            lambda: datetime(2026, 9, 24, 12, 0, tzinfo=UTC),
        )
        self.catalog = self.library.product_catalog
        self.mirror = FoodDatabaseMirror(
            lambda: self.manager, lambda: "2026-09-24T12:00:00+00:00"
        )

    def collected(self, write: Any) -> tuple[Any, list[dict[str, str]]]:
        with change_history.collect_changes() as changes:
            result = write()
        return result, changes

    def undo(self, changes: list[dict[str, str]]) -> None:
        unused: Any = None
        services = {
            "nutrition_product": self.catalog,
            "food_database_entry": self.mirror,
        }
        undo = HistoryUndoService(
            self.manager,
            ChangeHistoryService(self.manager, unused, record_services=services),
            unused,
            record_services=services,
            profile_mutation_coordinator=threading.RLock(),
        )
        with self.manager.unit_of_work() as db:
            undo.apply_many(db, changes)

    def stored_food(self, food_id: str) -> dict[str, Any]:
        entry = self.mirror.get(food_id)
        assert entry is not None
        return entry

    def history_actions(self) -> list[str]:
        with self.manager.reader() as db:
            return [
                row["action"]
                for row in db.execute(
                    "SELECT action FROM change_history WHERE entity_type="
                    "'nutrition_product' ORDER BY created_at, rowid"
                ).fetchall()
            ]

    def test_create_update_and_archive_each_record_one_change(self) -> None:
        saved = self.library.product_catalog.save_product(PRODUCT)
        self.library.product_catalog.update_product(saved["id"], {"kcal": 70})
        self.library.product_catalog.update_product(saved["id"], {"kcal": 70})
        self.library.product_catalog.set_favorite(saved["id"], True)
        self.library.product_catalog.archive_product(saved["id"])
        self.assertEqual(self.history_actions(), ["create", "update", "update"])

    def test_undoing_an_edit_restores_the_web_source_mark(self) -> None:
        # #5099 (Fable): the edit ends the mark; its undo brings the value and
        # its page back; the same value typed again by hand stays the athlete's.
        saved = self.catalog.save_product(PRODUCT)
        page = "https://shop.example/skyr"
        self.catalog.fill_product_gaps(
            [
                {
                    "id": saved["id"],
                    "values": {"saturated_fat_g": 0.1},
                    "origin": "manual",
                    "source_urls": {"saturated_fat_g": page},
                }
            ]
        )
        mark = self.catalog.get_product(saved["id"])["filled_fields"]["saturated_fat_g"]
        _, edit = self.collected(
            lambda: self.catalog.update_product(saved["id"], {"saturated_fat_g": 0.3})
        )
        self.assertNotIn(
            "saturated_fat_g", self.catalog.get_product(saved["id"])["filled_fields"]
        )
        self.undo(edit)
        restored = self.catalog.get_product(saved["id"])
        self.assertEqual(restored["saturated_fat_g"], 0.1)
        self.assertEqual(restored["filled_fields"]["saturated_fat_g"], mark)
        # Edited again, then the marked value typed by hand: no mark returns.
        self.catalog.update_product(saved["id"], {"saturated_fat_g": 0.5})
        self.catalog.update_product(saved["id"], {"saturated_fat_g": 0.1})
        self.assertNotIn(
            "saturated_fat_g", self.catalog.get_product(saved["id"])["filled_fields"]
        )

    def test_not_suggest_is_one_change_that_undo_takes_back(self) -> None:
        saved = self.catalog.save_product(PRODUCT)
        self.assertNotIn("not_suggest", self.catalog.get_product(saved["id"]))
        marked, changes = self.collected(
            lambda: self.catalog.set_not_suggest(saved["id"], True)
        )
        self.assertIs(marked["not_suggest"], True)
        self.assertEqual(self.history_actions(), ["create", "update"])
        # The same value again records nothing; an edit and a star keep it.
        _, again = self.collected(
            lambda: self.catalog.set_not_suggest(saved["id"], True)
        )
        self.assertEqual(again, [])
        self.catalog.set_favorite(saved["id"], True)
        self.catalog.update_product(saved["id"], {"name": "Skyr natur"})
        self.assertIs(self.catalog.get_product(saved["id"])["not_suggest"], True)
        with self.assertRaises(AppError) as stale:
            self.undo(changes)
        self.assertEqual(stale.exception.status, 409)
        # Unset it; undoing that sets it again, undoing the first clears it.
        _, unset = self.collected(
            lambda: self.catalog.set_not_suggest(saved["id"], False)
        )
        self.assertNotIn("not_suggest", self.catalog.get_product(saved["id"]))
        self.undo(unset)
        self.assertIs(self.catalog.get_product(saved["id"])["not_suggest"], True)
        self.assertEqual(self.catalog.get_product(saved["id"])["name"], "Skyr natur")
        self.assertEqual(self.catalog.get_product(saved["id"])["favorite"], 1)
        _, again_unset = self.collected(
            lambda: self.catalog.set_not_suggest(saved["id"], False)
        )
        self.assertEqual(len(again_unset), 1)

    def test_a_manual_food_group_is_checked_listed_and_one_change_undo_takes_back(
        self,
    ) -> None:
        saved = self.catalog.save_product(PRODUCT)
        self.assertNotIn("food_group", saved)
        tagged, changes = self.collected(
            lambda: self.catalog.update_product(saved["id"], {"food_group": "dairy"})
        )
        self.assertEqual("dairy", tagged["food_group"])
        self.assertEqual(self.history_actions(), ["create", "update"])
        # The list names the group of the tag; an untagged own product has none.
        other = self.catalog.save_product({**PRODUCT, "name": "Salz", "barcode": None})
        listed = self.catalog.list_all_products()
        self.assertFalse(any("group" in p for p in listed))
        groups = {p["name"]: p.get("group") for p in self.catalog.with_groups(listed)}
        self.assertEqual({"Skyr": "dairy", "Salz": None}, groups)
        self.assertNotIn("food_group", self.catalog.get_product(other["id"]))
        # An edit that leaves it out keeps it; an unknown group is refused.
        self.catalog.update_product(saved["id"], {"name": "Skyr natur"})
        self.assertEqual("dairy", self.catalog.get_product(saved["id"])["food_group"])
        with self.assertRaises(AppError) as refused:
            self.catalog.update_product(saved["id"], {"food_group": "candy"})
        self.assertEqual(refused.exception.status, 400)
        # The product changed since: the older change goes stale, not wrong.
        with self.assertRaises(AppError) as stale:
            self.undo(changes)
        self.assertEqual(stale.exception.status, 409)
        # "automatisch" clears the tag, and undoing that puts it back.
        cleared, unset = self.collected(
            lambda: self.catalog.update_product(saved["id"], {"food_group": None})
        )
        self.assertNotIn("food_group", cleared)
        self.undo(unset)
        self.assertEqual("dairy", self.catalog.get_product(saved["id"])["food_group"])
        _, again = self.collected(
            lambda: self.catalog.update_product(saved["id"], {"food_group": ""})
        )
        self.undo(again)
        self.assertEqual("dairy", self.catalog.get_product(saved["id"])["food_group"])

    def test_an_older_change_no_longer_undoes_once_the_item_is_flagged(self) -> None:
        # #4993: a row recorded before the flag was set must not delete a
        # since-flagged product, and matches again once the flag is cleared.
        saved, created = self.collected(lambda: self.catalog.save_product(PRODUCT))
        self.catalog.set_not_suggest(saved["id"], True)
        with self.assertRaises(AppError) as stale:
            self.undo(created)
        self.assertEqual(stale.exception.status, 409)
        self.assertIs(self.catalog.get_product(saved["id"])["not_suggest"], True)
        self.catalog.set_not_suggest(saved["id"], False)
        self.undo(created)
        with self.assertRaises(AppError):
            self.catalog.get_product(saved["id"])
        # The other order: a change recorded while flagged undoes and keeps it.
        other = self.catalog.save_product({**PRODUCT, "barcode": None, "name": "Quark"})
        self.catalog.set_not_suggest(other["id"], True)
        _, edited = self.collected(
            lambda: self.catalog.update_product(other["id"], {"kcal": 80})
        )
        self.undo(edited)
        restored = self.catalog.get_product(other["id"])
        self.assertEqual((restored["kcal"], restored["not_suggest"]), (63, True))

    def test_an_older_food_change_no_longer_undoes_once_the_food_is_flagged(
        self,
    ) -> None:
        food: dict[str, Any] = {
            "id": "off:4006381333931",
            "name": "Synthetic bar",
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 500, "salt_g": None},
        }
        with self.manager.unit_of_work() as db:
            FoodDatabaseEntryRepository().upsert(db, food, "2026-09-01")
        fill = [{"id": food["id"], "values": {"salt_g": 0.7}, "origin": "manual"}]
        _, filled = self.collected(lambda: self.catalog.fill_product_gaps(fill))
        self.catalog.set_not_suggest(food["id"], True)
        with self.assertRaises(AppError) as stale:
            self.undo(filled)
        self.assertEqual(stale.exception.status, 409)
        self.assertEqual(self.stored_food(food["id"])["per_100"]["salt_g"], 0.7)
        self.catalog.set_not_suggest(food["id"], False)
        self.undo(filled)
        self.assertIsNone(self.stored_food(food["id"])["per_100"]["salt_g"])

    def test_not_suggest_of_a_new_product_is_undone_with_its_change(self) -> None:
        saved = self.catalog.save_product(PRODUCT)
        _, changes = self.collected(
            lambda: self.catalog.set_not_suggest(saved["id"], True)
        )
        self.undo(changes)
        self.assertNotIn("not_suggest", self.catalog.get_product(saved["id"]))

    def test_not_suggest_of_a_stored_food_is_a_food_change_and_needs_a_known_id(
        self,
    ) -> None:
        food: dict[str, Any] = {
            "id": "off:4006381333931",
            "name": "Synthetic bar",
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 500},
        }
        with self.manager.unit_of_work() as db:
            FoodDatabaseEntryRepository().upsert(db, food, "2026-09-01")
        marked, changes = self.collected(
            lambda: self.catalog.set_not_suggest(food["id"], True)
        )
        self.assertIs(marked["not_suggest"], True)
        self.assertEqual(
            [(c["entity_type"], c["action"]) for c in changes],
            [("food_database_entry", "update")],
        )
        self.assertIs(self.stored_food(food["id"])["not_suggest"], True)
        self.undo(changes)
        self.assertNotIn("not_suggest", self.stored_food(food["id"]))
        for product_id, value, status in (
            ("missing", True, 404),
            (food["id"], "true", 400),
            (food["id"], None, 400),
        ):
            with self.subTest(value=value), self.assertRaises(AppError) as raised:
                self.catalog.set_not_suggest(product_id, value)
            self.assertEqual(raised.exception.status, status)

    def test_undo_of_a_created_product_removes_it(self) -> None:
        saved, changes = self.collected(
            lambda: self.library.product_catalog.save_product(PRODUCT)
        )
        self.undo(changes)
        with self.assertRaises(AppError):
            self.library.product_catalog.get_product(saved["id"])

    def test_undo_of_an_edit_restores_the_previous_values(self) -> None:
        saved = self.library.product_catalog.save_product(PRODUCT)
        _, changes = self.collected(
            lambda: self.library.product_catalog.update_product(
                saved["id"], {"name": "Quark", "kcal": 80, "sugar_g": 3}
            )
        )
        self.undo(changes)
        restored = self.library.product_catalog.get_product(saved["id"])
        for key in ("name", "brand", "barcode", "kcal", "carbs_g", "sugar_g"):
            self.assertEqual(restored[key], saved[key], key)

    def test_undo_of_an_archive_brings_the_product_back(self) -> None:
        saved = self.library.product_catalog.save_product(PRODUCT)
        archived, changes = self.collected(
            lambda: self.library.product_catalog.archive_product(saved["id"])
        )
        self.assertEqual(archived["status"], "archived")
        self.undo(changes)
        self.assertEqual(
            self.library.product_catalog.get_product(saved["id"])["status"], "active"
        )
        self.assertEqual(
            self.library.product_catalog.calculate_product(saved["id"], 200, "g")[
                "kcal"
            ],
            126,
        )

    def test_undo_of_a_delete_restores_unset_fields_and_stays_usable(self) -> None:
        saved = self.library.product_catalog.save_product(
            {key: value for key, value in PRODUCT.items() if key != "barcode"}
        )
        self.assertIsNone(saved["sugar_g"])
        self.assertIsNone(saved["barcode"])
        with self.manager.unit_of_work() as db:
            self.catalog._products.delete(db, saved["id"])
            record = change_history.record_change(
                db, "nutrition_product", saved["id"], "delete", saved, None
            )
        assert record is not None
        self.undo([{key: record[key] for key in change_history.UNDO_REFERENCE_FIELDS}])
        restored = self.library.product_catalog.get_product(saved["id"])
        self.assertIsNone(restored["sugar_g"])
        self.assertIsNone(restored["barcode"])
        self.assertEqual(restored["kcal"], 63)
        calculated = self.library.product_catalog.calculate_product(
            saved["id"], 50, "g"
        )
        self.assertEqual(calculated["kcal"], 31.5)

    def test_undo_keeps_diary_entries_that_used_the_product(self) -> None:
        saved = self.library.product_catalog.save_product(PRODUCT)
        _, changes = self.collected(
            lambda: self.library.product_catalog.archive_product(saved["id"])
        )
        meal = self.diary.log_meal(
            {
                "meal_date": "2026-09-24",
                "meal_type": "snack",
                "description": "Skyr",
                "kcal": 63,
            }
        )
        self.undo(changes)
        self.assertEqual(self.diary.get_meal(meal["id"])["description"], "Skyr")

    def test_undo_is_refused_when_the_barcode_was_taken(self) -> None:
        saved = self.library.product_catalog.save_product(PRODUCT)
        _, changes = self.collected(
            lambda: self.library.product_catalog.update_product(
                saved["id"], {"barcode": None}
            )
        )
        self.library.product_catalog.save_product({**PRODUCT, "name": "Other"})
        with self.assertRaises(AppError) as raised:
            self.undo(changes)
        self.assertEqual(raised.exception.status, 409)

    def test_undo_is_refused_after_a_later_edit(self) -> None:
        saved, changes = self.collected(
            lambda: self.library.product_catalog.save_product(PRODUCT)
        )
        self.library.product_catalog.update_product(saved["id"], {"kcal": 64})
        with self.assertRaises(AppError) as raised:
            self.undo(changes)
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(
            self.library.product_catalog.get_product(saved["id"])["kcal"], 64
        )

    def test_undo_of_a_gap_fill_empties_exactly_the_filled_fields(self) -> None:
        own = self.catalog.save_product({**PRODUCT, "fat_g": None, "salt_g": None})
        food: dict[str, Any] = {
            "id": "off:4006381333931",
            "name": "Synthetic bar",
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 500, "salt_g": None},
        }
        with self.manager.unit_of_work() as db:
            FoodDatabaseEntryRepository().upsert(db, food, "2026-09-01")
        fill = [
            {
                "id": own["id"],
                "values": {"fat_g": 1.5, "salt_g": 0.2},
                "origin": "manual",
            },
            {
                "id": food["id"],
                "values": {"salt_g": 0.7, "kcal": 1},
                "origin": "manual",
            },
        ]
        result, changes = self.collected(lambda: self.catalog.fill_product_gaps(fill))

        self.assertEqual(
            [item["id"] for item in result["changes"]], [own["id"], food["id"]]
        )
        self.assertEqual(
            [(change["action"], change["entity_type"]) for change in changes],
            [("update", "nutrition_product"), ("update", "food_database_entry")],
        )
        self.assertEqual(self.stored_food(food["id"])["per_100"]["salt_g"], 0.7)
        self.assertEqual(self.stored_food(food["id"])["per_100"]["kcal"], 500)

        self.undo(changes)

        restored = self.catalog.get_product(own["id"])
        self.assertEqual((restored["fat_g"], restored["salt_g"]), (None, None))
        self.assertEqual((restored["kcal"], restored["filled_fields"]), (63, {}))
        entry = self.stored_food(food["id"])
        self.assertEqual(
            (entry["per_100"]["salt_g"], entry["per_100"]["kcal"]), (None, 500)
        )
        self.assertEqual(entry["filled_fields"], {})

    def test_undo_of_a_gap_fill_names_its_products_and_keeps_an_earlier_fill(
        self,
    ) -> None:
        own = self.catalog.save_product({**PRODUCT, "name": "Synthetic skyr"})
        food: dict[str, Any] = {
            "id": "off:4006381333931",
            "name": "Synthetic bar",
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 500},
        }
        self.mirror.refresh([food])
        self.catalog.fill_product_gaps(
            [{"id": food["id"], "values": {"fat_g": 30}, "origin": "manual"}]
        )
        result, changes = self.collected(
            lambda: self.catalog.fill_product_gaps(
                [
                    {"id": own["id"], "values": {"salt_g": 0.2}, "origin": "manual"},
                    {"id": food["id"], "values": {"salt_g": 0.7}, "origin": "manual"},
                ]
            )
        )
        self.assertEqual(
            [(item["name"], item["written"][0]["field"]) for item in result["changes"]],
            [("Synthetic skyr", "salt_g"), ("Synthetic bar", "salt_g")],
        )

        self.undo(changes)

        self.assertIsNone(self.catalog.get_product(own["id"])["salt_g"])
        restored = self.stored_food(food["id"])
        self.assertNotIn("salt_g", restored["per_100"])
        self.assertEqual(restored["per_100"]["fat_g"], 30)
        self.assertEqual(restored["filled_fields"]["fat_g"]["origin"], "manual")

    def test_undo_of_a_gap_fill_is_refused_after_the_food_changed(self) -> None:
        food: dict[str, Any] = {
            "id": "yazio:0a1b2c3d-0000-4000-8000-000000000001",
            "name": "Synthetic oat drink",
            "basis_amount": 100,
            "basis_unit": "ml",
            "per_100": {"kcal": 45},
        }
        with self.manager.unit_of_work() as db:
            FoodDatabaseEntryRepository().upsert(db, food, "2026-09-01")
        _, changes = self.collected(
            lambda: self.catalog.fill_product_gaps(
                [{"id": food["id"], "values": {"fat_g": 1}, "origin": "manual"}]
            )
        )
        with self.manager.unit_of_work() as db:
            FoodDatabaseEntryRepository().upsert(
                db, {**food, "per_100": {"kcal": 45, "fat_g": 2}}, "2026-09-02"
            )
        with self.assertRaises(AppError) as raised:
            self.undo(changes)
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(self.stored_food(food["id"])["per_100"]["fat_g"], 2)

    def test_undo_of_an_edit_restores_the_food_and_of_a_re_check_the_product(
        self,
    ) -> None:
        food: dict[str, Any] = {
            "id": "off:5711953068011",
            "name": "Synthetic skyr",
            "brands": "Synthetic",
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 60, "carbs_g": 4, "protein_g": 11},
            "portion_amount": 150,
            "portion_unit": "g",
        }
        # The product exists first, so only a re-check can fill its gaps.
        own = self.catalog.save_product(
            {**PRODUCT, "fat_g": None, "salt_g": None, "brand": ""}
        )
        with self.manager.unit_of_work() as db:
            FoodDatabaseEntryRepository().upsert(db, food, "2026-09-01")
        _, edit = self.collected(
            lambda: self.catalog.update_product(food["id"], {"kcal": 65, "fat_g": 0.3})
        )
        self.assertEqual(self.stored_food(food["id"])["per_100"]["kcal"], 65)

        self.undo(edit)

        entry = self.stored_food(food["id"])
        self.assertEqual(
            (entry["per_100"]["kcal"], entry["per_100"].get("fat_g")), (60, None)
        )
        self.assertEqual(entry["filled_fields"], {})
        # Undo of a size edit brings the database's size back (#4440).
        _, size_edit = self.collected(
            lambda: self.catalog.update_product(
                food["id"], {"portion_amount": None, "portion_unit": None}
            )
        )
        self.assertIsNone(self.stored_food(food["id"])["portion_amount"])
        self.undo(size_edit)
        entry = self.stored_food(food["id"])
        self.assertEqual((entry["portion_amount"], entry["filled_fields"]), (150, {}))
        # Undo of a second edit keeps the first edit and its mark, so a later
        # re-check still keeps the athlete's value.
        self.catalog.update_product(food["id"], {"kcal": 65})
        _, second = self.collected(
            lambda: self.catalog.update_product(food["id"], {"kcal": 70})
        )
        self.undo(second)
        entry = self.stored_food(food["id"])
        self.assertEqual(entry["per_100"]["kcal"], 65)
        self.assertEqual(entry["filled_fields"]["kcal"]["origin"], "manual")

        with patch.object(
            self.library.food_database, "refresh_barcode", return_value=""
        ):
            refreshed, recheck = self.collected(
                lambda: self.library.refresh_database_food(own["id"])
            )
        self.assertEqual(refreshed["product"]["brand"], "Synthetic")
        self.assertEqual(
            [(c["action"], c["entity_type"]) for c in recheck],
            [("update", "nutrition_product")],
        )

        self.undo(recheck)

        restored = self.catalog.get_product(own["id"])
        self.assertEqual((restored["brand"], restored["filled_fields"]), ("", {}))

    def test_a_coach_turn_that_saves_a_product_is_undoable(self) -> None:
        summary = change_summary(
            [
                {
                    "tool": tool,
                    "result": {"ok": True},
                    "changes": [{"id": "x", "action": "create"}],
                }
                for tool in ("save_nutrition_product", "fill_nutrition_product_gaps")
            ]
        )
        assert summary is not None
        self.assertTrue(summary["undoable"])


if __name__ == "__main__":
    unittest.main()
