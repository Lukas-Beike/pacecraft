from __future__ import annotations

import threading
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock, patch

from nutrition_service_support import build_nutrition_services
from support import temp_database

from backend import change_history
from backend.athlete.clock import AthleteLocalClock
from backend.db.repositories import KeyValueRepository, NutritionRepository
from backend.errors import AppError
from backend.nutrition import (
    meal_type_from_hour,
    normalize_nutrition_entry,
    validate_iso_date,
)
from backend.nutrition.meal_plan import plan_counters


class NutritionModelTests(unittest.TestCase):
    def test_meal_type_from_hour(self) -> None:
        self.assertEqual(meal_type_from_hour(7), "breakfast")
        self.assertEqual(meal_type_from_hour(12), "lunch")
        self.assertEqual(meal_type_from_hour(15), "snack")
        self.assertEqual(meal_type_from_hour(19), "dinner")
        self.assertEqual(meal_type_from_hour(23), "snack")

    def test_validate_iso_date(self) -> None:
        self.assertEqual(validate_iso_date("2026-09-24"), "2026-09-24")
        with self.assertRaises(AppError):
            validate_iso_date("invalid-date")
        with self.assertRaises(AppError):
            validate_iso_date("2026-02-30")

    def test_normalize_valid_entry(self) -> None:
        fixed_dt = datetime(2026, 9, 24, 12, 30, tzinfo=UTC)
        payload = {
            "description": "  Haferflocken mit Beeren  ",
            "kcal": 450,
            "carbs_g": 65.5,
            "protein_g": 15.0,
            "fat_g": 8.2,
            "meal_type": "breakfast",
            "meal_date": "2026-09-24",
            "source": "photo",
        }
        entry = normalize_nutrition_entry(payload, local_now_factory=lambda: fixed_dt)
        self.assertEqual(entry["description"], "Haferflocken mit Beeren")
        self.assertEqual(entry["kcal"], 450)
        self.assertEqual(entry["carbs_g"], 65.5)
        self.assertEqual(entry["protein_g"], 15.0)
        self.assertEqual(entry["fat_g"], 8.2)
        self.assertEqual(entry["meal_type"], "breakfast")
        self.assertEqual(entry["meal_date"], "2026-09-24")
        self.assertEqual(entry["source"], "photo")

    def test_meal_time_overrides_service_clock_default(self) -> None:
        entry = normalize_nutrition_entry(
            {
                "meal_date": "2026-09-24",
                "meal_time": "07:15",
                "description": "Oats",
                "kcal": 350,
            },
            local_now_factory=lambda: datetime(2026, 9, 24, 18, 30, tzinfo=UTC),
        )
        self.assertEqual(entry["logged_at"], "2026-09-24T07:15")
        self.assertEqual(entry["meal_type"], "breakfast")

    def test_normalize_defaults_and_clamps(self) -> None:
        fixed_dt = datetime(2026, 9, 24, 13, 15, tzinfo=UTC)
        payload = {
            "description": "x" * 600,
            "kcal": 99999,
            "carbs_g": 5000.0,
            "protein_g": -10,
        }
        entry = normalize_nutrition_entry(
            payload, local_now_factory=lambda: fixed_dt, clamp_out_of_bounds=True
        )
        self.assertEqual(len(entry["description"]), 500)
        self.assertEqual(entry["kcal"], 10000)
        self.assertEqual(entry["carbs_g"], 1000.0)
        self.assertEqual(entry["protein_g"], 0.0)
        self.assertIsNone(entry["fat_g"])
        self.assertEqual(entry["meal_type"], "lunch")
        self.assertEqual(entry["meal_date"], "2026-09-24")

    def test_normalize_invalid_meal_type(self) -> None:
        with self.assertRaises(AppError) as cm:
            normalize_nutrition_entry(
                {"description": "Test", "kcal": 100, "meal_type": "brunch"}
            )
        self.assertEqual(cm.exception.status, 400)

    def test_zero_values_are_preserved_and_client_cannot_claim_sync_state(self) -> None:
        entry = normalize_nutrition_entry(
            {
                "meal_date": "2026-09-24",
                "description": "Plain tea",
                "kcal": 0,
                "carbs_g": 0,
                "protein_g": 0,
                "fat_g": 0,
                "sync_state": "synced",
            }
        )
        self.assertEqual(entry["kcal"], 0)
        self.assertEqual(
            (entry["carbs_g"], entry["protein_g"], entry["fat_g"]), (0, 0, 0)
        )
        self.assertEqual(entry["sync_state"], "local")

    def test_grouped_thousands_text_is_rejected_instead_of_read_as_a_decimal(
        self,
    ) -> None:
        for field, value in (
            ("kcal", "1,200"),
            ("kcal", "1.200"),
            ("kcal", " 2.500 "),
            ("calories", "1,200"),
            ("carbs_g", "1,200"),
            ("protein", "12,345"),
        ):
            payload = {"meal_date": "2026-09-24", "description": "Pasta", field: value}
            if field not in {"kcal", "calories"}:
                payload["kcal"] = "100"
            with self.subTest(field=field, value=value):
                with self.assertRaises(AppError) as raised:
                    normalize_nutrition_entry(payload)
                self.assertEqual(raised.exception.status, 400)

    def test_decimal_text_and_json_numbers_keep_their_values(self) -> None:
        entry = normalize_nutrition_entry(
            {
                "meal_date": "2026-09-24",
                "description": "Pasta",
                "kcal": "80,4",
                "carbs_g": "1.200",
                "protein_g": "0,500",
                "fat_g": "12.5",
            }
        )
        self.assertEqual(entry["kcal"], 80)
        self.assertEqual(
            (entry["carbs_g"], entry["protein_g"], entry["fat_g"]), (1.2, 0.5, 12.5)
        )
        for kcal, expected in ((1200, 1200), (1.234, 1), ("1200", 1200)):
            with self.subTest(kcal=kcal):
                entry = normalize_nutrition_entry(
                    {"meal_date": "2026-09-24", "description": "Pasta", "kcal": kcal}
                )
                self.assertEqual(entry["kcal"], expected)


