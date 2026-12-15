from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from nutrition_service_support import build_nutrition_services
from support import dispatch_route, temp_database

from backend.backup.database import DatabaseBackupConfig, DatabaseBackupService
from backend.errors import AppError
from backend.http_api.nutrition import NutritionPostRoutes
from backend.http_api.route_table import Access


class NutritionCompositionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "nutrition.db"
        self.manager = temp_database(self, path=self.db_path, schema=True)
        self.fixed_now = "2026-09-24T12:00:00+00:00"
        self._make_service()

    def _make_service(self) -> None:
        self.service, self.library = build_nutrition_services(
            self.manager,
            lambda: self.fixed_now,
            lambda: datetime(2026, 9, 24, 12, 0, tzinfo=UTC),
        )

    def test_sugar_and_salt_follow_consumption_snapshots_and_unknowns(self):
        product = self.library.product_catalog.save_product(
            {
                "name": "Synthetic food",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 200,
                "carbs_g": 30,
                "protein_g": 10,
                "fat_g": 5,
                "sugar_g": 12,
                "fiber_g": 5,
                "salt_g": 1.2,
                "saturated_fat_g": 3,
            }
        )
        entry = self.service.log_product(product["id"], 50, "g")
        day = entry["meal_date"]
        summary = self.service.sync_status.get_day_summary(day)
        self.assertEqual(summary["total_sugar_g"], 6)
        self.assertEqual(summary["total_fiber_g"], 2.5)
        self.assertEqual(summary["total_salt_g"], 0.6)
        self.assertEqual(summary["total_saturated_fat_g"], 1.5)
        self.library.product_catalog.update_product(
            product["id"],
            {"sugar_g": 20, "fiber_g": 9, "salt_g": 2, "saturated_fat_g": 4},
        )
        self._make_service()
        self.assertEqual(
            self.service.sync_status.get_day_summary(day)["total_sugar_g"], 6
        )
        self.assertEqual(
            self.service.sync_status.get_day_summary(day)["total_saturated_fat_g"],
            1.5,
        )
        self.service.log_meal({"description": "Unknown nutrients", "kcal": 100})
        summary = self.service.sync_status.get_day_summary(day)
        self.assertIsNone(summary["total_sugar_g"])
        self.assertIsNone(summary["total_fiber_g"])
        self.assertIsNone(summary["total_salt_g"])
        self.assertIsNone(summary["total_saturated_fat_g"])
        self.assertEqual(
            summary["known_intake_totals"],
            {"sugar_g": 6, "fiber_g": 2.5, "salt_g": 0.6, "saturated_fat_g": 1.5},
        )
        empty = self.service.sync_status.get_day_summary("2026-09-23")
        self.assertIsNone(empty["total_sugar_g"])
        self.assertIsNone(empty["total_fiber_g"])

    def test_saturated_fat_of_a_fat_free_food_is_zero_and_never_guessed_otherwise(self):
        # #5045: derived, not guessed: no fat means no saturated fat.
        water = self.library.product_catalog.save_product(
            {"name": "Juice", "basis_amount": 100, "basis_unit": "ml", "kcal": 40}
            | {"carbs_g": 10, "protein_g": 0, "fat_g": 0}
        )
        cheese = self.library.product_catalog.save_product(
            {"name": "Cheese", "basis_amount": 100, "basis_unit": "g", "kcal": 300}
            | {"carbs_g": 1, "protein_g": 20, "fat_g": 25}
        )
        entry = self.service.log_product(water["id"], 200, "ml")
        day = entry["meal_date"]
        # A typed fat-free entry counts 0 too, as the fat-quality report counts it.
        self.service.log_meal(
            {
                "description": "Kaffee schwarz",
                "meal_date": day,
                "components": [
                    {
                        "kind": "manual",
                        "name": "Kaffee",
                        "amount": 200,
                        "unit": "ml",
                        "kcal": 2,
                        "carbs_g": 0,
                        "protein_g": 0,
                        "fat_g": 0,
                    }
                ],
            }
        )
        summary = self.service.sync_status.get_day_summary(day)
        self.assertEqual(
            (2, 0), (summary["entry_count"], summary["total_saturated_fat_g"])
        )
        self.service.log_product(cheese["id"], 50, "g")
        summary = self.service.sync_status.get_day_summary(day)
        self.assertIsNone(summary["total_saturated_fat_g"])
        self.assertEqual(summary["known_intake_totals"]["saturated_fat_g"], 0)

    def test_database_intake_uses_frozen_ingredients_and_partial_components(self):
        self.library.food_database.resolve = Mock(
            return_value={
                "id": "synthetic:food",
                "name": "Synthetic food",
                "basis_unit": "g",
                "per_100": {
                    "kcal": 200,
                    "carbs_g": 30,
                    "protein_g": 10,
                    "fat_g": 5,
                    "sugar_g": 8,
                    "fiber_g": 2,
                    "salt_g": 1,
                    "saturated_fat_g": 2,
                },
            }
        )
        self.service.log_meal(
            {
                "description": "Database meal",
                "food_ingredients": [
                    {"food_id": "synthetic:food", "amount": 50, "unit": "g"},
                ],
            }
        )
        self.service.log_meal(
            {
                "description": "Mixed meal",
                "components": [
                    {
                        "kind": "database",
                        "food_id": "synthetic:food",
                        "amount": 25,
                        "unit": "g",
                    },
                    {
                        "kind": "manual",
                        "name": "Unknown",
                        "amount": 10,
                        "unit": "g",
                        "kcal": 20,
                        "carbs_g": 1,
                        "protein_g": 1,
                        "fat_g": 1,
                    },
                ],
            }
        )
        summary = self.service.sync_status.get_day_summary("2026-09-24")
        self.assertIsNone(summary["total_sugar_g"])
        self.assertIsNone(summary["total_salt_g"])
        self.assertIsNone(summary["total_fiber_g"])
        self.assertIsNone(summary["total_saturated_fat_g"])
        # 50 g and 25 g of the food hold 1 g and 0.5 g saturated fat; the manual
        # component with 1 g fat states none.
        self.assertEqual(
            summary["known_intake_totals"],
            {"sugar_g": 6, "fiber_g": 1.5, "salt_g": 0.8, "saturated_fat_g": 1.5},
        )

    def test_composite_salt_sugar_scale_with_template_portions_and_week_coverage(self):
        product = self.library.product_catalog.save_product(
            {
                "name": "Synthetic food",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 200,
                "carbs_g": 30,
                "protein_g": 10,
                "fat_g": 5,
                "sugar_g": 0,
                "fiber_g": 4,
                "salt_g": 2,
            }
        )
        no_fiber = self.library.product_catalog.save_product(
            {
                "name": "No fibre",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 100,
                "sugar_g": 10,
            }
        )
        self.service.log_product(no_fiber["id"], 100, "g", meal_date="2026-09-22")
        template = self.library.save_template(
            {
                "name": "Synthetic meal",
                "description": "Food",
                "components": [
                    {
                        "kind": "local_product",
                        "product_id": product["id"],
                        "amount": 50,
                        "unit": "g",
                    }
                ],
            }
        )
        self.service.log_template(template["id"], 0.5, meal_date="2026-09-23")
        summary = self.service.sync_status.get_day_summary("2026-09-23")
        self.assertEqual(summary["total_sugar_g"], 0)
        self.assertEqual(summary["total_fiber_g"], 1)
        self.assertEqual(summary["total_salt_g"], 0.5)
        self.assertIsNone(
            self.service.sync_status.get_day_summary("2026-09-22")["total_fiber_g"]
        )
        # The range read behind the MCP read_nutrition carries the same totals.
        by_date = {
            day["date"]: day
            for day in self.service.get_range_summary("2026-09-22", "2026-09-23")
        }
        self.assertEqual(by_date["2026-09-23"]["total_fiber_g"], 1)
        self.assertIsNone(by_date["2026-09-22"]["total_fiber_g"])
        week = self.service.sync_status.get_week_summary(28)
        self.assertEqual(week["averages"]["fiber_g"], {"value": 1, "days": 1})
        self.assertEqual(week["averages"]["sugar_g"], {"value": 5, "days": 2})
        self.assertEqual(week["averages"]["salt_g"], {"value": 0.5, "days": 1})

    def test_composite_components_resolve_and_freeze_mixed_sources(self):
        product = self.library.product_catalog.save_product(
            {
                "name": "Synthetic whey",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 376,
                "carbs_g": 8,
                "protein_g": 78,
                "fat_g": 5.5,
            }
        )
        components = [
            {
                "kind": "local_product",
                "product_id": product["id"],
                "amount": 25,
                "unit": "g",
            },
            {"kind": "database", "food_id": "bls:C133000", "amount": 10, "unit": "g"},
            {
                "kind": "manual",
                "name": "Creatine",
                "amount": 5,
                "unit": "g",
                "kcal": 0,
                "carbs_g": 0,
                "protein_g": 0,
                "fat_g": 0,
            },
        ]
        result = self.library.product_catalog.calculate_components(components)
        self.assertEqual(result["nutrition_basis"]["kind"], "composite")
        self.assertEqual(
            [item["kind"] for item in result["nutrition_basis"]["components"]],
            ["local_product", "database", "manual"],
        )
        self.assertEqual(result["nutrition_basis"]["components"][2]["kcal"], 0)
        entry = self.service.log_meal(
            {"description": "Whey, honey, creatine", "components": components}
        )
        self.assertEqual(entry["nutrition_basis"], result["nutrition_basis"])
        self.assertEqual(entry["kcal"], result["kcal"])
        self.assertEqual(
            self.service.sync_status.get_day_summary(entry["meal_date"])["entry_count"],
            1,
        )
        self.library.product_catalog.update_product(product["id"], {"kcal": 400})
        self.assertEqual(self.service.get_meal(entry["id"])["kcal"], result["kcal"])

    def test_composite_rejects_forged_authoritative_values_and_unknown_macros_propagate(
        self,
    ):
        for component in (
            {
                "kind": "database",
                "food_id": "bls:C133000",
                "amount": 10,
                "unit": "g",
                "kcal": 0,
            },
            {
                "kind": "estimate",
                "name": "Estimate",
                "amount": 1,
                "unit": "portion",
                "kcal": 10,
                "carbs_g": None,
                "protein_g": 1,
                "fat_g": 1,
                "nutrition_basis": {"kind": "database"},
            },
        ):
            with self.subTest(component=component), self.assertRaises(AppError):
                self.library.product_catalog.calculate_components([component])
        estimated = {
            "kind": "estimate",
            "name": "Unknown carbs",
            "amount": 1,
            "unit": "portion",
            "kcal": 50,
            "carbs_g": None,
            "protein_g": 2,
            "fat_g": 1,
        }
        entry = self.service.log_meal(
            {"description": "Snack", "components": [estimated]}
        )
        self.assertIsNone(entry["carbs_g"])
        self.assertIsNone(
            self.service.sync_status.get_day_summary(entry["meal_date"])[
                "total_carbs_g"
            ]
        )
        self.assertIsNone(
            self.service.get_range_summary(entry["meal_date"], entry["meal_date"])[0][
                "total_carbs_g"
            ]
        )

    def test_composite_template_expected_calculation_covers_snapshot(self):
        components = [
            {
                "kind": "manual",
                "name": "Gel",
                "amount": 1,
                "unit": "portion",
                "kcal": 90,
                "carbs_g": 22,
                "protein_g": 0,
                "fat_g": 0,
            }
        ]
        calculation = self.library.product_catalog.calculate_components(components)
        template = self.library.save_template(
            {"name": "Gel", "description": "Race gel", "components": components},
            expected_calculation=calculation,
        )
        self.assertEqual(template["nutrition_basis"], calculation["nutrition_basis"])
        stale = {
            **calculation,
            "nutrition_basis": {**calculation["nutrition_basis"], "components": []},
        }
        with self.assertRaises(AppError) as raised:
            self.library.save_template(
                {
                    "name": "Stale gel",
                    "description": "Race gel",
                    "components": components,
                },
                expected_calculation=stale,
            )
        self.assertEqual(raised.exception.reason, "food_calculation_changed")

    def test_component_replacement_metadata_and_template_portion_snapshots(self):
        first = [
            {
                "kind": "manual",
                "name": "Manual",
                "amount": 1,
                "unit": "portion",
                "kcal": 10,
                "carbs_g": 1,
                "protein_g": 0,
                "fat_g": 0,
            }
        ]
        second = [
            {
                "kind": "estimate",
                "name": "Estimate",
                "amount": 1,
                "unit": "portion",
                "kcal": 10,
                "carbs_g": 1,
                "protein_g": 0,
                "fat_g": 0,
            }
        ]
        entry = self.service.log_meal({"description": "Meal", "components": first})
        changed = self.service.correct_meal(entry["id"], {"components": second})
        self.assertEqual(
            changed["nutrition_basis"]["components"][0]["kind"], "estimate"
        )
        template = self.library.save_template(
            {"name": "Meal", "description": "Meal", "components": first}
        )
        replaced = self.library.save_template(
            {"id": template["id"], "name": "Meal", "components": second}
        )
        self.assertEqual(
            replaced["nutrition_basis"]["components"][0]["kind"], "estimate"
        )
        scaled = self.library.save_template(
            {
                "name": "Fraction",
                "description": "Fraction",
                "components": [
                    {
                        "kind": "estimate",
                        "name": "Fraction",
                        "amount": 1,
                        "unit": "portion",
                        "kcal": 1.4,
                        "carbs_g": 0.04,
                        "protein_g": 0,
                        "fat_g": 0,
                    }
                ],
            }
        )
        logged = self.service.log_template(scaled["id"], 2)
        self.assertEqual(logged["kcal"], 3)
        self.assertEqual(logged["carbs_g"], 0.1)
        item = logged["nutrition_basis"]["components"][0]
        self.assertEqual(item["amount"], 2)
        self.assertEqual(item["kcal"], 2.8)

    def test_composite_limits_validate_before_any_write_and_metadata_preserves_archived_snapshot(
        self,
    ):
        invalids = (
            None,
            [],
            [
                {
                    "kind": "manual",
                    "name": "x",
                    "amount": 0,
                    "unit": "g",
                    "kcal": 1,
                    "carbs_g": 0,
                    "protein_g": 0,
                    "fat_g": 0,
                }
            ],
            [
                {
                    "kind": "manual",
                    "name": "x",
                    "amount": 1,
                    "unit": "g",
                    "kcal": 10001,
                    "carbs_g": 0,
                    "protein_g": 0,
                    "fat_g": 0,
                }
            ],
        )
        for components in invalids:
            with self.subTest(components=components), self.assertRaises(AppError):
                self.service.log_meal(
                    {"description": "Invalid", "components": components}
                )
        many = [
            {
                "kind": "manual",
                "name": "x",
                "amount": 1,
                "unit": "g",
                "kcal": 1,
                "carbs_g": 0,
                "protein_g": 0,
                "fat_g": 0,
            }
        ] * 21
        with self.assertRaises(AppError):
            self.library.save_template(
                {"name": "Too many", "description": "Invalid", "components": many}
            )
        self.assertEqual(self.service.get_today_summary()["entry_count"], 0)
        product = self.library.product_catalog.save_product(
            {
                "name": "Archive test",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 100,
                "carbs_g": 10,
                "protein_g": 5,
                "fat_g": 2,
            }
        )
        consumed = self.service.log_meal(
            {
                "description": "Product",
                "components": [
                    {
                        "kind": "local_product",
                        "product_id": product["id"],
                        "amount": 10,
                        "unit": "g",
                    }
                ],
            }
        )
        self.library.product_catalog.archive_product(product["id"])
        renamed = self.service.update_meal(consumed["id"], {"description": "Renamed"})
        self.assertEqual(renamed["nutrition_basis"], consumed["nutrition_basis"])

    def test_rejects_unhashable_types_and_non_string_references(self) -> None:
        valid = {
            "kind": "manual",
            "name": "Snack",
            "amount": 1,
            "unit": "portion",
            "kcal": 10,
            "carbs_g": 1,
            "protein_g": 0,
            "fat_g": 0,
        }
        for field, value in (("kind", []), ("unit", {})):
            with self.subTest(field=field), self.assertRaises(AppError):
                self.library.product_catalog.calculate_components(
                    [{**valid, field: value}]
                )
        with self.assertRaises(AppError):
            self.library.product_catalog.calculate_components(
                [{"kind": "database", "food_id": [], "amount": 1, "unit": "g"}]
            )

    def test_rejects_per_component_limits_and_preserves_unknown_totals_atomically(
        self,
    ) -> None:
        valid = {
            "kind": "manual",
            "name": "Snack",
            "amount": 1,
            "unit": "portion",
            "kcal": 10,
            "carbs_g": 1,
            "protein_g": 0,
            "fat_g": 0,
        }
        mixed = self.library.product_catalog.calculate_components(
            [valid, {**valid, "name": "Unknown", "carbs_g": None}]
        )
        self.assertIsNone(mixed["carbs_g"])
        unknown_carbs = {**valid, "name": "Unknown", "carbs_g": None}
        over_limit_carbs = {**valid, "name": "Excess", "carbs_g": 1001}
        with self.assertRaises(AppError):
            self.service.log_meal(
                {
                    "description": "Invalid",
                    "components": [unknown_carbs, over_limit_carbs],
                }
            )
        self.assertEqual(self.service.get_today_summary()["entry_count"], 0)
        with self.assertRaises(AppError):
            self.library.product_catalog.calculate_components(
                [{**valid, "kcal": 10001}]
            )

    def test_restart_and_database_backup_keep_composite_entries_and_templates(
        self,
    ) -> None:
        components = [
            {
                "kind": "manual",
                "name": "Gel",
                "amount": 1,
                "unit": "portion",
                "kcal": 90,
                "carbs_g": 22,
                "protein_g": 0,
                "fat_g": 0,
            }
        ]
        entry = self.service.log_meal(
            {"description": "Race gel", "components": components}
        )
        template = self.library.save_template(
            {
                "name": "Race gel",
                "description": "Gel",
                "components": components,
            }
        )
        expected_entry_basis = entry["nutrition_basis"]
        expected_template_basis = template["nutrition_basis"]

        backup = DatabaseBackupService(
            self.manager,
            DatabaseBackupConfig(
                database_path=self.db_path,
                data_dir=Path(self.temp_dir.name),
                maximum_bytes=2_000_000,
                minimum_free_bytes=0,
                time_limit_seconds=10,
                disk_usage=lambda _path: SimpleNamespace(free=2_000_000),
            ),
            Mock(),
        ).read_bytes()
        backup_path = Path(self.temp_dir.name) / "backup.db"
        backup_path.write_bytes(backup)
        snapshot = sqlite3.connect(backup_path)
        try:
            stored_entry = snapshot.execute(
                "SELECT nutrition_basis FROM nutrition_logs WHERE id = ?",
                (entry["id"],),
            ).fetchone()[0]
            stored_template = snapshot.execute(
                "SELECT payload FROM nutrition_templates WHERE id = ?",
                (template["id"],),
            ).fetchone()[0]
        finally:
            snapshot.close()
        self.assertEqual(json.loads(stored_entry), expected_entry_basis)
        self.assertEqual(
            json.loads(stored_template)["nutrition_basis"], expected_template_basis
        )

        self.manager.close()
        self.manager = temp_database(self, path=self.db_path)
        self._make_service()
        self.assertEqual(
            self.service.get_meal(entry["id"])["nutrition_basis"], expected_entry_basis
        )
        self.assertEqual(
            self.library.list_templates()[0]["nutrition_basis"], expected_template_basis
        )

    def test_composite_unknown_nutrients_flow_through_day_range_and_sync(self) -> None:
        known = {
            "kind": "manual",
            "name": "Known",
            "amount": 1,
            "unit": "portion",
            "kcal": 40,
            "carbs_g": 5,
            "protein_g": 2,
            "fat_g": 1,
        }
        unknown = {
            "kind": "estimate",
            "name": "Unknown",
            "amount": 1,
            "unit": "portion",
            "kcal": 20,
            "carbs_g": None,
            "protein_g": 1,
            "fat_g": 0,
        }
        first = self.service.log_meal({"description": "Known", "components": [known]})
        self.service.log_meal({"description": "Unknown", "components": [unknown]})
        for summary in (
            self.service.sync_status.get_day_summary(first["meal_date"]),
            self.service.get_range_summary(first["meal_date"], first["meal_date"])[0],
        ):
            self.assertEqual(summary["entry_count"], 2)
            self.assertEqual(summary["total_kcal"], 60)
            self.assertIsNone(summary["total_carbs_g"])
            self.assertEqual(summary["known_macro_totals"]["carbs_g"], 5.0)
            self.assertEqual(summary["entries_without_macros"], 1)

    def test_update_meal_replaces_composite_components_even_when_totals_match(
        self,
    ) -> None:
        original = {
            "kind": "manual",
            "name": "A",
            "amount": 1,
            "unit": "portion",
            "kcal": 10,
            "carbs_g": 2,
            "protein_g": 1,
            "fat_g": 0,
        }
        replacement = {**original, "name": "B", "kind": "estimate"}
        entry = self.service.log_meal({"description": "Meal", "components": [original]})
        updated = self.service.update_meal(
            entry["id"],
            {
                "description": "Meal",
                "components": [replacement],
            },
        )
        self.assertEqual(
            (updated["kcal"], updated["carbs_g"]), (entry["kcal"], entry["carbs_g"])
        )
        self.assertEqual(updated["nutrition_basis"]["components"][0]["name"], "B")

    def test_local_product_requires_calories_and_rejects_archived_products(
        self,
    ) -> None:
        product = self.library.product_catalog.save_product(
            {
                "name": "Incomplete",
                "basis_amount": 100,
                "basis_unit": "g",
                "carbs_g": 1,
                "protein_g": 1,
                "fat_g": 1,
            }
        )
        component = {
            "kind": "local_product",
            "product_id": product["id"],
            "amount": 10,
            "unit": "g",
        }
        with self.assertRaises(AppError):
            self.library.product_catalog.calculate_components([component])
        complete = self.library.product_catalog.update_product(
            product["id"], {"kcal": 10}
        )
        self.assertEqual(complete["kcal"], 10)
        self.library.product_catalog.archive_product(product["id"])
        with self.assertRaises(AppError):
            self.library.product_catalog.calculate_components([component])

    def _post(self, path: str, body: dict) -> tuple[int, dict]:
        handler = Mock()
        handler.read_json.return_value = body
        routes = NutritionPostRoutes(
            diary_service=lambda: self.service,
            meal_library_service=lambda: self.library,
        )
        self.assertTrue(dispatch_route(routes, handler, path, method="POST"))
        return handler.send_json.call_args.args

    def test_saved_meal_routes_keep_log_and_delete_with_the_server_values(self):
        # #3952: a diary meal becomes a saved meal, is logged for two portions and deleted.
        meal = self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "meal_type": "dinner",
                "description": "Pasta",
                "kcal": 700,
                "carbs_g": 90,
                "protein_g": 25,
                "fat_g": 20,
            }
        )
        status, saved = self._post(
            "/api/nutrition/templates/from-entry", {"id": meal["id"], "name": "Pasta"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved["template"]["kcal"], 700)
        self.assertEqual(saved["change"]["entity_type"], "nutrition_template")
        # A name is taken once; the value never comes from the client.
        with self.assertRaises(AppError) as taken:
            self._post(
                "/api/nutrition/templates/from-entry",
                {"id": meal["id"], "name": "pasta", "kcal": 1},
            )
        self.assertEqual(taken.exception.status, 409)

        status, logged = self._post(
            "/api/nutrition/templates/log",
            {"id": saved["template"]["id"], "portions": 2, "meal_date": "2026-09-23"},
        )
        self.assertEqual(logged["entry"]["kcal"], 1400)
        self.assertEqual(logged["entry"]["meal_date"], "2026-09-23")
        self.assertEqual(logged["change"]["entity_type"], "nutrition_entry")

        with self.assertRaises(AppError) as unconfirmed:
            self._post(
                "/api/nutrition/templates/delete", {"id": saved["template"]["id"]}
            )
        self.assertEqual(unconfirmed.exception.status, 409)
        status, deleted = self._post(
            "/api/nutrition/templates/delete",
            {"id": saved["template"]["id"], "confirmed": True},
        )
        self.assertEqual(deleted["deleted_id"], saved["template"]["id"])
        # The logged entry keeps its values after the saved meal is gone.
        self.assertEqual(self.service.get_meal(logged["entry"]["id"])["kcal"], 1400)
        self.assertEqual(self.library.list_templates(), [])

    def test_the_star_and_not_suggest_routes_answer_with_the_record_and_undo_reference(
        self,
    ):
        # #4993: app-only flags, each a change; session and CSRF like every write.
        routes = NutritionPostRoutes(
            diary_service=lambda: self.service,
            meal_library_service=lambda: self.library,
        ).routes()
        paths = (
            "/api/nutrition/products/not-suggest",
            "/api/nutrition/templates/favorite",
            "/api/nutrition/templates/not-suggest",
        )
        for path in paths:
            self.assertEqual(
                [("POST", Access.SESSION_CSRF)],
                [(r.method, r.access) for r in routes if r.path == path],
            )
        template = self.library.save_template(
            {
                "name": "Pasta",
                "description": "Pasta",
                "meal_type": "dinner",
                "kcal": 700,
            }
        )
        product = self.library.product_catalog.save_product(
            {
                "name": "Synthetic oats",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 370,
            }
        )
        for path, key, flag in (
            (paths[1], "template", "favorite"),
            (paths[2], "template", "not_suggest"),
        ):
            _, marked = self._post(path, {"id": template["id"], "value": True})
            self.assertIs(marked[key][flag], True)
            self.assertEqual("nutrition_template", marked["change"]["entity_type"])
            _, cleared = self._post(path, {"id": template["id"], "value": False})
            self.assertNotIn(flag, cleared[key])
            for body, status in (
                ({"id": "missing", "value": True}, 404),
                ({"id": template["id"], "value": "yes"}, 400),
                ({"id": template["id"]}, 400),
            ):
                with self.assertRaises(AppError) as raised:
                    self._post(path, body)
                self.assertEqual(status, raised.exception.status)
        _, marked = self._post(paths[0], {"id": product["id"], "not_suggest": True})
        self.assertIs(marked["product"]["not_suggest"], True)
        self.assertEqual("nutrition_product", marked["change"]["entity_type"])
        # Nothing changed, no undo reference.
        _, same = self._post(paths[0], {"id": product["id"], "not_suggest": True})
        self.assertNotIn("change", same)
        _, listed = self._post(paths[0], {"id": product["id"], "not_suggest": False})
        self.assertNotIn("not_suggest", listed["product"])
        for body, status in (
            ({"id": "missing", "not_suggest": True}, 404),
            ({"id": product["id"], "not_suggest": 1}, 400),
        ):
            with self.assertRaises(AppError) as raised:
                self._post(paths[0], body)
            self.assertEqual(status, raised.exception.status)
        # A star on an unknown database food answers 404 and stores nothing.
        with self.assertRaises(AppError) as unknown:
            self._post(
                "/api/nutrition/products/favorite",
                {"id": "bls:X999999", "favorite": True},
            )
        self.assertEqual(404, unknown.exception.status)

    def test_a_session_slot_meal_is_saved_as_a_snack_and_a_composed_one_keeps_its_basis(
        self,
    ):
        # #3952: a saved meal belongs to no session; a composed meal keeps its components.
        product = self.library.product_catalog.save_product(
            {
                "name": "Synthetic oats",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 370,
                "carbs_g": 60,
                "protein_g": 13,
                "fat_g": 7,
            }
        )
        composed = self.service.log_meal(
            {
                "meal_date": "2026-09-24",
                "meal_type": "pre_session",
                "description": "Oats",
                "components": [
                    {
                        "kind": "local_product",
                        "product_id": product["id"],
                        "amount": 50,
                        "unit": "g",
                    }
                ],
            }
        )
        _status, saved = self._post(
            "/api/nutrition/templates/from-entry",
            {"id": composed["id"], "name": "Oats"},
        )
        self.assertEqual(saved["template"]["meal_type"], "snack")
        self.assertFalse(saved["template"]["meal_type_explicit"])
        self.assertEqual(
            saved["template"]["nutrition_basis"], composed["nutrition_basis"]
        )
        self.assertEqual(saved["template"]["kcal"], 185)
        # An unknown entry and a blank name are refused before anything is saved.
        for body, code in (
            ({"id": "missing", "name": "X"}, 404),
            ({"id": composed["id"], "name": " "}, 400),
        ):
            with self.assertRaises(AppError) as refused:
                self._post("/api/nutrition/templates/from-entry", body)
            self.assertEqual(refused.exception.status, code)
        self.assertEqual(len(self.library.list_templates()), 1)

    def test_the_template_route_saves_components_with_server_values_and_renames(self):
        product = self.library.product_catalog.save_product(
            {
                "name": "Synthetic rice",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 130,
                "carbs_g": 28,
                "protein_g": 2.7,
                "fat_g": 0.3,
            }
        )
        _, created = self._post(
            "/api/nutrition/templates",
            {
                "name": "Reis",
                "description": "Reis",
                "components": [
                    {
                        "kind": "local_product",
                        "product_id": product["id"],
                        "amount": 200,
                        "unit": "g",
                    }
                ],
            },
        )
        self.assertEqual(created["template"]["kcal"], 260)
        _status, renamed = self._post(
            "/api/nutrition/templates",
            {
                "id": created["template"]["id"],
                "name": "Reis pur",
                "description": "Reis, gekocht",
            },
        )
        self.assertEqual(renamed["template"]["name"], "Reis pur")
        self.assertEqual(renamed["template"]["kcal"], 260)
        self.assertEqual(renamed["change"]["action"], "update")
