"""The frequent meals and their one-tap relog (#4915)."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from typing import Any

from nutrition_service_support import build_nutrition_services
from support import temp_database

from backend import change_history
from backend.db.repositories import NutritionRepository
from backend.errors import AppError
from backend.nutrition.frequent_meals import FrequentMealsService

NOW = datetime(2026, 9, 24, 8, 30, tzinfo=UTC)


class FrequentMealsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, schema=True)
        self.diary, self.library = build_nutrition_services(
            self.manager, lambda: NOW.isoformat(), lambda: NOW
        )
        self.changed: list[list[str]] = []

        def changed(_db: Any, days: Any) -> str:
            self.changed.append(list(days))
            return "sent"

        self.frequent = FrequentMealsService(
            self.manager,
            NutritionRepository(lambda: NOW.isoformat()),
            lambda: NOW,
            changed,
        )

    def log(
        self, day: str, description: str, kcal: int, **fields: Any
    ) -> dict[str, Any]:
        return self.diary.log_meal(
            {
                "meal_date": day,
                "meal_type": fields.pop("meal_type", "breakfast"),
                "description": description,
                "kcal": kcal,
                **fields,
            }
        )

    def test_frequent_first_then_newest_for_the_asked_type_only(self) -> None:
        for day in ("2026-09-20", "2026-09-21", "2026-09-22"):
            self.log(day, "Haferflocken", 400)
        self.log("2026-09-23", "Brot mit Käse", 380)
        self.log("2026-09-19", "Müsli", 460)
        self.log("2026-09-18", "Skyr", 120)
        self.log("2026-09-22", "Pasta", 700, meal_type="lunch")
        found = self.frequent.read("breakfast")
        self.assertEqual(found["meal_type"], "breakfast")
        self.assertEqual(
            [(item["description"], item["count"]) for item in found["frequent"]],
            [("Haferflocken", 3), ("Brot mit Käse", 1), ("Müsli", 1)],
        )
        self.assertEqual(
            self.frequent.read("lunch")["frequent"][0]["description"], "Pasta"
        )

    def test_the_same_name_with_other_values_is_another_meal_and_old_days_do_not_count(
        self,
    ) -> None:
        self.log("2026-09-22", "haferflocken ", 400)
        self.log("2026-09-23", "Haferflocken", 400)
        self.log("2026-09-23", "Haferflocken", 450)
        self.log("2026-06-01", "Alt", 300)
        found = self.frequent.read("breakfast")["frequent"]
        self.assertEqual(
            [(item["kcal"], item["count"]) for item in found], [(400, 2), (450, 1)]
        )

    def test_previous_counts_the_day_before_the_asked_day(self) -> None:
        self.log("2026-09-23", "Haferflocken", 400)
        self.log("2026-09-23", "Banane", 90)
        self.assertEqual(
            self.frequent.read("breakfast")["previous"],
            {"date": "2026-09-23", "count": 2},
        )
        self.assertEqual(
            self.frequent.read("breakfast", "2026-09-22")["previous"],
            {"date": "2026-09-21", "count": 0},
        )

    def test_a_draft_meal_is_neither_ranked_counted_nor_copied(self) -> None:
        # #4932: a draft counts nowhere until it is eaten.
        self.log("2026-09-23", "Haferflocken", 400)
        self.log("2026-09-24", "Plan", 500, planned=True)
        self.log("2026-09-25", "Plan", 500, planned=True)
        found = self.frequent.read("breakfast")
        self.assertEqual(
            [i["description"] for i in found["frequent"]], ["Haferflocken"]
        )
        self.assertEqual(found["previous"], {"date": "2026-09-23", "count": 1})
        # Tomorrow's "previous" is today, which holds only a draft.
        self.assertEqual(
            self.frequent.read("breakfast", "2026-09-25")["previous"],
            {"date": "2026-09-24", "count": 0},
        )
        with self.assertRaises(AppError):
            self.frequent.relog({"meal_type": "breakfast", "from_date": "2026-09-24"})
        copied = self.frequent.relog(
            {"meal_type": "breakfast", "from_date": "2026-09-23"}
        )
        self.assertEqual(
            [e["description"] for e in copied["entries"]], ["Haferflocken"]
        )
        self.assertFalse(copied["entries"][0]["planned"])

    def test_a_bad_type_or_date_is_refused(self) -> None:
        with self.assertRaises(AppError):
            self.frequent.read("brunch")
        with self.assertRaises(AppError):
            self.frequent.read("breakfast", "gestern")

    def test_a_relog_copies_the_stored_entry_with_basis_and_flag_onto_today(
        self,
    ) -> None:
        product = self.library.product_catalog.save_product(
            {
                "name": "Skyr",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 60,
                "carbs_g": 4,
                "protein_g": 11,
                "fat_g": 0.2,
            }
        )
        source = self.diary.log_product(product["id"], 250, "g")
        self.diary.correct_meal(source["id"], {"estimate_uncertain": True})
        with change_history.collect_changes() as changes:
            result = self.frequent.relog({"id": source["id"], "meal_type": "snack"})
        (copy,) = result["entries"]
        self.assertNotEqual(copy["id"], source["id"])
        self.assertEqual(copy["meal_date"], "2026-09-24")
        self.assertEqual(copy["meal_type"], "snack")
        self.assertEqual(
            (
                copy["description"],
                copy["kcal"],
                copy["carbs_g"],
                copy["protein_g"],
                copy["fat_g"],
            ),
            (
                source["description"],
                source["kcal"],
                source["carbs_g"],
                source["protein_g"],
                source["fat_g"],
            ),
        )
        self.assertEqual(
            copy["nutrition_basis"],
            self.diary.get_meal(source["id"])["nutrition_basis"],
        )
        self.assertTrue(copy["estimate_uncertain"])
        self.assertEqual([item["entity_type"] for item in changes], ["nutrition_entry"])
        self.assertEqual(self.changed, [["2026-09-24"]])
        self.assertEqual(result["remote"], "sent")

    def test_a_day_of_one_type_is_copied_in_order_in_one_call(self) -> None:
        self.log("2026-09-23", "Haferflocken", 400, meal_time="07:30")
        self.log("2026-09-23", "Banane", 90, meal_time="08:00")
        self.log("2026-09-23", "Pasta", 700, meal_type="lunch")
        with change_history.collect_changes() as changes:
            result = self.frequent.relog(
                {"from_date": "2026-09-23", "meal_type": "breakfast"}
            )
        self.assertEqual(
            [item["description"] for item in result["entries"]],
            ["Haferflocken", "Banane"],
        )
        self.assertEqual(
            {item["meal_date"] for item in result["entries"]}, {"2026-09-24"}
        )
        self.assertEqual(len(changes), 2)
        self.assertEqual(self.changed, [["2026-09-24"]])

    def test_a_relog_names_its_refusals(self) -> None:
        for payload, status in (
            ({"id": "nope"}, 404),
            ({"from_date": "2026-09-01", "meal_type": "breakfast"}, 404),
            ({"from_date": "2026-09-23"}, 400),
            ({"id": "x", "meal_date": "morgen"}, 400),
            ("text", 400),
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.frequent.relog(payload)
            self.assertEqual(raised.exception.status, status)


if __name__ == "__main__":
    unittest.main()
