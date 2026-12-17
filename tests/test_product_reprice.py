"""Correcting the past meals of a product whose values changed, as one run (#4926)."""

from __future__ import annotations

import threading
import unittest
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock, patch

from nutrition_service_support import build_nutrition_services
from support import temp_database

from backend.db import row_factory
from backend.db.repositories import FoodDatabaseEntryRepository, NutritionRepository
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.nutrition.food_database import FoodDatabaseService
from backend.nutrition.intake_totals import basis_value
from backend.nutrition.product_reprice import ProductRepriceService
from backend.sync.intervals_nutrition_push import IntervalsNutritionPush

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
FOOD_ID = "off:4000000000017"
OTHER_FOOD = {
    "id": "bls:X100", "name": "Hafer", "basis_amount": 100, "basis_unit": "g",
    "per_100": {"kcal": 100, "carbs_g": 20, "protein_g": 4, "fat_g": 2},
}  # fmt: skip


class FakeIntervals:
    def __init__(self) -> None:
        self.puts: list[str] = []

    def put_nutrition_totals(self, day: str, _fields: dict[str, Any]) -> None:
        self.puts.append(day)


class ProductRepriceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(
            self, "reprice.db", row_factory=row_factory, schema=True
        )
        stored = {
            "id": FOOD_ID, "name": "Haferdrink", "basis_amount": 100, "basis_unit": "g",
            "per_100": {"kcal": 50, "carbs_g": 11, "protein_g": 0.3, "fat_g": 0.1},
        }  # fmt: skip
        foods = {FOOD_ID: stored, OTHER_FOOD["id"]: OTHER_FOOD}
        # The real calculation over foods the test names: no lookup leaves the test.
        self.food_database = FoodDatabaseService()
        self.food_database.resolve = Mock(side_effect=lambda id: dict(foods[id]))  # type: ignore[method-assign]
        self.diary, self.library = build_nutrition_services(
            self.manager,
            lambda: NOW.isoformat(),
            lambda: NOW,
            food_database=self.food_database,
        )
        self.client = FakeIntervals()
        self.push = IntervalsNutritionPush(
            lambda: self.manager, lambda: self.client, lambda: True, lambda: NOW,
            start=lambda run: run(),
        )  # fmt: skip
        self.reprice = ProductRepriceService(
            self.manager, self.library.component_calculator,
            NOW.isoformat, self.push.changed,
        )  # fmt: skip
        with self.manager.unit_of_work() as db:
            FoodDatabaseEntryRepository().upsert(db, stored, "2026-12-01")

    def product(self, name: str, **values: Any) -> dict[str, Any]:
        return self.library.product_catalog.save_product(
            {"name": name, "basis_amount": 100, "basis_unit": "g", "source": "manual",
             "kcal": 60, "carbs_g": 4, "protein_g": 11, "fat_g": 0.3, **values}
        )  # fmt: skip

    def edit(self, product: dict[str, Any], **values: Any) -> None:
        self.library.product_catalog.update_product(product["id"], values)

    def entries(self) -> dict[str, dict[str, Any]]:
        with self.manager.reader() as db:
            rows = db.execute("SELECT id FROM nutrition_logs").fetchall()
        return {row["id"]: self.diary.get_meal(row["id"]) for row in rows}

    def history_rows(self) -> int:
        with self.manager.reader() as db:
            return db.execute("SELECT COUNT(*) AS n FROM change_history").fetchone()[
                "n"
            ]

    def build(self) -> dict[str, Any]:
        """Skyr in four meals, a Hafer meal that does not use it, one after the fix."""
        skyr = self.product("Skyr", sugar_g=4, fiber_g=0, salt_g=0.1)
        hafer = self.product(
            "Haferflocken", kcal=370, carbs_g=60, protein_g=13, fat_g=7
        )
        single = self.diary.log_product(skyr["id"], 150, "g", meal_date="2026-12-10")
        composite = self.diary.log_meal({
            "meal_date": "2026-12-08", "meal_type": "breakfast", "description": "Bowl",
            "components": [
                {"kind": "local_product", "product_id": skyr["id"], "amount": 200, "unit": "g"},
                {"kind": "local_product", "product_id": hafer["id"], "amount": 50, "unit": "g"},
            ],
        })  # fmt: skip
        other = self.diary.log_product(hafer["id"], 100, "g", meal_date="2026-12-09")
        self.edit(skyr, kcal=50, protein_g=12)
        # Logged after the correction: it already holds the current values.
        later = self.diary.log_product(skyr["id"], 100, "g", meal_date="2026-12-11")
        return {"skyr": skyr, "single": single["id"], "composite": composite["id"],
                "other": other["id"], "later": later["id"]}  # fmt: skip

    def test_a_confirmed_run_reprices_exactly_the_meals_with_other_values(self) -> None:
        ids = self.build()
        before = self.entries()
        self.assertEqual(
            90, before[ids["single"]]["kcal"]
        )  # the product alone changed nothing
        result = self.reprice.run({"id": ids["skyr"]["id"], "confirmed": True})
        self.assertEqual(2, result["count"])
        after = self.entries()
        # Single product meal: 150 g of 50 kcal and 12 g protein per 100 g.
        self.assertEqual(
            (75, 18.0),
            (after[ids["single"]]["kcal"], after[ids["single"]]["protein_g"]),
        )
        self.assertEqual(50, after[ids["single"]]["nutrition_basis"]["product"]["kcal"])
        self.assertEqual(150, after[ids["single"]]["nutrition_basis"]["amount"])
        # Composite meal: 200 g Skyr and 50 g Haferflocken; the other component stays.
        self.assertEqual(
            (285, 30.5),
            (after[ids["composite"]]["kcal"], after[ids["composite"]]["protein_g"]),
        )
        components = after[ids["composite"]]["nutrition_basis"]["components"]
        self.assertEqual([100, 185], [c["kcal"] for c in components])
        self.assertEqual([200, 50], [c["amount"] for c in components])
        # Other products' meals and the meal that held the values are not touched.
        for key in ("other", "later"):
            self.assertEqual(before[ids[key]], after[ids[key]])

    def test_the_preview_lists_the_meals_and_writes_nothing(self) -> None:
        ids = self.build()
        before, history = self.entries(), self.history_rows()
        preview = self.reprice.preview(ids["skyr"]["id"])
        self.assertEqual({"id": ids["skyr"]["id"], "name": "Skyr"}, preview["product"])
        self.assertEqual((2, 2), (preview["count"], preview["days"]))
        self.assertEqual(
            [("2026-12-10", 90, 75), ("2026-12-08", 305, 285)],
            [
                (e["meal_date"], e["kcal_before"], e["kcal_after"])
                for e in preview["entries"]
            ],
        )
        self.assertEqual(
            {"kcal": -35, "carbs_g": 0, "protein_g": 3.5, "fat_g": 0}, preview["totals"]
        )
        self.assertEqual((before, history), (self.entries(), self.history_rows()))

    def test_nothing_past_changes_without_a_confirmed_request(self) -> None:
        ids = self.build()
        before, history = self.entries(), self.history_rows()
        for payload in (
            {"id": ids["skyr"]["id"]},
            {"id": ids["skyr"]["id"], "confirmed": "yes"},
            None,
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.reprice.run(payload)
            self.assertEqual("confirmation_required", raised.exception.reason)
        self.assertEqual((before, history), (self.entries(), self.history_rows()))
        self.assertEqual([], self.client.puts)

    def test_a_product_without_other_values_or_archived_changes_nothing(self) -> None:
        ids = self.build()
        self.reprice.run({"id": ids["skyr"]["id"], "confirmed": True})
        self.assertEqual(
            {"ok": True, "count": 0, "change": None},
            self.reprice.run({"id": ids["skyr"]["id"], "confirmed": True}),
        )
        self.library.product_catalog.archive_product(ids["skyr"]["id"])
        self.assertEqual(0, self.reprice.preview(ids["skyr"]["id"])["count"])
        with self.assertRaises(AppError) as raised:
            self.reprice.preview("missing")
        self.assertEqual("nutrition_product_not_found", raised.exception.reason)

    def test_the_snapshot_keeps_sugar_fibre_and_salt_in_step(self) -> None:
        skyr = self.product("Skyr", sugar_g=4, fiber_g=0, salt_g=0.1)
        meal = self.diary.log_product(skyr["id"], 200, "g", meal_date="2026-12-10")
        self.edit(skyr, salt_g=0.5)  # kcal and macros stay: only the salt differs
        self.assertEqual(
            0.2,
            basis_value(self.diary.get_meal(meal["id"])["nutrition_basis"], "salt_g"),
        )
        preview = self.reprice.preview(skyr["id"])
        self.assertEqual((1, 0), (preview["count"], preview["totals"]["kcal"]))
        self.reprice.run({"id": skyr["id"], "confirmed": True})
        self.assertEqual(
            1.0,
            basis_value(self.diary.get_meal(meal["id"])["nutrition_basis"], "salt_g"),
        )
        self.assertEqual(120, self.diary.get_meal(meal["id"])["kcal"])

    def test_a_database_food_reprices_its_database_and_product_meals(self) -> None:
        drink = self.diary.log_meal({
            "meal_date": "2026-12-10", "meal_type": "snack", "description": "Drink",
            "food_ingredients": [{"food_id": FOOD_ID, "amount": 200, "unit": "g"},
                                 {"food_id": OTHER_FOOD["id"], "amount": 100, "unit": "g"}],
        })  # fmt: skip
        mixed = self.diary.log_meal({
            "meal_date": "2026-12-09", "meal_type": "lunch", "description": "Mix",
            "components": [{"kind": "database", "food_id": FOOD_ID, "amount": 100, "unit": "g"},
                           {"kind": "local_product", "product_id": FOOD_ID, "amount": 100, "unit": "g"}],
        })  # fmt: skip
        self.assertEqual(
            (200, 100),
            (self.entries()[drink["id"]]["kcal"], self.entries()[mixed["id"]]["kcal"]),
        )
        self.library.product_catalog.update_product(FOOD_ID, {"kcal": 40})
        self.assertEqual(2, self.reprice.preview(FOOD_ID)["count"])
        self.reprice.run({"id": FOOD_ID, "confirmed": True})
        after = self.entries()
        # 200 g at 40 kcal plus the other 100 g at 100 kcal; 100 g at 40 kcal twice.
        self.assertEqual(180, after[drink["id"]]["kcal"])
        ingredients = after[drink["id"]]["nutrition_basis"]["ingredients"]
        self.assertEqual([40, 100], [item["per_100"]["kcal"] for item in ingredients])
        self.assertEqual([200, 100], [item["amount"] for item in ingredients])
        self.assertEqual(80, after[mixed["id"]]["kcal"])

    def with_basis(self, day: str, basis: dict[str, Any], kcal: int) -> str:
        """A meal logged by hand, then given a stored basis of an older shape."""
        meal = self.diary.log_meal({
            "meal_date": day, "meal_type": "lunch", "description": "Alt", "kcal": kcal,
            "carbs_g": 1, "protein_g": 1, "fat_g": 1,
        })  # fmt: skip
        with self.manager.unit_of_work() as db:
            entry = self.diary.get_meal(meal["id"])
            NutritionRepository(NOW.isoformat).update(
                db, meal["id"], {**entry, "nutrition_basis": basis}
            )
        return meal["id"]

    def test_a_wrapped_or_single_database_basis_is_corrected_too(self) -> None:
        food = {k: v for k, v in dict(self.food_database.resolve(FOOD_ID)).items()}
        wrapped = self.with_basis(
            "2026-12-10",
            {"kind": "composite", "version": 1, "components": [
                {"kind": "manual", "name": "Alt", "amount": 100, "unit": "g",
                 "kcal": 50, "carbs_g": 11, "protein_g": 0.3, "fat_g": 0.1,
                 # Ingredients without a unit take the food's own.
                 "nutrition_basis": {"kind": "database", "ingredients": [{**food, "amount": 100}]}},
            ]},
            50,
        )  # fmt: skip
        single = self.with_basis(
            "2026-12-09",
            {"kind": "database", "food": food, "amount": 200, "unit": "g"},
            100,
        )
        self.library.product_catalog.update_product(FOOD_ID, {"kcal": 40})
        self.assertEqual(2, self.reprice.preview(FOOD_ID)["count"])
        self.reprice.run({"id": FOOD_ID, "confirmed": True})
        after = self.entries()
        self.assertEqual((40, 80), (after[wrapped]["kcal"], after[single]["kcal"]))
        component = after[wrapped]["nutrition_basis"]["components"][0]
        self.assertEqual(
            40, component["nutrition_basis"]["ingredients"][0]["per_100"]["kcal"]
        )
        self.assertEqual(40, component["kcal"])
        self.assertEqual(
            40, after[single]["nutrition_basis"]["food"]["per_100"]["kcal"]
        )
        self.assertEqual(0, self.reprice.preview(FOOD_ID)["count"])

    def test_a_meal_counted_in_portions_is_left_when_the_product_moves_to_grams(
        self,
    ) -> None:
        shake = self.product("Shake", basis_amount=1, basis_unit="portion", kcal=200)
        meal = self.diary.log_product(shake["id"], 2, "portion", meal_date="2026-12-10")
        self.assertEqual(400, meal["kcal"])
        before = self.entries()
        # Now per 100 g, with a stored portion of 30 g: the meal's 2 portions are no 2 g.
        self.edit(
            shake,
            basis_amount=100,
            basis_unit="g",
            kcal=400,
            portion_amount=30,
            portion_unit="g",
        )
        self.assertEqual(0, self.reprice.preview(shake["id"])["count"])
        self.assertEqual({"ok": True, "count": 0, "change": None},
                         self.reprice.run({"id": shake["id"], "confirmed": True}))  # fmt: skip
        self.assertEqual(before, self.entries())

    def test_the_run_marks_exactly_the_changed_days_for_intervals(self) -> None:
        ids = self.build()
        self.client.puts.clear()
        self.reprice.run({"id": ids["skyr"]["id"], "confirmed": True})
        self.assertEqual(["2026-12-08", "2026-12-10"], sorted(self.client.puts))

    def test_one_undo_restores_every_meal_exactly(self) -> None:
        ids = self.build()
        before = self.entries()
        result = self.reprice.run({"id": ids["skyr"]["id"], "confirmed": True})
        self.assertEqual(
            {"id", "entity_type", "action", "after_hash"}, set(result["change"])
        )
        self.assertNotEqual(before, self.entries())
        self.client.puts.clear()
        self.undo([result["change"]])
        self.assertEqual(before, self.entries())
        self.assertEqual(["2026-12-08", "2026-12-10"], sorted(self.client.puts))
        # Undone once: the stored run is gone.
        with self.manager.reader() as db:
            run_id = db.execute(
                "SELECT entity_id FROM change_history WHERE id = ?",
                (result["change"]["id"],),
            ).fetchone()["entity_id"]
            self.assertEqual((None, None), self.reprice.current(db, run_id))

    def test_an_undo_stops_when_a_meal_was_edited_since(self) -> None:
        ids = self.build()
        result = self.reprice.run({"id": ids["skyr"]["id"], "confirmed": True})
        self.diary.correct_meal(ids["single"], {"description": "Anders"})
        repriced = self.entries()
        with self.assertRaises(AppError) as raised:
            self.undo([result["change"]])
        self.assertEqual(409, raised.exception.status)
        self.assertEqual(repriced, self.entries())

    def templates(self) -> list[dict[str, Any]]:
        return self.library.list_templates()

    def build_saturated(self) -> dict[str, Any]:
        """Skyr logged before its saturated fat was known, in a single meal, a
        composite meal and a saved meal; meals that must stay as they are."""
        skyr = self.product("Skyr", fat_g=0.4)
        hafer = self.product("Haferflocken", kcal=370, carbs_g=60, fat_g=7)
        single = self.diary.log_product(skyr["id"], 150, "g", meal_date="2026-12-10")
        bowl = {
            "meal_type": "breakfast", "description": "Bowl",
            "components": [
                {"kind": "local_product", "product_id": skyr["id"], "amount": 200, "unit": "g"},
                {"kind": "local_product", "product_id": hafer["id"], "amount": 50, "unit": "g"},
            ],
        }  # fmt: skip
        composite = self.diary.log_meal({**bowl, "meal_date": "2026-12-08"})
        self.library.save_template({**bowl, "name": "Bowl"})
        self.edit(skyr, fat_g=0.5)
        # Logged on the fat of 0.5 g: another product state than the product's then.
        other = self.diary.log_product(skyr["id"], 100, "g", meal_date="2026-12-11")
        self.edit(skyr, fat_g=0.4, saturated_fat_g=0.3)
        return {"skyr": skyr, "single": single["id"], "composite": composite["id"],
                "other": other["id"], "hafer": hafer}  # fmt: skip

    def saturated(self, entry_id: str) -> float | None:
        return basis_value(
            self.diary.get_meal(entry_id)["nutrition_basis"], "saturated_fat_g"
        )

    def test_a_fill_gives_saturated_fat_only_to_the_same_product_state(self) -> None:
        ids = self.build_saturated()
        before = self.entries()
        result = self.reprice.fill_saturated_fat(ids["skyr"]["id"])
        self.assertEqual(
            {ids["single"], ids["composite"]}, set(result["saturated_entries"])
        )
        after = self.entries()
        # 0.3 g per 100 g, counted for 150 g; in the Bowl Haferflocken stays unknown.
        single = after[ids["single"]]["nutrition_basis"]
        self.assertEqual(
            (0.3, 150), (single["product"]["saturated_fat_g"], single["amount"])
        )
        self.assertEqual(0.5, self.saturated(ids["single"]))
        components = after[ids["composite"]]["nutrition_basis"]["components"]
        self.assertEqual(
            [0.3, None],
            [c["nutrition_basis"]["product"]["saturated_fat_g"] for c in components],
        )

        def kept(entry: dict[str, Any]) -> dict[str, Any]:
            return {
                k: v
                for k, v in entry.items()
                if k not in {"nutrition_basis", "updated_at"}
            }

        # kcal, macros and every other value stay; only the empty place filled.
        for key in ("single", "composite"):
            self.assertEqual(kept(before[ids[key]]), kept(after[ids[key]]))
        # Logged on another fat: its saturated fat stays unknown.
        self.assertEqual(before[ids["other"]], after[ids["other"]])
        self.assertIsNone(self.saturated(ids["other"]))
        # The saved meal holds the same snapshot and fills too; a log of it then counts.
        (template,) = self.templates()
        self.assertEqual(
            0.3,
            template["nutrition_basis"]["components"][0]["nutrition_basis"]["product"][
                "saturated_fat_g"
            ],
        )
        self.assertEqual(
            {"saturated_entries": [], "saturated_change": None},
            self.reprice.fill_saturated_fat(ids["skyr"]["id"]),
        )
        self.assertEqual([], self.client.puts)

    def test_a_fill_keeps_a_known_value_and_a_meal_without_fat(self) -> None:
        skyr = self.product("Skyr", fat_g=0)
        quark = self.product("Quark", fat_g=0.2, saturated_fat_g=0.1)
        lean = self.diary.log_product(skyr["id"], 100, "g", meal_date="2026-12-10")
        known = self.diary.log_product(quark["id"], 100, "g", meal_date="2026-12-10")
        self.edit(skyr, saturated_fat_g=0)
        self.edit(quark, saturated_fat_g=0.15)
        before = self.entries()
        for product in (skyr, quark):
            self.assertEqual(
                [], self.reprice.fill_saturated_fat(product["id"])["saturated_entries"]
            )
        self.assertEqual(before, self.entries())
        self.assertEqual(
            (0.0, 0.1), (self.saturated(lean["id"]), self.saturated(known["id"]))
        )

    def test_a_fill_reaches_database_meals_and_the_food_of_an_own_ean(self) -> None:
        drink = self.diary.log_meal({
            "meal_date": "2026-12-10", "meal_type": "snack", "description": "Drink",
            "food_ingredients": [{"food_id": FOOD_ID, "amount": 200, "unit": "g"},
                                 {"food_id": OTHER_FOOD["id"], "amount": 100, "unit": "g"}],
        })  # fmt: skip
        own = self.product(
            "Haferdrink eigen", barcode="4000000000017",
            kcal=50, carbs_g=11, protein_g=0.3, fat_g=0.1,
        )  # fmt: skip
        with self.manager.unit_of_work() as db:
            stored = FoodDatabaseEntryRepository().get(db, FOOD_ID)
            assert stored is not None
            FoodDatabaseEntryRepository().upsert(
                db,
                {**stored, "per_100": {**stored["per_100"], "saturated_fat_g": 0.05}},
                "2026-12-12",
            )
        # The own product's refresh re-checked the stored food of its EAN.
        result = self.reprice.fill_saturated_fat(own["id"])
        self.assertEqual([drink["id"]], result["saturated_entries"])
        ingredients = self.entries()[drink["id"]]["nutrition_basis"]["ingredients"]
        self.assertEqual(
            [0.05, None],
            [item["per_100"].get("saturated_fat_g") for item in ingredients],
        )
        self.assertEqual(200, self.entries()[drink["id"]]["kcal"])

    def test_one_undo_takes_a_fill_back_from_meals_and_saved_meals(self) -> None:
        ids = self.build_saturated()
        before, templates = self.entries(), self.templates()
        change = self.reprice.fill_saturated_fat(ids["skyr"]["id"])["saturated_change"]
        self.assertNotEqual(templates, self.templates())
        self.undo([change])
        self.assertEqual(
            {key: {k: v for k, v in entry.items() if k != "updated_at"}
             for key, entry in before.items()},
            {key: {k: v for k, v in entry.items() if k != "updated_at"}
             for key, entry in self.entries().items()},
        )  # fmt: skip
        self.assertEqual(templates, self.templates())
        # A fill changes no total Intervals.icu receives, nor does its undo.
        self.assertEqual([], self.client.puts)

    def test_fills_of_two_products_in_one_meal_are_undone_each_on_its_own(
        self,
    ) -> None:
        ids = self.build_saturated()
        hafer = ids["hafer"]
        self.edit(hafer, saturated_fat_g=1.2)
        skyr = self.reprice.fill_saturated_fat(ids["skyr"]["id"])
        oats = self.reprice.fill_saturated_fat(hafer["id"])
        # The Bowl counts in both fills; a run names each meal once.
        self.assertEqual([ids["composite"]], oats["saturated_entries"])
        (template,) = self.templates()
        # A later edit of the saved meal stays through the undo.
        self.library.save_template({"id": template["id"], "description": "Anders"})
        self.undo([skyr["saturated_change"]])  # the older fill, undone first

        def bowl(parts: list[dict[str, Any]]) -> list[float | None]:
            return [p["nutrition_basis"]["product"]["saturated_fat_g"] for p in parts]

        meal = self.entries()[ids["composite"]]["nutrition_basis"]["components"]
        self.assertEqual([None, 1.2], bowl(meal))
        (template,) = self.templates()
        self.assertEqual([None, 1.2], bowl(template["nutrition_basis"]["components"]))
        self.assertEqual("Anders", template["description"])
        self.undo([oats["saturated_change"]])
        meal = self.entries()[ids["composite"]]["nutrition_basis"]["components"]
        self.assertEqual([None, None], bowl(meal))

    def test_an_undo_of_a_fill_never_empties_a_component_moved_into_its_place(
        self,
    ) -> None:
        skyr = self.product("Skyr", fat_g=0.4)
        quark = self.product("Quark", fat_g=0.4, saturated_fat_g=0.3)
        bowl = self.diary.log_meal({
            "meal_date": "2026-12-10", "meal_type": "breakfast", "description": "Bowl",
            "components": [
                {"kind": "local_product", "product_id": skyr["id"], "amount": 100, "unit": "g"},
                {"kind": "local_product", "product_id": quark["id"], "amount": 100, "unit": "g"},
            ],
        })  # fmt: skip
        self.edit(skyr, saturated_fat_g=0.3)
        change = self.reprice.fill_saturated_fat(skyr["id"])["saturated_change"]
        # Skyr leaves the meal: Quark, with the same value, moves to its place.
        entry = self.diary.get_meal(bowl["id"])
        basis = entry["nutrition_basis"]
        with self.manager.unit_of_work() as db:
            NutritionRepository(NOW.isoformat).update(
                db,
                bowl["id"],
                {
                    **entry,
                    "nutrition_basis": {**basis, "components": basis["components"][1:]},
                },
            )
        with self.assertRaises(AppError) as raised:
            self.undo([change])
        self.assertEqual(409, raised.exception.status)
        (part,) = self.diary.get_meal(bowl["id"])["nutrition_basis"]["components"]
        self.assertEqual(0.3, part["nutrition_basis"]["product"]["saturated_fat_g"])

    def test_a_fill_too_large_for_the_history_writes_nothing(self) -> None:
        ids = self.build_saturated()
        before, templates = self.entries(), self.templates()
        too_large = AppError(400, "x", reason="change_history_limit")
        with patch.object(self.reprice, "_record", side_effect=too_large):
            self.assertEqual(
                {"saturated_entries": [], "saturated_change": None},
                self.reprice.fill_saturated_fat(ids["skyr"]["id"]),
            )
        self.assertEqual((before, templates), (self.entries(), self.templates()))

    def test_an_undo_of_a_fill_stops_when_a_filled_value_changed_since(self) -> None:
        ids = self.build_saturated()
        change = self.reprice.fill_saturated_fat(ids["skyr"]["id"])["saturated_change"]
        # The athlete corrects Skyr's saturated fat and the past meals with it.
        self.edit(ids["skyr"], saturated_fat_g=0.2)
        self.reprice.run({"id": ids["skyr"]["id"], "confirmed": True})
        corrected = self.entries()
        with self.assertRaises(AppError) as raised:
            self.undo([change])
        self.assertEqual(409, raised.exception.status)
        self.assertEqual(corrected, self.entries())

    def undo(self, changes: list[dict[str, str]]) -> None:
        records = {"nutrition_product_reprice": self.reprice}
        service = HistoryUndoService(
            self.manager,
            ChangeHistoryService(self.manager, None, record_services=records),
            None,
            record_services=records,
            profile_mutation_coordinator=threading.RLock(),
        )
        with self.manager.unit_of_work() as db:
            service.apply_many(db, changes)


if __name__ == "__main__":
    unittest.main()
