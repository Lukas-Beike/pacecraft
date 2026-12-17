from __future__ import annotations

import unittest
from datetime import UTC, datetime
from unittest.mock import Mock, patch

from support import dispatch_route

from backend.errors import AppError
from backend.http_api.nutrition import (
    NutritionGetRoutes,
    NutritionPostRoutes,
    NutritionPutRoutes,
)


class NutritionProductHttpContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = Mock()
        self.handler.headers = {"Content-Length": "100"}
        self.diary = Mock()
        self.meal_library = Mock()
        self.get_routes = NutritionGetRoutes(
            diary_service=lambda: self.diary,
            meal_library_service=lambda: self.meal_library,
            local_now=lambda: datetime(2026, 10, 5, 12, 0, tzinfo=UTC),
        )
        self.post_routes = NutritionPostRoutes(
            diary_service=lambda: self.diary,
            meal_library_service=lambda: self.meal_library,
        )
        self.put_routes = NutritionPutRoutes(
            meal_library_service=lambda: self.meal_library,
        )

    def test_get_products_supports_local_query_and_barcode_lookup(self):
        self.handler.path = "/api/nutrition/products?q=Whey&barcode="
        self.meal_library.product_catalog.list_products.return_value = [
            {"id": "product-1", "name": "Whey"}
        ]

        self.assertTrue(
            dispatch_route(self.get_routes, self.handler, "/api/nutrition/products")
        )

        self.meal_library.product_catalog.list_products.assert_called_once_with(
            query="Whey", favorites_first=True
        )
        self.handler.send_json.assert_called_once_with(
            200,
            {"ok": True, "products": [{"id": "product-1", "name": "Whey"}]},
        )

    def test_get_products_database_source_lists_the_local_mirror(self):
        self.handler.path = "/api/nutrition/products?source=database&q=Knoppers"
        self.meal_library.list_database_foods.return_value = [{"id": "off:1"}]

        self.assertTrue(
            dispatch_route(self.get_routes, self.handler, "/api/nutrition/products")
        )

        self.meal_library.list_database_foods.assert_called_once_with("Knoppers")
        self.meal_library.product_catalog.list_products.assert_not_called()
        self.handler.send_json.assert_called_once_with(
            200, {"ok": True, "foods": [{"id": "off:1"}]}
        )

    def test_get_products_scope_all_merges_own_products_and_stored_foods(self):
        catalog = self.meal_library.product_catalog
        catalog.list_all_products.return_value = [{"id": "off:1"}, {"id": "product-1"}]
        # #4993: this list alone carries the food groups of its products.
        catalog.with_groups.side_effect = lambda found: found
        # #4923: only audit=1 asks for the audit findings.
        for path, term, audit in (
            ("/api/nutrition/products?scope=all", None, False),
            ("/api/nutrition/products?scope=all&q=Whey", "Whey", False),
            ("/api/nutrition/products?scope=all&audit=1", None, True),
            ("/api/nutrition/products?scope=all&audit=1&q=Whey", "Whey", True),
        ):
            with self.subTest(path=path):
                self.handler.reset_mock()
                self.handler.path = path
                self.assertTrue(
                    dispatch_route(
                        self.get_routes, self.handler, "/api/nutrition/products"
                    )
                )
                catalog.list_all_products.assert_called_with(term, audit=audit)
                catalog.with_groups.assert_called_with(
                    [{"id": "off:1"}, {"id": "product-1"}]
                )
                self.handler.send_json.assert_called_once_with(
                    200,
                    {"ok": True, "products": [{"id": "off:1"}, {"id": "product-1"}]},
                )
        catalog.list_products.assert_not_called()

    def test_database_entry_removal_requires_confirmation(self):
        self.handler.read_json.return_value = {"id": "off:1"}

        with self.assertRaises(AppError) as raised:
            dispatch_route(
                self.post_routes,
                self.handler,
                "/api/nutrition/products/database/delete",
                method="POST",
            )
        self.assertEqual(raised.exception.reason, "confirmation_required")
        self.meal_library.forget_database_food.assert_not_called()

        self.handler.read_json.return_value = {"id": "off:1", "confirmed": True}
        self.meal_library.forget_database_food.return_value = {"ok": True}
        dispatch_route(
            self.post_routes,
            self.handler,
            "/api/nutrition/products/database/delete",
            method="POST",
        )
        self.meal_library.forget_database_food.assert_called_once_with("off:1")

    def test_database_entry_refresh_names_the_entry(self):
        self.handler.read_json.return_value = {"id": "off:1"}
        result = {"ok": True, "product": {"id": "off:1"}, "notice": "n"}
        self.meal_library.refresh_database_food.return_value = result
        dispatch_route(
            self.post_routes,
            self.handler,
            "/api/nutrition/products/database/refresh",
            method="POST",
        )
        self.meal_library.refresh_database_food.assert_called_once_with("off:1")
        self.handler.send_json.assert_called_once_with(200, result)
        # #4923: the refresh-all run's drift stays out of this route's result.
        self.handler.reset_mock()
        self.meal_library.refresh_database_food.return_value = {**result, "drift": []}
        dispatch_route(
            self.post_routes,
            self.handler,
            "/api/nutrition/products/database/refresh",
            method="POST",
        )
        self.handler.send_json.assert_called_once_with(200, result)

    def test_a_refresh_then_fills_the_saturated_fat_of_its_past_meals(self):
        # #5093: after the refresh, the product's saturated fat goes into its past meals.
        reprice = Mock()
        reprice.fill_saturated_fat.return_value = {
            "saturated_entries": ["e1", "e2", "e3"],
            "saturated_change": {"id": "c1"},
        }
        routes = NutritionPostRoutes(
            diary_service=lambda: self.diary,
            meal_library_service=lambda: self.meal_library,
            product_reprice=lambda: reprice,
        )
        self.handler.read_json.return_value = {"id": "off:1"}
        self.meal_library.refresh_database_food.return_value = {"ok": True}
        dispatch_route(
            routes,
            self.handler,
            "/api/nutrition/products/database/refresh",
            method="POST",
        )
        reprice.fill_saturated_fat.assert_called_once_with("off:1")
        self.handler.send_json.assert_called_once_with(
            200, {"ok": True, "saturated_filled": 3, "saturated_change": {"id": "c1"}}
        )
        # A failed refresh fills nothing.
        self.handler.reset_mock()
        reprice.reset_mock()
        self.meal_library.refresh_database_food.side_effect = AppError(502, "x")
        with self.assertRaises(AppError):
            dispatch_route(
                routes,
                self.handler,
                "/api/nutrition/products/database/refresh",
                method="POST",
            )
        reprice.fill_saturated_fat.assert_not_called()

    def test_reprice_previews_by_query_and_runs_only_on_a_body(self):
        # #4926: the GET reads, the POST hands the body to the run, which checks the confirmation.
        reprice = Mock()
        routes = NutritionPostRoutes(
            diary_service=lambda: self.diary,
            meal_library_service=lambda: self.meal_library,
            product_reprice=lambda: reprice,
        )
        self.handler.path = "/api/nutrition/products/reprice?id=off%3A1"
        reprice.preview.return_value = {"count": 2}
        dispatch_route(routes, self.handler, "/api/nutrition/products/reprice")
        reprice.preview.assert_called_once_with("off:1")
        reprice.run.assert_not_called()
        self.handler.send_json.assert_called_once_with(200, {"count": 2})

        self.handler.reset_mock()
        self.handler.read_json.return_value = {"id": "off:1", "confirmed": True}
        reprice.run.return_value = {"ok": True, "count": 2, "change": None}
        dispatch_route(
            routes, self.handler, "/api/nutrition/products/reprice", method="POST"
        )
        reprice.run.assert_called_once_with({"id": "off:1", "confirmed": True})
        self.handler.send_json.assert_called_once_with(
            200, {"ok": True, "count": 2, "change": None}
        )

    def test_get_products_barcode_uses_local_first_lookup_contract(self):
        self.handler.path = "/api/nutrition/products?barcode=4006381333931"
        self.meal_library.product_catalog.lookup_product.return_value = {
            "ok": True,
            "source": "local",
            "foods": [{"id": "product-1"}],
        }

        self.assertTrue(
            dispatch_route(self.get_routes, self.handler, "/api/nutrition/products")
        )

        self.meal_library.product_catalog.lookup_product.assert_called_once_with(
            {"barcode": "4006381333931"}
        )
        self.handler.send_json.assert_called_once_with(
            200,
            {
                "ok": True,
                "source": "local",
                "foods": [{"id": "product-1"}],
            },
        )

    def test_lookup_route_answers_own_products_until_online_is_asked(self):
        lookup = self.meal_library.product_catalog.lookup_product
        lookup.return_value = {"ok": True, "foods": []}
        path = "/api/nutrition/products/lookup"
        for body, online in (
            ({"query": "skyr"}, False),
            ({"query": "skyr", "online": False}, False),
            ({"query": "skyr", "online": True}, True),
        ):
            with self.subTest(body=body):
                lookup.reset_mock()
                self.handler.read_json.return_value = body
                dispatch_route(self.post_routes, self.handler, path, method="POST")
                lookup.assert_called_once_with(
                    body, online_fallback=False, online=online
                )
        lookup.reset_mock()
        self.handler.read_json.return_value = {"query": "skyr", "online": "yes"}
        with self.assertRaises(AppError):
            dispatch_route(self.post_routes, self.handler, path, method="POST")
        lookup.assert_not_called()

    def test_save_product_is_explicit_and_does_not_accept_image_payload(self):
        payload = {
            "name": "Whey",
            "basis_amount": 100,
            "basis_unit": "g",
            "kcal": 376,
            "source": "packaging_label",
            "image": "must-not-persist",
            "confirmed": True,
        }
        self.handler.read_json.return_value = payload
        self.meal_library.product_catalog.save_product.return_value = {
            "id": "product-1",
            "name": "Whey",
        }

        self.assertTrue(
            dispatch_route(
                self.post_routes, self.handler, "/api/nutrition/products", method="POST"
            )
        )

        self.meal_library.product_catalog.save_product.assert_called_once_with(
            {key: value for key, value in payload.items() if key != "confirmed"}
        )
        self.handler.send_json.assert_called_once_with(
            200,
            {"ok": True, "product": {"id": "product-1", "name": "Whey"}},
        )

    def test_unconfirmed_product_save_is_rejected_before_persistence(self):
        for confirmation_field in ({"confirmed": False}, {}):
            with self.subTest(confirmation_field=confirmation_field):
                self.handler.read_json.return_value = {
                    "name": "Whey",
                    "basis_amount": 100,
                    "basis_unit": "g",
                    "kcal": 376,
                    **confirmation_field,
                }
                with self.assertRaises(AppError) as raised:
                    dispatch_route(
                        self.post_routes,
                        self.handler,
                        "/api/nutrition/products",
                        method="POST",
                    )
                self.assertEqual(raised.exception.reason, "confirmation_required")
                self.meal_library.product_catalog.save_product.assert_not_called()

    def test_update_and_archive_target_an_explicit_product_id(self):
        self.handler.read_json.return_value = {
            "id": "product-1",
            "protein_g": 80,
            "confirmed": True,
        }
        self.meal_library.product_catalog.update_product.return_value = {
            "id": "product-1",
            "protein_g": 80,
        }
        self.assertTrue(
            dispatch_route(
                self.put_routes, self.handler, "/api/nutrition/products", method="PUT"
            )
        )
        self.meal_library.product_catalog.update_product.assert_called_once_with(
            "product-1", self.handler.read_json.return_value
        )
        self.handler.send_json.assert_called_once_with(
            200,
            {"ok": True, "product": {"id": "product-1", "protein_g": 80}},
        )

        self.handler.reset_mock()
        self.handler.read_json.return_value = {"id": "product-1", "confirmed": True}
        self.meal_library.product_catalog.archive_product.return_value = {
            "id": "product-1",
            "status": "archived",
        }
        self.assertTrue(
            dispatch_route(
                self.post_routes,
                self.handler,
                "/api/nutrition/products/archive",
                method="POST",
            )
        )
        self.meal_library.product_catalog.archive_product.assert_called_once_with(
            "product-1"
        )
        self.handler.send_json.assert_called_once_with(
            200,
            {"ok": True, "product": {"id": "product-1", "status": "archived"}},
        )

    def test_editing_a_stored_database_food_returns_its_undo_reference(self):
        change = {"entity_type": "food_database_entry", "entity_id": "off:1"}
        self.handler.read_json.return_value = {
            "id": "off:1",
            "kcal": 52,
            "confirmed": True,
        }
        self.meal_library.product_catalog.update_product.return_value = {"id": "off:1"}

        with patch(
            "backend.http_api.nutrition.change_history.collect_changes"
        ) as collect:
            collect.return_value.__enter__.return_value = [change]
            dispatch_route(
                self.put_routes, self.handler, "/api/nutrition/products", method="PUT"
            )

        self.handler.send_json.assert_called_once_with(
            200, {"ok": True, "product": {"id": "off:1"}, "change": change}
        )

    def test_favorite_and_add_to_meal_target_explicit_ids(self):
        self.handler.read_json.return_value = {"id": "product-1", "favorite": True}
        self.meal_library.product_catalog.set_favorite.return_value = {
            "id": "product-1",
            "favorite": 1,
        }
        self.assertTrue(
            dispatch_route(
                self.post_routes,
                self.handler,
                "/api/nutrition/products/favorite",
                method="POST",
            )
        )
        # Only the app's route stores a search hit first (#4993).
        self.meal_library.product_catalog.set_favorite.assert_called_once_with(
            "product-1", True, keep_search_hit=True
        )
        self.handler.send_json.assert_called_once_with(
            200, {"ok": True, "product": {"id": "product-1", "favorite": 1}}
        )

        self.handler.reset_mock()
        self.handler.read_json.return_value = {
            "id": "entry-1",
            "product_id": "product-1",
            "amount": 50,
            "unit": "g",
        }
        self.diary.add_product_to_meal.return_value = {"id": "entry-1"}
        self.assertTrue(
            dispatch_route(
                self.post_routes,
                self.handler,
                "/api/nutrition/entry/add-product",
                method="POST",
            )
        )
        self.diary.add_product_to_meal.assert_called_once_with(
            "entry-1", "product-1", 50, "g"
        )
        self.handler.send_json.assert_called_once_with(
            200, {"ok": True, "entry": {"id": "entry-1"}}
        )

    def test_component_edit_targets_an_entry_and_sends_no_nutrients(self):
        self.handler.path = "/api/nutrition/entry/components?id=entry-1"
        self.diary.meal_components.return_value = {
            "components": [{"name": "Tofu", "amount": 150}],
            "revision": "r1",
        }
        self.assertTrue(
            dispatch_route(
                self.get_routes, self.handler, "/api/nutrition/entry/components"
            )
        )
        self.diary.meal_components.assert_called_once_with("entry-1")
        self.handler.send_json.assert_called_once_with(
            200,
            {
                "ok": True,
                "id": "entry-1",
                "revision": "r1",
                "components": [{"index": 0, "name": "Tofu", "amount": 150}],
            },
        )

        self.handler.reset_mock()
        edits = [{"index": 0, "amount": 200}, {"index": 1, "remove": True}]
        self.handler.read_json.return_value = {
            "id": "entry-1",
            "revision": "r1",
            "edits": edits,
        }
        self.diary.edit_components.return_value = {"id": "entry-1"}
        self.assertTrue(
            dispatch_route(
                self.post_routes,
                self.handler,
                "/api/nutrition/entry/components",
                method="POST",
            )
        )
        self.diary.edit_components.assert_called_once_with("entry-1", edits, "r1", None)
        self.handler.send_json.assert_called_once_with(
            200, {"ok": True, "entry": {"id": "entry-1"}}
        )

        self.diary.edit_components.reset_mock()
        meal = {"meal_type": "dinner", "meal_date": "2026-11-03"}
        self.handler.read_json.return_value = {"id": "entry-1", "meal": meal}
        dispatch_route(
            self.post_routes,
            self.handler,
            "/api/nutrition/entry/components",
            method="POST",
        )
        self.diary.edit_components.assert_called_once_with("entry-1", None, None, meal)


if __name__ == "__main__":
    unittest.main()
