"""Favorite products and adding a saved product to a logged meal."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

from nutrition_service_support import build_nutrition_services
from support import temp_database

from backend.db.repositories import (
    FoodDatabaseEntryRepository,
    NutritionProductRepository,
    NutritionRepository,
    basis_product_ids,
)
from backend.errors import AppError
from backend.nutrition.product_audit import audit_products, kcal_mismatch


class FavoritesAndMealAdditionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, "favorites.db", schema=True)
        self.diary, self.library = build_nutrition_services(
            self.manager,
            lambda: "2026-11-04T12:00:00+00:00",
            lambda: datetime(2026, 11, 4, 14, 0, tzinfo=UTC),
            food_database=Mock(),
        )

    def product(self, name: str, **changes):
        return self.library.product_catalog.save_product(
            {
                "name": name,
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 100,
                "carbs_g": 10,
                "protein_g": 5,
                "fat_g": 2,
                "source": "manual",
                **changes,
            }
        )

    def test_favorites_are_listed_first_and_survive_edits(self) -> None:
        skyr = self.product("Skyr")
        hafer = self.product("Haferflocken")
        self.assertEqual(skyr["favorite"], 0)
        self.assertEqual(
            [
                p["name"]
                for p in self.library.product_catalog.list_products(
                    favorites_first=True
                )
            ],
            ["Haferflocken", "Skyr"],
        )

        self.assertEqual(
            self.library.product_catalog.set_favorite(skyr["id"], True)["favorite"], 1
        )
        self.assertEqual(
            [
                p["name"]
                for p in self.library.product_catalog.list_products(
                    favorites_first=True
                )
            ],
            ["Skyr", "Haferflocken"],
        )

        self.library.product_catalog.update_product(skyr["id"], {"kcal": 120})
        self.library.product_catalog.save_product({**skyr, "kcal": 130})
        self.assertEqual(
            self.library.product_catalog.get_product(skyr["id"])["favorite"], 1
        )
        self.assertEqual(
            self.library.product_catalog.get_product(skyr["id"])["kcal"], 130
        )

        self.library.product_catalog.set_favorite(skyr["id"], False)
        self.assertEqual(
            self.library.product_catalog.get_product(skyr["id"])["favorite"], 0
        )
        self.assertEqual(
            self.library.product_catalog.get_product(hafer["id"])["favorite"], 0
        )

    def test_the_list_sorts_most_used_first_and_search_keeps_relevance_first(
        self,
    ) -> None:
        # #3435: ties by name; a search ranks the name match above more use.
        catalog = self.library.product_catalog
        products = {
            name: self.product(name)
            for name in ("Skyrella Riegel", "Skyr", "Banane", "Apfel", "Brot mit Skyr")
        }
        for name, times in (("Skyrella Riegel", 3), ("Brot mit Skyr", 2), ("Skyr", 1)):
            for _ in range(times):
                self.diary.log_product(products[name]["id"], 100, "g")
        self.assertEqual(
            [(p["name"], p["usage_count"]) for p in catalog.list_all_products()],
            [("Skyrella Riegel", 3), ("Brot mit Skyr", 2), ("Skyr", 1),
             ("Apfel", 0), ("Banane", 0)],
        )  # fmt: skip
        self.assertEqual(
            [p["name"] for p in catalog.list_all_products("skyr")],
            ["Skyr", "Skyrella Riegel", "Brot mit Skyr"],
        )

    def test_a_food_of_the_ean_of_an_own_product_is_not_new_to_the_plan(self) -> None:
        # #4993: "neu" counts the meals of the food of the same EAN as used.
        food_id = self.store_food()
        self.diary.log_product(food_id, 100, "g")
        own = self.product("Apfelmus", barcode="4000000000017")
        other = self.product("Banane")
        with self.manager.reader() as db:
            used = NutritionProductRepository.used_ids(
                db, NutritionRepository.product_usage(db)
            )
        self.assertEqual({food_id, own["id"]}, used)
        self.assertNotIn(other["id"], used)

    def test_a_food_is_new_until_a_confirmed_meal_uses_it_asked_by_id(self) -> None:
        # #4993: the lazy read asks for the day's foods only and answers as the
        # whole-catalog usage does, EAN merge included.
        used_among = NutritionProductRepository.used_among
        food_id = self.store_food()
        own = self.product("Apfelmus", barcode="4000000000017")
        skyr = self.product("Skyr")
        ids = [food_id, own["id"], skyr["id"], "bls:X999999"]

        def asked() -> set[str]:
            with self.manager.reader() as db:
                return used_among(db, ids)

        self.assertEqual(set(), asked())
        # A draft is no use.
        self.diary.log_meal(
            {
                "meal_date": "2026-11-04",
                "product_id": skyr["id"],
                "amount": 100,
                "unit": "g",
                "planned": True,
            }
        )
        self.assertEqual(set(), asked())
        self.diary.log_product(skyr["id"], 100, "g")
        self.assertEqual({skyr["id"]}, asked())
        # The meal of the food counts for the own product of its EAN too.
        self.diary.log_product(food_id, 100, "g")
        self.assertEqual({skyr["id"], food_id, own["id"]}, asked())
        with self.manager.reader() as db:
            whole = NutritionProductRepository.used_ids(
                db, NutritionRepository.product_usage(db)
            )
        self.assertEqual(whole & set(ids), asked())

    def test_an_own_product_keeps_the_uses_of_the_food_of_its_ean(self) -> None:
        # #3435 review: the list hides the food behind the own product of its EAN.
        catalog = self.library.product_catalog
        food_id = self.store_food()
        for _ in range(3):
            self.diary.log_product(food_id, 100, "g")
        self.assertEqual(
            [(p["id"], p["usage_count"]) for p in catalog.list_all_products()],
            [(food_id, 3)],
        )
        own = self.product("Apfelmus", barcode="4000000000017")
        self.diary.log_product(own["id"], 100, "g")
        self.assertEqual(
            [(p["id"], p["usage_count"]) for p in catalog.list_all_products()],
            [(own["id"], 4)],
        )
        # The refresh-all run reads no counts.
        self.assertEqual(
            [p["usage_count"] for p in catalog.list_all_products(counted=False)], [0]
        )

    def test_the_audit_finds_faulty_products_ranked_by_use(self) -> None:
        # #4923: the worked example is oats 58.7/13.5/7.0 (no fibre) = 351.8 kcal.
        catalog = self.library.product_catalog
        oat = self.product(
            "Haferflocken kernig", brand="Kölln", kcal=412, carbs_g=58.7,
            protein_g=13.5, fat_g=7.0,
        )  # fmt: skip
        skyr = self.product("Skyr natur", kcal=63, carbs_g=4, protein_g=11, fat_g=0.2)
        pasta = self.product(
            "Spaghetti n.5", brand="Barilla", kcal=359, carbs_g=71.2, protein_g=13,
            fat_g=2,
        )  # fmt: skip
        bar = self.product(
            "Riegel Erdnuss", kcal=478, carbs_g=41, protein_g=20, fat_g=24,
            source="packaging_label", confidence=0.62,
        )  # fmt: skip
        edited = self.product(
            "Riegel bearbeitet", kcal=478, carbs_g=41, protein_g=20, fat_g=24,
            source="packaging_label", confidence=0.62,
        )  # fmt: skip
        sure = self.product(
            "Riegel sicher", kcal=478, carbs_g=41, protein_g=20, fat_g=24,
            source="packaging_label", confidence=0.9,
        )  # fmt: skip
        with self.manager.unit_of_work() as db:
            db.execute(
                "UPDATE nutrition_products SET updated_at='2026-11-05T09:00:00+00:00' "
                "WHERE id=?",
                (edited["id"],),
            )
        # Two database foods of one barcode, and a food that repeats Barilla's name.
        for food_id, name, brand in (
            ("off:4000540000108", "Zwilling", "A"),
            ("yazio:0a1b2c3d-0000-4000-8000-000000000002", "Zwilling andere", "B"),
            ("off:8076800195057", "SPAGHETTI  n.5", "barilla"),
        ):
            with self.manager.unit_of_work() as db:
                FoodDatabaseEntryRepository().upsert(
                    db,
                    {
                        "id": food_id,
                        "name": name,
                        "brands": brand,
                        "basis_amount": 100,
                        "basis_unit": "g",
                        "per_100": {
                            "kcal": 50,
                            "carbs_g": 11,
                            "protein_g": 0.3,
                            "fat_g": 0.1,
                        },
                        **(
                            {"barcode": "4000540000108"}
                            if food_id.startswith("yazio")
                            else {}
                        ),
                    },
                    "2026-10-01",
                )
        for product, times in ((oat, 3), (pasta, 2), (bar, 1)):
            for _ in range(times):
                self.diary.log_product(product["id"], 100, "g")

        audited = {p["id"]: p["audit"] for p in catalog.list_all_products(audit=True)}
        self.assertEqual(
            audited[oat["id"]],
            [{"kind": "kcal_mismatch", "stored": 412, "computed": 352}],
        )
        self.assertEqual(audited[skyr["id"]], [])
        self.assertEqual(audited[sure["id"]], [])
        self.assertEqual(
            audited[bar["id"]], [{"kind": "uncertain_label", "confidence": 0.62}]
        )
        self.assertEqual(audited[edited["id"]], [])
        self.assertEqual(
            audited[pasta["id"]],
            [
                {
                    "kind": "duplicate",
                    "with": {
                        "id": "off:8076800195057",
                        "name": "SPAGHETTI  n.5",
                        "brand": "barilla",
                        "origin": "open_food_facts",
                    },
                }
            ],
        )
        # An off: and a yazio: entry of one EAN are normal: no duplicate.
        self.assertEqual(audited["off:4000540000108"], [])
        # The same barcode counts when one side is an own product.
        twins = audit_products(
            [
                {
                    "id": "own-x",
                    "origin": "own",
                    "name": "A",
                    "barcode": "4000540000108",
                },
                {
                    "id": "off:x",
                    "origin": "open_food_facts",
                    "name": "B",
                    "barcode": "4000540000108",
                },
            ],
            {},
        )
        self.assertEqual(twins["own-x"][0]["with"]["id"], "off:x")
        # Ranked by use, only products with findings, no change to any product.
        ranked = catalog.list_audited_products()
        self.assertEqual(
            [item["id"] for item in ranked[:3]], [oat["id"], pasta["id"], bar["id"]]
        )
        self.assertEqual(ranked[0]["usage_count"], 3)
        self.assertTrue(all(item["audit"] for item in ranked))
        self.assertEqual(catalog.get_product(oat["id"])["kcal"], 412)
        # A search still finds a duplicate outside its hits.
        hits = catalog.list_all_products("Barilla", audit=True)
        self.assertEqual(hits[0]["audit"][0]["with"]["id"], "off:8076800195057")
        self.assertEqual(catalog.list_all_products("Barilla")[0].get("audit"), None)

    def test_the_audit_sees_a_duplicate_beyond_the_listed_limit(self) -> None:
        catalog = self.library.product_catalog
        first = self.product("Skyr", brand="X")
        self.diary.log_product(first["id"], 100, "g")
        for number in range(3):
            self.product(f"Produkt {number}")
        twin = self.product("skyr", brand="x")
        # The one hit is cut by the limit; its twin is outside it and still found.
        listed = catalog.list_all_products("Skyr", limit=1, audit=True)
        self.assertEqual([first["id"]], [item["id"] for item in listed])
        duplicate = next(f for f in listed[0]["audit"] if f["kind"] == "duplicate")
        self.assertEqual(twin["id"], duplicate["with"]["id"])
        # An audited list without a search is the whole catalog.
        self.assertEqual(5, len(catalog.list_all_products(limit=2, audit=True)))
        self.assertEqual(2, len(catalog.list_all_products(limit=2)))

    def test_a_basis_without_mass_needs_five_kcal_besides_fifteen_percent(self) -> None:
        # 1 portion: 4 x 10 + 4 x 5 + 9 x 2 = 78 kcal; 15 % are 11.7.
        base = {
            "basis_unit": "portion",
            "basis_amount": 1,
            "carbs_g": 10,
            "protein_g": 5,
            "fat_g": 2,
        }
        self.assertIsNotNone(kcal_mismatch({**base, "kcal": 66}))
        # Macros of 16.5 kcal: 21 kcal is 27 % off but only 4.5 kcal, under the floor.
        small = {**base, "carbs_g": 2, "protein_g": 1, "fat_g": 0.5}
        self.assertIsNone(kcal_mismatch({**small, "kcal": 21}))
        self.assertIsNotNone(kcal_mismatch({**small, "kcal": 10}))

    def test_every_logged_basis_shape_names_its_products(self) -> None:
        # #3435: single product, database meal, composite (also a logged template).
        product = {"kind": "local_product", "product": {"id": "own-1"}}
        cases: list[tuple[dict[str, Any], set[str]]] = [
            (product, {"own-1"}),
            ({"kind": "database", "ingredients": [{"id": "off:1"}, {"id": "bls:2"}]},
             {"off:1", "bls:2"}),
            ({"kind": "composite", "components": [
                {"nutrition_basis": product},
                {"nutrition_basis": {"kind": "database", "food": {"id": "off:1"}}},
                {"nutrition_basis": {"kind": "estimate"}},
            ]}, {"own-1", "off:1"}),
            ({"kind": "manual"}, set()),
            ({"kind": "database", "ingredients": "broken"}, set()),
        ]  # fmt: skip
        for basis, expected in cases:
            with self.subTest(kind=basis["kind"]):
                self.assertEqual(basis_product_ids(basis), expected)

    def test_favorite_needs_a_known_product_and_a_boolean(self) -> None:
        product = self.product("Skyr")
        with self.assertRaises(AppError) as unknown:
            self.library.product_catalog.set_favorite("missing", True)
        self.assertEqual(unknown.exception.status, 404)
        for value in (1, "true", None):
            with self.subTest(value=value), self.assertRaises(AppError) as invalid:
                self.library.product_catalog.set_favorite(product["id"], value)
            self.assertEqual(invalid.exception.status, 400)

    def store_food(self, **per_100):
        food = {
            "id": "off:4000000000017",
            "name": "Apfelmus",
            "brands": "Hersteller",
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 50, "carbs_g": 11, "protein_g": 0.3, "fat_g": 0.1},
        }
        with self.manager.unit_of_work() as db:
            FoodDatabaseEntryRepository().upsert(
                db, {**food, "per_100": {**food["per_100"], **per_100}}, "2026-10-01"
            )
        return food["id"]

    def test_a_stored_database_food_is_a_favorite_that_re_checks_keep(self) -> None:
        catalog = self.library.product_catalog
        food_id = self.store_food()

        favorite = catalog.set_favorite(food_id, True)

        self.assertEqual(
            (favorite["favorite"], favorite["origin"]), (1, "open_food_facts")
        )
        self.store_food(kcal=55)
        self.assertEqual(
            [(p["id"], p["favorite"], p["kcal"]) for p in catalog.list_all_products()],
            [(food_id, 1, 55)],
        )
        self.assertEqual(catalog.set_favorite(food_id, False)["favorite"], 0)

    def test_a_stored_database_food_is_used_like_an_own_product(self) -> None:
        food_id = self.store_food()
        entry = self.diary.log_product(food_id, 200, "g")

        basis = entry["nutrition_basis"]
        self.assertEqual((entry["kcal"], entry["carbs_g"]), (100, 22))
        self.assertEqual(basis["kind"], "local_product")
        # The meal keeps the food's values and origin at that time.
        self.assertEqual(
            (basis["product"]["origin"], basis["product"]["kcal"]),
            ("open_food_facts", 50),
        )
        banana = self.product("Banane", kcal=90, carbs_g=20, protein_g=1, fat_g=0.3)
        updated = self.diary.add_product_to_meal(entry["id"], banana["id"], 100, "g")
        added = self.diary.add_product_to_meal(updated["id"], food_id, 100, "g")
        self.assertEqual(added["kcal"], 240)
        self.assertEqual(
            [c["name"] for c in added["nutrition_basis"]["components"]][1:],
            ["Banane", "Apfelmus"],
        )
        # A unit the food does not count in is refused.
        with self.assertRaises(AppError) as mismatch:
            self.diary.add_product_to_meal(entry["id"], food_id, 100, "ml")
        self.assertEqual(mismatch.exception.reason, "food_unit_mismatch")

    def test_adding_a_product_turns_a_single_product_meal_into_a_composite(
        self,
    ) -> None:
        skyr = self.product("Skyr")
        banana = self.product("Banane", kcal=90, carbs_g=20, protein_g=1, fat_g=0.3)
        entry = self.diary.log_product(skyr["id"], 200, "g")

        updated = self.diary.add_product_to_meal(entry["id"], banana["id"], 100, "g")

        self.assertEqual(updated["id"], entry["id"])
        self.assertEqual(updated["kcal"], 290)
        self.assertEqual(updated["carbs_g"], 40)
        basis = updated["nutrition_basis"]
        self.assertEqual(basis["kind"], "composite")
        self.assertEqual([c["name"] for c in basis["components"]][1], "Banane")
        self.assertEqual(len(basis["components"]), 2)
        self.assertIn("Banane", updated["description"])
        self.assertEqual(self.diary.get_meal(entry["id"])["kcal"], 290)

        again = self.diary.add_product_to_meal(entry["id"], banana["id"], 100, "g")
        self.assertEqual(len(again["nutrition_basis"]["components"]), 3)
        self.assertEqual(again["kcal"], 380)

    def test_an_estimated_meal_keeps_its_values_as_the_first_component(self) -> None:
        banana = self.product("Banane", kcal=90, carbs_g=20, protein_g=1, fat_g=0.3)
        entry = self.diary.log_meal(
            {
                "description": "Pasta",
                "kcal": 600,
                "carbs_g": 90,
                "protein_g": 20,
                "fat_g": 15,
                "source": "coach",
            }
        )
        updated = self.diary.add_product_to_meal(entry["id"], banana["id"], 50, "g")
        first = updated["nutrition_basis"]["components"][0]
        self.assertEqual(
            (first["kind"], first["name"], first["kcal"]), ("estimate", "Pasta", 600)
        )
        self.assertEqual(updated["kcal"], 645)
        self.assertEqual(updated["source"], "coach")

    def test_unknown_meal_archived_product_and_wrong_unit_change_nothing(self) -> None:
        skyr = self.product("Skyr")
        entry = self.diary.log_product(skyr["id"], 100, "g")
        before = self.diary.get_meal(entry["id"])
        with self.assertRaises(AppError) as missing:
            self.diary.add_product_to_meal("missing", skyr["id"], 100, "g")
        self.assertEqual(missing.exception.status, 404)
        with self.assertRaises(AppError):
            self.diary.add_product_to_meal(entry["id"], skyr["id"], 100, "ml")
        self.library.product_catalog.archive_product(skyr["id"])
        with self.assertRaises(AppError) as archived:
            self.diary.add_product_to_meal(entry["id"], skyr["id"], 100, "g")
        self.assertEqual(archived.exception.status, 409)
        self.assertEqual(self.diary.get_meal(entry["id"]), before)

    def test_wrapped_meal_keeps_sugar_and_salt_totals(self) -> None:
        skyr = self.product("Skyr", sugar_g=4, salt_g=0.1)
        banana = self.product("Banane", sugar_g=12, salt_g=0)
        entry = self.diary.log_product(skyr["id"], 250, "g")
        self.diary.add_product_to_meal(entry["id"], banana["id"], 100, "g")

        day = self.diary.sync_status.get_day_summary("2026-11-04")
        self.assertEqual(day["total_sugar_g"], 22)
        self.assertEqual(day["total_salt_g"], 0.2)

    def test_description_keeps_the_newest_product_within_the_limit(self) -> None:
        banana = self.product("Banane")
        entry = self.diary.log_meal(
            {"description": "x" * 500, "kcal": 100, "source": "manual"}
        )
        updated = self.diary.add_product_to_meal(entry["id"], banana["id"], 50, "g")
        self.assertEqual(len(updated["description"]), 500)
        self.assertTrue(updated["description"].endswith(" + Banane"))

    def test_default_listing_stays_most_recent_first(self) -> None:
        skyr = self.product("Skyr")
        self.product("Haferflocken")
        self.library.product_catalog.set_favorite(skyr["id"], True)
        self.assertEqual(
            [p["name"] for p in self.library.product_catalog.list_products()],
            ["Haferflocken", "Skyr"],
        )


if __name__ == "__main__":
    unittest.main()