class NutritionRepositoryAndServiceTests(unittest.TestCase):
    def test_missing_database_macros_do_not_fall_back_to_supplied_aliases(self):
        calculation = {
            "kcal": 100,
            "carbs_g": None,
            "protein_g": None,
            "fat_g": None,
            "nutrition_basis": {"kind": "database", "ingredients": []},
        }
        payload = {
            "description": "Incomplete product label",
            "name": "Product",
            "food_ingredients": [
                {"food_id": "off:12345678", "amount": 100, "unit": "g"}
            ],
            "carbs": 99,
            "protein": 99,
            "fat": 99,
        }
        with patch.object(
            self.library.food_database, "calculate", return_value=calculation
        ):
            entry = self.service.log_meal(payload)
            template = self.library.save_template(payload)
        for result in (entry, template, self.service.get_meal(entry["id"])):
            self.assertEqual(result["kcal"], 100)
            for nutrient in ("carbs_g", "protein_g", "fat_g"):
                self.assertIsNone(result[nutrient])

    def test_database_component_resolution_happens_before_the_writer(self):
        component = {
            "kind": "database",
            "food_id": "bls:C133000",
            "amount": 10,
            "unit": "g",
        }
        original_resolve = self.library.food_database.resolve
        calls = []

        def resolve_outside_writer(food_id):
            self.assertTrue(self._foreign_writer_proceeds())
            calls.append(food_id)
            return original_resolve(food_id)

        with patch.object(
            self.library.food_database, "resolve", side_effect=resolve_outside_writer
        ):
            self.library.product_catalog.calculate_components([component])

        self.assertEqual(calls, ["bls:C133000"])

    def _foreign_writer_proceeds(self) -> bool:
        """Whether another thread gets the writer right now."""
        outcome = []

        def other_writer():
            try:
                with self.manager.unit_of_work(timeout=0):
                    outcome.append(True)
            except Exception:  # noqa: BLE001 - a busy writer is the failure
                outcome.append(False)

        worker = threading.Thread(target=other_writer)
        worker.start()
        worker.join(timeout=10)
        return outcome == [True]

    def test_slow_food_lookup_holds_no_writer_on_update_and_save(self):
        ingredients = [{"food_id": "bls:C133000", "amount": 50, "unit": "g"}]
        entry = self.service.log_meal({"description": "Oats", "kcal": 100})
        original = self.library.food_database.calculate
        during_lookup = []

        def slow_provider_lookup(items):
            during_lookup.append(self._foreign_writer_proceeds())
            return original(items)

        with patch.object(
            self.library.food_database, "calculate", side_effect=slow_provider_lookup
        ):
            updated = self.service.update_meal(
                entry["id"], {"food_ingredients": ingredients}
            )
            template = self.library.save_template(
                {"name": "Oats", "description": "Oats", "food_ingredients": ingredients}
            )

        self.assertEqual(during_lookup, [True, True])
        self.assertEqual(updated["kcal"], 174)
        self.assertEqual(template["kcal"], 174)
        self.assertEqual(updated["nutrition_basis"]["ingredients"][0]["amount"], 50)
        self.assertEqual(
            self.service.get_meal(entry["id"])["nutrition_basis"],
            updated["nutrition_basis"],
        )

    def test_database_values_override_model_values_and_provenance_survives_corrections(
        self,
    ):
        payload = {
            "description": "50 g oats",
            "kcal": 999,
            "food_ingredients": [{"food_id": "bls:C133000", "amount": 50, "unit": "g"}],
            "source": "coach",
        }
        entry = self.service.log_meal(payload)
        self.assertEqual(entry["kcal"], 174)
        self.assertEqual(entry["nutrition_basis"]["ingredients"][0]["amount"], 50)
        updated = self.service.update_meal(entry["id"], {"description": "Renamed oats"})
        self.assertEqual(updated["description"], "Renamed oats")
        self.assertEqual(updated["nutrition_basis"], entry["nutrition_basis"])
        self.assertEqual(
            self.service.get_today_summary()["entries"][0]["nutrition_basis"],
            entry["nutrition_basis"],
        )
        changed = self.service.correct_meal(entry["id"], {"meal_time": "09:00"})
        self.assertEqual(changed["nutrition_basis"], entry["nutrition_basis"])
        changed = self.service.correct_meal(entry["id"], {"kcal": 200})
        self.assertEqual(changed["nutrition_basis"]["kind"], "manual_correction")
        changed = self.service.correct_meal(
            entry["id"],
            {
                "food_ingredients": [
                    {"food_id": "bls:C133000", "amount": 100, "unit": "g"}
                ]
            },
        )
        self.assertEqual(changed["kcal"], 348)
        template = self.library.save_template({**payload, "name": "Oats"})
        logged = self.service.log_template(template["id"], 0.5)
        self.assertEqual(logged["kcal"], 87)
        self.assertTrue(logged["description"].startswith("Oats · 0,5 Portionen: "))
        self.assertTrue(
            self.service.log_template(template["id"], 1)["description"].startswith(
                "Oats · 1 Portion: "
            )
        )
        self.assertEqual(logged["nutrition_basis"]["ingredients"][0]["amount"], 25)
        self.assertEqual(self.service.log_template(template["id"], "0,5")["kcal"], 87)
        renamed = self.library.save_template(
            {
                "id": template["id"],
                "name": "Oats breakfast",
                "kcal": template["kcal"],
            }
        )
        self.assertEqual(renamed["nutrition_basis"], template["nutrition_basis"])
        packaged = self.library.save_template(
            {
                "id": template["id"],
                "kcal": template["kcal"],
                "packaging_label": True,
            }
        )
        self.assertEqual(packaged["nutrition_basis"]["kind"], "packaging_label")
        corrected = self.library.save_template({"id": template["id"], "kcal": 700})
        self.assertEqual(corrected["nutrition_basis"]["kind"], "estimate")
        self.assertEqual(
            self.service.get_meal(logged["id"])["nutrition_basis"],
            logged["nutrition_basis"],
        )
        calculation = self.library.food_database.calculate(payload["food_ingredients"])
        with self.assertRaises(AppError) as raised:
            self.library.save_template(
                {**payload, "name": "Stale preview"},
                expected_calculation={**calculation, "kcal": 999},
            )
        self.assertEqual(raised.exception.reason, "food_calculation_changed")
        self.assertEqual(len(self.library.list_templates()), 1)

    def test_failed_database_calculation_does_not_save_or_accept_forged_provenance(
        self,
    ):
        with self.assertRaises(AppError):
            self.service.log_meal(
                {
                    "description": "Unknown",
                    "kcal": 100,
                    "food_ingredients": [
                        {"food_id": "bls:missing", "amount": 100, "unit": "g"}
                    ],
                }
            )
        self.assertEqual(self.service.get_today_summary()["entry_count"], 0)
        entry = self.service.log_meal(
            {
                "description": "Estimate",
                "kcal": 100,
                "source": "coach",
                "nutrition_basis": {"kind": "database"},
            }
        )
        self.assertEqual(entry["nutrition_basis"]["kind"], "estimate")
        label_entry = self.service.log_meal(
            {
                "description": "Packaged snack",
                "kcal": 180,
                "source": "voice",
                "packaging_label": True,
            }
        )
        self.assertEqual(label_entry["nutrition_basis"]["kind"], "packaging_label")
        corrected = self.service.correct_meal(
            entry["id"], {"kcal": 110, "packaging_label": True}
        )
        self.assertEqual(corrected["nutrition_basis"]["kind"], "packaging_label")

    def setUp(self) -> None:
        self.manager = temp_database(self, "test_nutrition.db", schema=True)

        self.fixed_now = "2026-09-24T12:00:00+00:00"
        self.service, self.library = build_nutrition_services(
            self.manager,
            lambda: self.fixed_now,
            lambda: datetime(2026, 9, 24, 12, 0, tzinfo=UTC),
        )

    def test_templates_are_not_consumption_and_logs_are_immutable_snapshots(
        self,
    ) -> None:
        template = self.library.save_template(
            {
                "name": "Breakfast",
                "description": "80 g oats",
                "kcal": 400,
                "carbs_g": 60,
                "protein_g": 12,
                "fat_g": 8,
                "source": "coach",
            }
        )
        self.assertEqual(self.service.get_today_summary()["entry_count"], 0)
        entry = self.service.log_template(
            template["id"], 0.5, meal_date="2026-09-23", meal_time="08:15"
        )
        self.assertEqual(entry["kcal"], 200)
        self.assertEqual(entry["carbs_g"], 30)
        self.assertEqual(entry["logged_at"], "2026-09-23T08:15")
        updated = self.library.save_template({"id": template["id"], "kcal": 600})
        self.assertEqual(updated["name"], "Breakfast")
        self.assertEqual(updated["kcal"], 600)
        self.assertEqual(self.service.get_meal(entry["id"])["kcal"], 200)
        self.library.delete_template(template["id"])
        self.assertEqual(self.library.list_templates(), [])
        self.assertEqual(self.service.get_meal(entry["id"])["kcal"], 200)

    def test_logging_saved_meal_on_past_date_defaults_timestamp_to_that_date(
        self,
    ) -> None:
        template = self.library.save_template(
            {"name": "Snack", "description": "Fruit", "kcal": 120}
        )
        entry = self.service.log_template(template["id"], meal_date="2026-09-23")
        self.assertEqual(entry["meal_date"], "2026-09-23")
        self.assertEqual(entry["logged_at"], "2026-09-23T12:00:00")
        self.assertFalse(entry["logged_time_known"])
        dinner = self.service.log_template(
            template["id"], meal_date="2026-09-23", meal_type="dinner"
        )
        self.assertEqual(dinner["logged_at"], "2026-09-23T18:00:00")
        self.assertTrue(dinner["logged_time_known"])

    def test_template_without_meal_time_takes_type_default_and_keeps_meal_type(
        self,
    ) -> None:
        template = self.library.save_template(
            {
                "name": "Breakfast bowl",
                "description": "Oats and berries",
                "kcal": 350,
                "meal_type": "breakfast",
                "source": "coach",
            }
        )
        defaulted = self.service.log_template(template["id"], meal_date="2026-09-23")
        self.assertTrue(defaulted["logged_time_known"])
        self.assertEqual(defaulted["logged_at"], "2026-09-23T09:00:00")
        self.assertEqual(defaulted["meal_type"], "breakfast")
        self.assertEqual(
            self.service.get_meal(defaulted["id"])["logged_at"], "2026-09-23T09:00:00"
        )
        known = self.service.log_template(
            template["id"], meal_date="2026-09-23", meal_time="13:05"
        )
        self.assertTrue(known["logged_time_known"])
        self.assertEqual(known["logged_at"], "2026-09-23T13:05")
        self.assertEqual(known["meal_type"], "breakfast")
        self.assertTrue(self.service.get_meal(known["id"])["logged_time_known"])

    def test_meal_logged_after_athlete_local_midnight_uses_athlete_local_day(
        self,
    ) -> None:
        # 2026-10-09T22:30Z is 2026-10-10 00:30 in Europe/Berlin (CEST).
        instant = datetime(2026, 10, 9, 22, 30, tzinfo=UTC)

        class Profile:
            def get(self) -> dict[str, str]:
                return {"timezone": "Europe/Berlin"}

        clock = AthleteLocalClock(Profile(), now=lambda tz: instant.astimezone(tz))
        service, library = build_nutrition_services(
            self.manager,
            lambda: instant.isoformat(),
            clock.now,
        )
        template = library.save_template(
            {"name": "Oats", "description": "80 g oats", "kcal": 400}
        )

        entry = service.log_template(template["id"], 0.5)

        self.assertEqual(clock.now().date().isoformat(), "2026-10-10")
        self.assertEqual(entry["meal_date"], "2026-10-10")
        summary = service.sync_status.get_day_summary(clock.now().date().isoformat())
        self.assertEqual(summary["entry_count"], 1)
        self.assertEqual(summary["entries"][0]["id"], entry["id"])
        self.assertEqual(
            service.sync_status.get_day_summary("2026-10-09")["entry_count"], 0
        )

    def test_template_meal_type_defaults_from_consumption_time_and_keeps_explicit_type(
        self,
    ) -> None:
        inferred = self.library.save_template(
            {
                "name": "Time inferred",
                "description": "Food",
                "kcal": 100,
                "source": "coach",
            }
        )
        inferred_entry = self.service.log_template(inferred["id"], meal_time="19:10")
        self.assertEqual(inferred_entry["meal_type"], "dinner")
        self.assertEqual(inferred_entry["source"], "coach")

        explicit = self.library.save_template(
            {
                "name": "Explicit breakfast",
                "description": "Food",
                "kcal": 100,
                "meal_type": "breakfast",
                "source": "coach",
            }
        )
        explicit_entry = self.service.log_template(explicit["id"], meal_time="19:10")
        self.assertEqual(explicit_entry["meal_type"], "breakfast")
        self.assertEqual(explicit_entry["source"], "coach")

    def test_batch_meal_is_logged_by_cooked_weight_or_share_of_the_pot(self) -> None:
        pot = {
            "name": "Chili pot",
            "description": "Raw ingredients of the whole pot",
            "kcal": 3330,
            "carbs_g": 259,
            "protein_g": 222,
            "fat_g": 148,
            "cooked_weight_g": 1850,
        }
        template = self.library.save_template(pot)
        self.assertEqual(template["cooked_weight_g"], 1850)
        entry = self.service.log_template(template["id"], cooked_g=350)
        # Worked example: 350 / 1850 of the pot.
        self.assertAlmostEqual(entry["kcal"], 630, places=6)
        self.assertAlmostEqual(entry["carbs_g"], 49.0, places=6)
        self.assertAlmostEqual(entry["protein_g"], 42.0, places=6)
        self.assertAlmostEqual(entry["fat_g"], 28.0, places=6)
        self.assertTrue(
            entry["description"].startswith("Chili pot · 350 g von 1850 g: ")
        )
        fraction = self.service.log_template(template["id"], cooked_g="350,5")
        self.assertIn("350,5 g von 1850 g", fraction["description"])
        quarter = self.service.log_template(template["id"], 0.25)
        self.assertEqual(quarter["kcal"], 832)  # 832.5, stored as whole kcal
        self.assertTrue(
            quarter["description"].startswith("Chili pot · 0,25 Portionen: ")
        )
        # The entry keeps its values when the pot or its weight changes later.
        self.library.save_template(
            {"id": template["id"], "kcal": 1000, "cooked_weight_g": 500}
        )
        self.assertAlmostEqual(
            self.service.get_meal(entry["id"])["kcal"], 630, places=6
        )
        self.assertIn(
            "350 g von 1850 g", self.service.get_meal(entry["id"])["description"]
        )

    def test_batch_meal_needs_an_amount_and_may_exceed_the_per_meal_caps(self) -> None:
        pot = {
            "name": "Rice pot",
            "description": "1.5 kg dry rice",
            "kcal": 12000,
            "carbs_g": 1200,
            "protein_g": 100,
            "fat_g": 20,
            "cooked_weight_g": 4000,
        }
        template = self.library.save_template(pot)
        self.assertEqual((template["kcal"], template["carbs_g"]), (12000, 1200))
        entry = self.service.log_template(template["id"], cooked_g=350)
        self.assertEqual(entry["kcal"], 1050)
        for arguments in ({}, {"portions": None, "cooked_g": None}):
            with self.subTest(arguments=arguments), self.assertRaises(AppError) as err:
                self.service.log_template(template["id"], **arguments)
            self.assertEqual(err.exception.status, 400)
            self.assertIn("Topf", err.exception.message)
        self.assertEqual(self.service.log_template(template["id"], 0.5)["kcal"], 6000)
        # A logged amount stays under the diary's caps; so does a plain meal.
        with self.assertRaises(AppError):
            self.service.log_template(template["id"], 1)
        for kcal, weight in ((50001, 4000), (12000, None)):
            with self.subTest(kcal=kcal, weight=weight), self.assertRaises(AppError):
                self.library.save_template(
                    {**pot, "name": "Other", "kcal": kcal, "cooked_weight_g": weight}
                )
        plain = self.library.save_template(
            {"name": "Plain", "description": "Plain", "kcal": 400}
        )
        self.assertEqual(self.service.log_template(plain["id"])["kcal"], 400)
        rice = {
            "kind": "manual",
            "name": "Rice",
            "amount": 1000,
            "unit": "g",
            "kcal": 8000,
            "carbs_g": 800,
            "protein_g": 60,
            "fat_g": 5,
        }
        components = {"description": "Two pots", "components": [rice, rice]}
        with self.assertRaises(AppError):
            self.library.save_template({"name": "Components", **components})
        built = self.library.save_template(
            {"name": "Components", **components, "cooked_weight_g": 3000}
        )
        self.assertEqual((built["kcal"], built["carbs_g"]), (16000, 1600))

    def test_batch_meal_refusals_and_cooked_weight_updates(self) -> None:
        batch = self.library.save_template(
            {"name": "Pot", "description": "Pot", "kcal": 400, "cooked_weight_g": 800}
        )
        plain = self.library.save_template(
            {"name": "Plain", "description": "Plain", "kcal": 400}
        )
        self.assertNotIn("cooked_weight_g", plain)
        refused = (
            (plain["id"], {"cooked_g": 100}),
            (batch["id"], {"cooked_g": 100, "portions": 1}),
            (batch["id"], {"cooked_g": 0}),
            (batch["id"], {"cooked_g": -5}),
            (batch["id"], {"cooked_g": float("nan")}),
            (batch["id"], {"cooked_g": "viel"}),
            (batch["id"], {"cooked_g": 16001}),
        )
        for template_id, arguments in refused:
            with self.subTest(arguments=arguments), self.assertRaises(AppError) as err:
                self.service.log_template(template_id, **arguments)
            self.assertEqual(err.exception.status, 400)
        self.assertEqual(
            self.service.log_template(batch["id"], cooked_g=16000)["kcal"], 8000
        )
        for weight in (0, -1, 50001, "viel", True, float("nan")):
            with (
                self.subTest(weight=weight),
                self.assertRaises(AppError) as err,
            ):
                self.library.save_template(
                    {"id": batch["id"], "cooked_weight_g": weight}
                )
            self.assertEqual(err.exception.status, 400)
        self.assertEqual(self.library.get_template(batch["id"])["cooked_weight_g"], 800)
        # An update without the field keeps it; null clears it.
        kept = self.library.save_template({"id": batch["id"], "kcal": 900})
        self.assertEqual(kept["cooked_weight_g"], 800)
        cleared = self.library.save_template(
            {"id": batch["id"], "cooked_weight_g": None}
        )
        self.assertNotIn("cooked_weight_g", cleared)
        with self.assertRaises(AppError):
            self.service.log_template(batch["id"], cooked_g=100)

    def test_template_validation_preserves_state(self) -> None:
        template = self.library.save_template(
            {"name": "Snack", "description": "Synthetic snack", "kcal": 500}
        )
        for amount in [0, -1, 21, float("nan"), float("inf"), "invalid"]:
            with self.subTest(amount=amount), self.assertRaises(AppError):
                self.service.log_template(template["id"], amount)
        with self.assertRaises(AppError):
            self.library.save_template(
                {"name": "snack", "description": "Other", "kcal": 100}
            )
        with self.assertRaises(AppError):
            self.library.save_template(
                {
                    "id": "missing",
                    "name": "Missing",
                    "description": "Other",
                    "kcal": 100,
                }
            )
        self.assertEqual(len(self.library.list_templates()), 1)
        self.assertEqual(self.service.get_today_summary()["entry_count"], 0)

    def test_log_and_get_meal(self) -> None:
        saved = self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "meal_type": "lunch",
                "description": "Pasta mit Pesto",
                "kcal": 650,
                "carbs_g": 85,
                "protein_g": 20,
                "fat_g": 25,
                "source": "manual",
            }
        )
        self.assertIsNotNone(saved["id"])
        self.assertEqual(saved["kcal"], 650)
        self.assertEqual(saved["meal_type"], "lunch")

        fetched = self.service.get_meal(saved["id"])
        self.assertEqual(fetched["id"], saved["id"])
        self.assertEqual(fetched["description"], "Pasta mit Pesto")

    def test_update_meal(self) -> None:
        saved = self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "meal_type": "lunch",
                "description": "Salat",
                "kcal": 200,
            }
        )
        updated = self.service.update_meal(
            saved["id"],
            {
                "meal_date": "2026-09-24",
                "meal_type": "lunch",
                "description": "Großer Salat mit Hähnchen",
                "kcal": 450,
                "protein_g": 35.0,
            },
        )
        self.assertEqual(updated["description"], "Großer Salat mit Hähnchen")
        self.assertEqual(updated["kcal"], 450)
        self.assertEqual(updated["protein_g"], 35.0)

    def test_log_meal_rejects_grouped_thousands_without_writing(self) -> None:
        with self.assertRaises(AppError) as raised:
            self.service.log_meal(
                {"meal_date": "2026-09-24", "description": "Pasta", "kcal": "1,200"}
            )
        self.assertEqual(raised.exception.status, 400)
        self.assertEqual(
            self.service.sync_status.get_day_summary("2026-09-24")["entry_count"], 0
        )

    def _logged_lunch(self) -> dict:
        return self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "logged_at": "2026-09-24T12:15:00",
                "description": "Lunch",
                "kcal": 500,
                "carbs_g": 60,
                "protein_g": 20,
                "fat_g": 10,
            }
        )

    def test_update_meal_applies_alias_fields_like_correct_meal(self) -> None:
        saved = self._logged_lunch()
        for changes, field, expected in (
            ({"calories": 600}, "kcal", 600),
            ({"carbohydrates": 70}, "carbs_g", 70),
            ({"carbs": 65}, "carbs_g", 65),
            ({"protein": 25}, "protein_g", 25),
            ({"fat": 12}, "fat_g", 12),
        ):
            with self.subTest(changes=changes):
                updated = self.service.update_meal(saved["id"], changes)
                self.assertEqual(updated[field], expected)

        moved = self.service.update_meal(
            saved["id"], {"date": "2026-09-25", "meal_time": "13:30"}
        )
        self.assertEqual(moved["meal_date"], "2026-09-25")
        self.assertEqual(moved["logged_at"], "2026-09-25T13:30")
        self.assertTrue(moved["logged_time_known"])

    def test_conflicting_alias_and_field_are_rejected_and_equal_values_accepted(
        self,
    ) -> None:
        saved = self._logged_lunch()
        for change in (self.service.update_meal, self.service.correct_meal):
            for changes in (
                {"kcal": 600, "calories": 700},
                {"meal_date": "2026-09-25", "date": "2026-09-26"},
            ):
                with self.subTest(change=change.__name__, changes=changes):
                    with self.assertRaises(AppError) as raised:
                        change(saved["id"], changes)
                    self.assertEqual(raised.exception.status, 400)
        stored = self.service.get_meal(saved["id"])
        self.assertEqual((stored["kcal"], stored["meal_date"]), (500, "2026-09-24"))

        updated = self.service.update_meal(saved["id"], {"kcal": 600, "calories": 600})
        self.assertEqual(updated["kcal"], 600)

    def test_correct_meal_preserves_omitted_fields_and_moves_the_day(
        self,
    ) -> None:
        saved = self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "logged_at": "2026-09-24T12:15:00",
                "meal_type": "lunch",
                "description": "Bowl",
                "kcal": 500,
                "carbs_g": 60,
                "protein_g": 20,
                "fat_g": 10,
                "source": "photo",
            }
        )
        corrected = self.service.correct_meal(
            saved["id"], {"kcal": 600, "meal_date": "2026-09-25"}
        )

        self.assertEqual(corrected["id"], saved["id"])
        self.assertEqual(corrected["kcal"], 600)
        self.assertEqual(corrected["meal_date"], "2026-09-25")
        self.assertEqual(corrected["logged_at"], "2026-09-25T12:15:00")
        self.assertEqual(corrected["description"], "Bowl")
        self.assertEqual(
            (corrected["carbs_g"], corrected["protein_g"], corrected["fat_g"]),
            (60, 20, 10),
        )
        self.assertEqual(corrected["source"], "photo")

    def test_correct_meal_rejects_empty_invalid_or_missing_target(self) -> None:
        saved = self.service.log_meal({"description": "Tea", "kcal": 5})
        for entry_id, changes in (
            (saved["id"], {}),
            (saved["id"], {"kcal": -1}),
            ("missing", {"kcal": 5}),
        ):
            with (
                self.subTest(entry_id=entry_id, changes=changes),
                self.assertRaises(AppError),
            ):
                self.service.correct_meal(entry_id, changes)

    def test_correct_meal_aliases_override_stored_canonical_fields(self) -> None:
        saved = self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "logged_at": "2026-09-24T12:15:00",
                "description": "Lunch",
                "kcal": 500,
                "carbs_g": 60,
            }
        )
        corrected = self.service.correct_meal(
            saved["id"],
            {
                "meal_time": "13:30",
                "calories": 600,
                "carbohydrates": 70,
            },
        )
        self.assertEqual(corrected["logged_at"], "2026-09-24T13:30")
        self.assertEqual(corrected["kcal"], 600)
        self.assertEqual(corrected["carbs_g"], 70)

    def test_delete_meal(self) -> None:
        saved = self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "meal_type": "snack",
                "description": "Apfel",
                "kcal": 80,
            }
        )
        result = self.service.delete_meal(saved["id"])
        self.assertEqual(result["status"], "ok")

        with self.assertRaises(AppError) as cm:
            self.service.get_meal(saved["id"])
        self.assertEqual(cm.exception.status, 404)

    def test_day_summary(self) -> None:
        self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "meal_type": "breakfast",
                "description": "Müsli",
                "kcal": 400,
                "carbs_g": 60,
                "protein_g": 15,
                "fat_g": 10,
            }
        )
        self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "meal_type": "lunch",
                "description": "Reis mit Tofu",
                "kcal": 600,
                "carbs_g": 80,
                "protein_g": 25,
                "fat_g": 15,
            }
        )
        summary = self.service.sync_status.get_day_summary("2026-09-24")
        self.assertEqual(summary["date"], "2026-09-24")
        self.assertEqual(summary["total_kcal"], 1000)
        self.assertEqual(summary["total_carbs_g"], 140.0)
        self.assertEqual(summary["total_protein_g"], 40.0)
        self.assertEqual(summary["total_fat_g"], 25.0)
        self.assertEqual(summary["entry_count"], 2)

    def test_draft_meals_count_nowhere_until_eaten_and_expire(self) -> None:
        # #4932: today is 2026-09-24. A draft is in no total, range, usage or
        # read of the energy model; taken over it counts at its planned time.
        product = self.library.product_catalog.save_product(
            {"name": "Skyr", "basis_amount": 100, "basis_unit": "g", "kcal": 60}
        )
        eaten = self.service.log_meal(
            {"meal_date": "2026-09-24", "description": "Müsli", "kcal": 400}
        )
        draft = self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "meal_type": "dinner",
                "product_id": product["id"],
                "amount": 200,
                "unit": "g",
                "planned": True,
            }
        )
        later = self.service.log_meal(
            {
                "meal_date": "2026-09-27",
                "description": "Pasta",
                "kcal": 700,
                "planned": True,
            }
        )
        summary = self.service.sync_status.get_day_summary("2026-09-24")
        self.assertEqual((400, 1), (summary["total_kcal"], summary["entry_count"]))
        days = self.service.get_range_summary("2026-09-24", "2026-09-27")
        self.assertEqual(
            {"2026-09-24": 400},
            {d["date"]: d["total_kcal"] for d in days if d["entry_count"]},
        )
        repository = NutritionRepository(lambda: self.fixed_now)
        with self.manager.reader() as db:
            # The reads of the energy model, Verlauf and the week review.
            listed = repository.list_by_range(db, "2026-09-01", "2026-09-30")
            self.assertEqual([eaten["id"]], [e["id"] for e in listed])
            self.assertEqual({}, repository.product_usage(db))
        self.assertEqual(
            [draft["id"]], [d["id"] for d in self.service.drafts("2026-09-24")]
        )
        self.assertEqual(120, self.service.drafts("2026-09-24")[0]["kcal"])
        # Only today to today + 7 (#4994); a later day's draft cannot be eaten yet.
        for day in ("2026-09-23", "2026-10-02"):
            with self.subTest(day=day), self.assertRaises(AppError) as raised:
                self.service.log_meal(
                    {"meal_date": day, "description": "X", "kcal": 1, "planned": True}
                )
            self.assertEqual("draft_out_of_range", raised.exception.reason)
        # Editing a draft's day keeps it inside the same range.
        for day in ("2026-09-23", "2026-10-02"):
            with self.subTest(edit=day), self.assertRaises(AppError) as raised:
                self.service.correct_meal(later["id"], {"meal_date": day})
            self.assertEqual("draft_out_of_range", raised.exception.reason)
        self.assertEqual(
            "2026-09-26",
            self.service.correct_meal(later["id"], {"meal_date": "2026-09-26"})[
                "meal_date"
            ],
        )
        later = self.service.get_meal(later["id"])
        with self.assertRaises(AppError) as raised:
            self.service.confirm_draft(later["id"])
        self.assertEqual("draft_in_future", raised.exception.reason)
        with self.assertRaises(AppError) as raised:
            self.service.confirm_draft(eaten["id"])
        self.assertEqual("not_a_draft", raised.exception.reason)
        confirmed = self.service.confirm_draft(draft["id"])
        # Eaten now (athlete): the planned dinner at 18:00 takes the tap's 12:00.
        self.assertEqual("2026-09-24T12:00", confirmed["logged_at"])
        self.assertTrue(confirmed["logged_time_known"])
        summary = self.service.sync_status.get_day_summary("2026-09-24")
        self.assertEqual((520, 2), (summary["total_kcal"], summary["entry_count"]))
        self.assertEqual([], self.service.drafts("2026-09-24"))
        with self.manager.reader() as db:
            self.assertEqual(
                {product["id"]: (1, "2026-09-24")}, repository.product_usage(db)
            )

    def test_a_saved_draft_keeps_its_target_inside_its_own_transaction(self) -> None:
        # #4994: each saved or edited draft is told inside its transaction, so a
        # refused or failed save keeps no target.
        state = KeyValueRepository(lambda: self.fixed_now)
        told: list[str] = []

        def keep(db: Any, draft: Any) -> None:
            told.append(draft["id"])
            state.set(db, "plan_targets", draft["id"])

        def stored() -> str | None:
            with self.manager.reader() as db:
                return state.get(db, "plan_targets")

        self.service._on_draft = keep
        self.service.log_meal(
            {"meal_date": "2026-09-24", "description": "Müsli", "kcal": 400}
        )
        self.assertEqual([], told)
        draft = self.service.log_meal(
            {
                "meal_date": "2026-09-25",
                "description": "Plan",
                "kcal": 500,
                "planned": True,
            }
        )
        self.service.correct_meal(draft["id"], {"kcal": 600})
        self.assertEqual([draft["id"], draft["id"]], told)
        with self.assertRaises(AppError):
            self.service.log_meal(
                {
                    "meal_date": "2026-10-02",
                    "description": "Plan",
                    "kcal": 1,
                    "planned": True,
                }
            )
        self.assertEqual(2, len(told))

        def broken(db: Any, draft: Any) -> None:
            state.set(db, "plan_targets", "lost")
            raise AppError(500, "Ziel nicht lesbar.")

        self.service._on_draft = broken
        with self.assertRaises(AppError):
            self.service.log_meal(
                {
                    "meal_date": "2026-09-26",
                    "description": "Plan",
                    "kcal": 1,
                    "planned": True,
                }
            )
        self.assertEqual([], self.service.drafts("2026-09-26"))
        self.assertEqual(draft["id"], stored())

    def test_draft_meals_of_past_days_expire_into_the_change_history(self) -> None:
        draft = self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "description": "Plan",
                "kcal": 500,
                "planned": True,
            }
        )
        kept = self.service.log_meal(
            {
                "meal_date": "2026-09-25",
                "description": "Plan",
                "kcal": 500,
                "planned": True,
            }
        )
        self.assertEqual(0, self.service.expire_drafts())
        # The next morning yesterday's draft is gone, and no past day shows one.
        self.service._local_now = lambda: datetime(2026, 9, 25, 7, 0, tzinfo=UTC)
        self.assertEqual([], self.service.drafts("2026-09-24"))
        self.assertEqual(1, self.service.expire_drafts())
        with self.assertRaises(AppError):
            self.service.get_meal(draft["id"])
        self.assertTrue(self.service.get_meal(kept["id"])["planned"])
        with self.manager.reader() as db:
            actions = [
                (row["entity_id"], row["action"])
                for row in db.execute(
                    "SELECT entity_id, action FROM change_history ORDER BY created_at"
                )
            ]
        self.assertIn((draft["id"], "delete"), actions)

    def test_plan_counters_follow_drafts_through_the_diary(self) -> None:
        # #5006: five drafts of one product and one of a saved meal end as
        # eaten, changed, removed, expired and open; each is counted once.
        skyr = self.library.product_catalog.save_product(
            {"name": "Skyr", "basis_amount": 100, "basis_unit": "g", "kcal": 60}
        )
        chili = self.library.save_template(
            {
                "name": "Chili",
                "description": "Topf",
                "kcal": 800,
                "carbs_g": 80,
                "protein_g": 40,
                "fat_g": 20,
                "source": "coach",
            }
        )
        # The history stamps wall time while this service's clock is fixed: the
        # stamps tick one second from the morning of the plan's day.
        wall = {"now": datetime(2026, 9, 24, 8, 0, tzinfo=UTC)}

        def tick(zone: Any = None) -> datetime:
            wall["now"] += timedelta(seconds=1)
            return wall["now"]

        stub = Mock(wraps=datetime)
        stub.now.side_effect = tick

        def plan(day: str = "2026-09-24") -> str:
            return str(
                self.service.log_meal(
                    {
                        "meal_date": day,
                        "meal_type": "dinner",
                        "product_id": skyr["id"],
                        "amount": 200,
                        "unit": "g",
                        "planned": True,
                    }
                )["id"]
            )

        with patch("backend.change_history.datetime", stub):
            self.service.confirm_draft(plan())
            edited = plan()
            self.service.correct_meal(edited, {"kcal": 150})
            self.service.confirm_draft(edited)
            self.service.delete_meal(plan())
            plan()
            plan("2026-09-26")
            self.service.log_template(
                chili["id"], 1, meal_date="2026-09-24", planned=True
            )
            # The next morning yesterday's drafts expire.
            wall["now"] = datetime(2026, 9, 25, 7, 0, tzinfo=UTC)
            self.service._local_now = lambda: wall["now"]
            self.assertEqual(2, self.service.expire_drafts())
        with self.manager.reader() as db:
            rows = change_history.entity_changes(db, "nutrition_entry", "2026-09-01")
        found = plan_counters(
            rows, self.library.list_templates(), datetime(2026, 9, 25, 12, tzinfo=UTC)
        )
        self.assertEqual(
            {
                ("product_id", skyr["id"]): {
                    "planned": 5,
                    "eaten": 1,
                    "changed": 1,
                    "removed": 1,
                    "expired": 1,
                },
                ("template_id", chili["id"]): {"planned": 1, "expired": 1},
            },
            {key: dict(row["all"]) for key, row in found.items()},
        )

    def test_range_summary_and_unsynced_dates(self) -> None:
        self.service.log_meal(
            {
                "meal_date": "2026-09-23",
                "meal_type": "dinner",
                "description": "Suppe",
                "kcal": 300,
            }
        )
        self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "meal_type": "lunch",
                "description": "Sandwich",
                "kcal": 500,
            }
        )
        summaries = self.service.get_range_summary("2026-09-22", "2026-09-25")
        self.assertEqual(len(summaries), 2)
        self.assertEqual(summaries[0]["date"], "2026-09-23")
        self.assertEqual(summaries[1]["date"], "2026-09-24")
        # A range spans at most 366 days, both ends included (#2137).
        self.assertEqual(
            len(self.service.get_range_summary("2025-09-24", "2026-09-24")), 2
        )
        with self.assertRaises(AppError) as raised:
            self.service.get_range_summary("2025-09-23", "2026-09-24")
        self.assertEqual(
            (raised.exception.status, raised.exception.reason),
            (400, "range_too_large"),
        )

    def test_context_returns_today_and_recent(self) -> None:
        self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "meal_type": "breakfast",
                "description": "Porridge",
                "kcal": 350,
            }
        )
        ctx = self.service.context()
        self.assertIn("today", ctx)
        self.assertEqual(ctx["today"]["total_kcal"], 350)
        self.assertIn("recent_entries", ctx)


if __name__ == "__main__":
    unittest.main()
