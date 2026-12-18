from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from nutrition_service_support import build_nutrition_services
from support import temp_database

from backend import change_history
from backend.backup.database import DatabaseBackupConfig, DatabaseBackupService
from backend.db.repositories import FoodDatabaseEntryRepository
from backend.errors import AppError
from backend.nutrition.food_database import FOUND_TTL_SECONDS, FoodDatabaseService
from backend.nutrition.photo import validate_packaging_extraction
from backend.providers.open_food_facts import product_size, project_product


class NutritionProductContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.manager = temp_database(
            self,
            path=Path(self.temporary.name) / "nutrition-products.db",
            schema=True,
        )
        self.off = Mock()
        self.food_database = Mock()
        self.food_database.lookup.return_value = {
            "ok": True,
            "foods": [
                {
                    "id": "off:4006381333999",
                    "name": "Synthetic cocoa powder",
                    "basis_unit": "g",
                    "per_100": {
                        "kcal": 250,
                        "protein_g": 20,
                        "fat_g": 5,
                        "carbs_g": 30,
                    },
                    "origins": {},
                }
            ],
            "source": "open_food_facts",
        }
        self.service = self.build_service()

    def build_service(self):
        self.diary, self.library = build_nutrition_services(
            self.manager,
            lambda: "2026-10-05T12:00:00+00:00",
            lambda: datetime(2026, 10, 5, 14, 0, tzinfo=UTC),
            food_database=self.food_database,
        )
        return self.library

    @staticmethod
    def product_payload(**changes):
        return {
            "barcode": "4006381333931",
            "name": "RheinNatur Bio Whey Protein Cocoa",
            "brand": "RheinNatur",
            "basis_amount": 100,
            "basis_unit": "g",
            "kcal": 376,
            "carbs_g": 8.0,
            "protein_g": 78.0,
            "fat_g": 5.5,
            "sugar_g": 4.0,
            "fiber_g": 2.0,
            "salt_g": 0.4,
            "source": "packaging_label",
            "source_url": "",
            "external_id": "",
            **changes,
        }

    def catalog_with_lookups(self, *foods):
        """The catalog over a real food database that a mocked lookup returned
        ``foods`` from: only those values can back a gap-fill origin."""
        self.food_database = FoodDatabaseService()
        catalog = self.build_service().product_catalog
        self.lookup(*foods)
        return catalog

    def lookup(self, *foods):
        with patch.object(
            self.food_database, "_search", return_value=(list(foods), "")
        ):
            self.food_database.lookup({"query": "synthetic"})

    @staticmethod
    def found_food(food_id, unit="g", **per_100):
        return {
            "id": food_id,
            "basis_amount": 100,
            "basis_unit": unit,
            "per_100": per_100,
        }

    def test_a_new_product_fills_its_gaps_from_stored_foods_of_its_ean(self):
        stored = {
            "id": "off:4006381333931",
            "name": "Synthetic whey",
            "brands": "",
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 380, "salt_g": 0.5},
        }
        with self.manager.unit_of_work() as db:
            FoodDatabaseEntryRepository().upsert(db, stored, "2026-10-01")

        saved = self.library.product_catalog.save_product(
            self.product_payload(id="off:4006381333931", salt_g=None)
        )

        # A new product never takes a stored food's id, and only its gaps fill.
        self.assertNotEqual(saved["id"], "off:4006381333931")
        self.assertEqual((saved["kcal"], saved["salt_g"]), (376, 0.5))
        self.assertEqual(
            saved["filled_fields"],
            {"salt_g": {"origin": "open_food_facts", "fetched_at": "2026-10-01"}},
        )
        reread = self.library.product_catalog.get_product(saved["id"])
        self.assertEqual(reread["salt_g"], 0.5)
        # An edit that empties a filled field keeps it empty and drops its origin.
        cleared = self.library.product_catalog.update_product(
            saved["id"], {"salt_g": None}
        )
        self.assertEqual((cleared["salt_g"], cleared["filled_fields"]), (None, {}))

    def test_saturated_fat_is_stored_empty_is_unknown_and_never_makes_a_product_incomplete(
        self,
    ):
        # #5045: from the label, per basis; unknown (None) is never 0 and its gap
        # is no gap of the product (the other core nutrients are all present).
        catalog = self.library.product_catalog
        plain = catalog.save_product(self.product_payload())
        self.assertIsNone(plain["saturated_fat_g"])
        self.assertEqual(catalog.list_incomplete_products(), [])
        saved = catalog.save_product(
            self.product_payload(barcode="4006381333948", saturated_fat_g="1,5")
        )
        self.assertEqual(saved["saturated_fat_g"], 1.5)
        self.assertEqual(catalog.get_product(saved["id"])["saturated_fat_g"], 1.5)
        # An edit without it keeps it, 0 is known, an empty field is unknown again.
        self.assertEqual(
            catalog.update_product(saved["id"], {"protein_g": 80.0})["saturated_fat_g"],
            1.5,
        )
        self.assertEqual(
            catalog.update_product(saved["id"], {"saturated_fat_g": 0})[
                "saturated_fat_g"
            ],
            0,
        )
        self.assertIsNone(
            catalog.update_product(saved["id"], {"saturated_fat_g": ""})[
                "saturated_fat_g"
            ]
        )
        for bad in (-1, 10001, "viel", True):
            with self.subTest(bad=bad), self.assertRaises(AppError) as caught:
                catalog.update_product(saved["id"], {"saturated_fat_g": bad})
            self.assertEqual(caught.exception.reason, "invalid_food_extraction")
        # A product missing a core value is still listed, without saturated fat as a gap.
        gappy = catalog.save_product(
            self.product_payload(barcode="4006381333955", sugar_g=None)
        )
        self.assertEqual(
            [
                (i["id"], i["missing_fields"])
                for i in catalog.list_incomplete_products()
            ],
            [(gappy["id"], ["sugar_g"])],
        )

    def test_a_new_product_takes_saturated_fat_from_the_stored_food_of_its_ean(self):
        stored = {
            "id": "off:4006381333931",
            "name": "Synthetic whey",
            "brands": "",
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 380, "saturated_fat_g": 2.5},
        }
        with self.manager.unit_of_work() as db:
            FoodDatabaseEntryRepository().upsert(db, stored, "2026-10-01")
        saved = self.library.product_catalog.save_product(self.product_payload())
        self.assertEqual((saved["kcal"], saved["saturated_fat_g"]), (376, 2.5))
        self.assertEqual(
            saved["filled_fields"],
            {
                "saturated_fat_g": {
                    "origin": "open_food_facts",
                    "fetched_at": "2026-10-01",
                }
            },
        )

    def test_incomplete_products_are_listed_and_only_their_empty_fields_filled(self):
        whey = "https://example.test/whey"
        catalog = self.catalog_with_lookups(
            self.found_food(
                "yazio:0a1b2c3d-0000-4000-8000-000000000001", "ml", salt_g=0.1
            ),
            self.found_food("yazio:0a1b2c3d-0000-4000-8000-000000000002", kcal=1),
        )
        self.food_database.remember_found(
            "web",
            [
                (field, value, 100, "g", whey)
                for field, value in (("fat_g", 5.5), ("salt_g", 0.4), ("protein_g", 1))
            ]
            + [("sugar_g", 4, 100, "ml", "https://example.test/a")]
            + [("fiber_g", 0.8, 100, "ml", "https://example.test/b")],
        )
        own = catalog.save_product(
            self.product_payload(barcode="4006381333931", fat_g=None, salt_g=None)
        )
        complete = catalog.save_product(
            self.product_payload(barcode="4006381333948", name="Complete")
        )
        stored = {
            "id": "yazio:0a1b2c3d-0000-4000-8000-000000000001",
            "name": "Synthetic oat drink",
            "brands": "Synthetic",
            "basis_amount": 100,
            "basis_unit": "ml",
            "per_100": {"kcal": 45, "carbs_g": 6.5, "protein_g": 1, "fat_g": 1.5},
        }
        twin = {**stored, "id": "off:4006381333931", "name": "Twin of the own EAN"}
        with self.manager.unit_of_work() as db:
            FoodDatabaseEntryRepository().upsert(db, stored, "2026-10-01")
            FoodDatabaseEntryRepository().upsert(db, twin, "2026-10-01")

        listed = catalog.list_incomplete_products()
        by_id = {item["id"]: item for item in listed}
        # The complete product and the food of the own product's EAN are absent.
        self.assertEqual(set(by_id), {own["id"], stored["id"]})
        self.assertEqual(by_id[own["id"]]["origin"], "own")
        self.assertEqual(by_id[own["id"]]["missing_fields"], ["fat_g", "salt_g"])
        self.assertEqual(by_id[own["id"]]["barcode"], "4006381333931")
        self.assertEqual(by_id[stored["id"]]["origin"], "yazio")
        self.assertEqual(
            by_id[stored["id"]]["missing_fields"], ["sugar_g", "fiber_g", "salt_g"]
        )
        self.assertEqual(by_id[stored["id"]]["basis_unit"], "ml")

        result = catalog.fill_product_gaps(
            [
                {
                    "id": own["id"],
                    # Known protein stays; fat and salt are empty.
                    "values": {"fat_g": 5.5, "salt_g": 0.4, "protein_g": 1},
                    "origin": "web",
                    "source_url": whey,
                },
                {"id": stored["id"], "values": {"salt_g": 0.1}, "origin": "yazio"},
                {"id": complete["id"], "values": {"kcal": 1}, "origin": "yazio"},
            ]
        )

        self.assertEqual(
            [item["id"] for item in result["changes"]], [own["id"], stored["id"]]
        )
        page = {"origin": "web", "source_url": whey}
        self.assertEqual(
            result["changes"][0]["written"],
            [
                {"field": "fat_g", "value": 5.5, **page},
                {"field": "salt_g", "value": 0.4, **page},
            ],
        )
        self.assertEqual(result["changes"][0]["skipped"], ["protein_g"])
        self.assertEqual(result["unchanged"][0]["skipped"], ["kcal"])
        filled = catalog.get_product(own["id"])
        self.assertEqual((filled["fat_g"], filled["protein_g"]), (5.5, 78.0))
        self.assertEqual(
            filled["filled_fields"]["salt_g"],
            {**page, "fetched_at": "2026-10-05T12:00:00+00:00"},
        )
        with self.manager.reader() as db:
            food = FoodDatabaseEntryRepository().get(db, stored["id"])
        self.assertEqual(food["per_100"]["salt_g"], 0.1)
        self.assertEqual(food["filled_fields"]["salt_g"]["origin"], "yazio")
        self.assertEqual(food["fetched_at"], "2026-10-01")
        self.assertEqual(
            [item["id"] for item in catalog.list_incomplete_products()], [stored["id"]]
        )
        # A second call finds nothing left to write.
        again = catalog.fill_product_gaps(
            [{"id": own["id"], "values": {"salt_g": 9}, "origin": "manual"}]
        )
        self.assertEqual(
            (again["ok"], again["status"], again["changes"]),
            (False, "unchanged", []),
        )
        self.assertEqual(again["unchanged"][0]["skipped"], ["salt_g"])
        self.assertEqual(catalog.get_product(own["id"])["salt_g"], 0.4)
        # Values from different web pages each name their own page.
        stored_fill = catalog.fill_product_gaps(
            [
                {
                    "id": stored["id"],
                    "values": {"sugar_g": 4, "fiber_g": 0.8},
                    "origin": "web",
                    "source_url": "https://example.test/a",
                    "source_urls": {"fiber_g": "https://example.test/b"},
                }
            ]
        )
        self.assertEqual(
            {
                item["field"]: item["source_url"]
                for item in stored_fill["changes"][0]["written"]
            },
            {"sugar_g": "https://example.test/a", "fiber_g": "https://example.test/b"},
        )
        # #5099: saturated fat counts as a gap only when asked; a web value the
        # athlete confirmed is saved as manual and keeps its page.
        self.assertNotIn(
            complete["id"], [item["id"] for item in catalog.list_incomplete_products()]
        )
        with_saturated = {
            item["id"]: item["missing_fields"]
            for item in catalog.list_incomplete_products(saturated_fat=True)
        }
        self.assertEqual(with_saturated[complete["id"]], ["saturated_fat_g"])
        confirmed = catalog.fill_product_gaps(
            [
                {
                    "id": complete["id"],
                    "values": {"saturated_fat_g": 1.2},
                    "origin": "manual",
                    "source_urls": {"saturated_fat_g": whey},
                }
            ]
        )
        self.assertEqual(
            confirmed["changes"][0]["written"],
            [
                {
                    "field": "saturated_fat_g",
                    "value": 1.2,
                    "origin": "manual",
                    "source_url": whey,
                }
            ],
        )
        self.assertEqual(
            catalog.get_product(complete["id"])["filled_fields"]["saturated_fat_g"][
                "source_url"
            ],
            whey,
        )
        # Edited, the value is the athlete's own: its page goes with the mark.
        catalog.save_product(
            {**catalog.get_product(complete["id"]), "saturated_fat_g": 1.5}
        )
        self.assertNotIn(
            "saturated_fat_g", catalog.get_product(complete["id"])["filled_fields"]
        )

    def test_the_next_page_of_gaps_skips_nothing_after_a_fill(self):
        # #5099 (Fable): a page starts behind the last product listed, so a
        # product filled between pages drops out without hiding the next one.
        catalog = self.library.product_catalog
        ids = [
            catalog.save_product(
                self.product_payload(barcode=None, name=name, fat_g=None)
            )["id"]
            for name in ("A gap", "B gap", "C gap")
        ]
        first = catalog.list_incomplete_products(1)
        self.assertEqual([item["id"] for item in first], ids[:1])
        catalog.fill_product_gaps(
            [{"id": ids[0], "values": {"fat_g": 1}, "origin": "manual"}]
        )
        following = catalog.list_incomplete_products(2, after=ids[0])
        self.assertEqual([item["id"] for item in following], ids[1:])
        # An unknown id starts from the top.
        self.assertEqual(
            [item["id"] for item in catalog.list_incomplete_products(5, after="gone")],
            ids[1:],
        )

    def store_foods(self, *foods):
        with self.manager.unit_of_work() as db:
            for food in foods:
                FoodDatabaseEntryRepository().upsert(db, food, "2026-10-01")

    @staticmethod
    def stored_food(food_id, name, brands="", **per_100):
        return {
            "id": food_id,
            "name": name,
            "brands": brands,
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 50, "carbs_g": 10, **per_100},
        }

    def test_the_merged_list_holds_own_products_and_stored_foods_by_name(self):
        catalog = self.library.product_catalog
        own = catalog.save_product(
            self.product_payload(name="Zebra Riegel", brand="Streifen")
        )
        archived = catalog.save_product(
            self.product_payload(name="Archiv", barcode="4006381333948")
        )
        catalog.archive_product(archived["id"])
        self.store_foods(
            self.stored_food("off:4000000000017", "apfelmus", "Hersteller"),
            {
                **self.stored_food(
                    "yazio:0a1b2c3d-0000-4000-8000-000000000001", "Banane"
                ),
                "barcode": "4000000000024",
            },
            # The food of the own product's EAN is listed as that product only.
            self.stored_food(f"off:{own['barcode']}", "Aaa Zwilling"),
            # An umlaut sorts with its vowel, not after Z.
            self.stored_food("off:4000000000031", "Äpfel getrocknet"),
            # The food of an archived product's EAN is listed again.
            self.stored_food("off:4006381333948", "Bohnen"),
        )

        listed = catalog.list_all_products()

        self.assertEqual(
            [item["name"] for item in listed],
            ["Äpfel getrocknet", "apfelmus", "Banane", "Bohnen", "Zebra Riegel"],
        )
        by_name = {item["name"]: item for item in listed}
        self.assertEqual(
            [(item["origin"], item["favorite"]) for item in listed],
            [
                ("open_food_facts", 0),
                ("open_food_facts", 0),
                ("yazio", 0),
                ("open_food_facts", 0),
                ("own", 0),
            ],
        )
        self.assertEqual(by_name["apfelmus"]["fetched_at"], "2026-10-01")
        self.assertIsNone(by_name["Zebra Riegel"]["fetched_at"])
        self.assertEqual(
            by_name["apfelmus"]["missing_fields"],
            ["protein_g", "fat_g", "sugar_g", "fiber_g", "salt_g"],
        )
        self.assertEqual(by_name["Zebra Riegel"]["missing_fields"], [])
        self.assertEqual(by_name["apfelmus"]["filled_fields"], {})
        for query, expected in (
            ("riegel", ["Zebra Riegel"]),
            ("streifen", ["Zebra Riegel"]),
            ("HERSTELLER apfel", ["apfelmus"]),
            ("4000000000024", ["Banane"]),
            (own["barcode"], ["Zebra Riegel"]),
            ("Bananen", ["Banane"]),
            ("Archiv", []),
            ("  ", []),
            ("nichts", []),
        ):
            with self.subTest(query=query):
                self.assertEqual(
                    [item["name"] for item in catalog.list_all_products(query)],
                    expected,
                )
        # The default own-product list is unchanged: no stored food, no EAN search.
        self.assertEqual([p["name"] for p in catalog.list_products()], ["Zebra Riegel"])
        self.assertEqual(catalog.list_products(query=own["barcode"]), [])

    def test_editing_a_stored_database_food_marks_its_values_as_the_athletes_own(self):
        catalog = self.library.product_catalog
        food_id = "off:4000000000017"
        self.store_foods(self.stored_food(food_id, "Apfelmus", "Hersteller"))
        edit = {"kcal": 52, "salt_g": 0.1, "carbs_g": 10}

        with change_history.collect_changes() as changes:
            edited = catalog.update_product(food_id, edit)

        # It stays the database entry; only the nutrient values change.
        self.assertEqual(
            [edited[key] for key in ("origin", "name", "barcode", "kcal", "salt_g")],
            ["open_food_facts", "Apfelmus", "4000000000017", 52, 0.1],
        )
        manual = {"origin": "manual", "fetched_at": "2026-10-05T12:00:00+00:00"}
        self.assertEqual(edited["filled_fields"], {"kcal": manual, "salt_g": manual})
        self.assertEqual(edited["fetched_at"], "2026-10-01")
        self.assertEqual(
            [(c["action"], c["entity_type"]) for c in changes],
            [("update", "food_database_entry")],
        )
        # An unchanged payload records nothing; an emptied value loses its mark.
        with change_history.collect_changes() as again:
            catalog.update_product(food_id, edit)
        self.assertEqual(again, [])
        cleared = catalog.update_product(food_id, {"salt_g": None})
        self.assertEqual(
            (cleared["salt_g"], list(cleared["filled_fields"])), (None, ["kcal"])
        )

    def test_invalid_edits_of_a_stored_database_food_change_nothing(self):
        catalog = self.library.product_catalog
        food_id = "off:4000000000017"
        self.store_foods(self.stored_food(food_id, "Apfelmus"))
        before = catalog.get_product(food_id)
        for label, payload in (
            ("negative", {"kcal": -1}),
            ("not a number", {"kcal": "viel"}),
            ("too large", {"salt_g": 10000.5}),
            ("boolean", {"fat_g": True}),
            ("one bad value rejects all", {"kcal": 60, "salt_g": -2}),
            # Name, brand, EAN and basis belong to the database: no silent drop.
            ("name", {"name": "Neuer Name", "kcal": 60}),
            ("basis", {"basis_unit": "ml"}),
            ("archived", {"status": "archived"}),
            # A size counts in the basis unit, with an amount over 0 (#4440).
            ("size in another unit", {"portion_amount": 250, "portion_unit": "ml"}),
            ("size without unit", {"package_amount": 500}),
            ("size of 0", {"portion_amount": 0, "portion_unit": "g"}),
            # Caffeine belongs to an own product (#4930).
            ("caffeine", {"caffeine_mg": 80}),
        ):
            with self.subTest(label), self.assertRaises(AppError) as raised:
                catalog.update_product(food_id, payload)
            self.assertEqual(raised.exception.status, 400)
        self.assertEqual(catalog.get_product(food_id), before)
        # Checked like an own product: German spelling counts, unchanged fields pass.
        edited = catalog.update_product(
            food_id, {"name": before["name"], "kcal": "61,5"}
        )
        self.assertEqual(edited["kcal"], 61.5)
        self.assertNotEqual(edited["updated_at"], before["updated_at"])

    def test_invalid_gap_fills_are_rejected_without_a_write(self):
        catalog = self.catalog_with_lookups(self.found_food("bls:C1", fat_g=5))
        self.food_database.remember_found(
            "web", [("fat_g", 5, 100, "g", "https://example.test/a")]
        )
        own = catalog.save_product(
            self.product_payload(fat_g=None, salt_g=None, kcal=None)
        )
        base = {"id": own["id"], "values": {"fat_g": 5}, "origin": "bls"}
        unbacked = "Kein Suchergebnis belegt"
        for label, item, reason in (
            ("unknown id", {**base, "id": "missing"}, "Produkt nicht gefunden."),
            ("non-core field", {**base, "values": {"name": 5}}, "name"),
            ("negative", {**base, "values": {"fat_g": -1}}, "fat_g"),
            ("too large", {**base, "values": {"fat_g": 1000.5}}, "fat_g"),
            ("energy", {**base, "values": {"kcal": 9001}}, "kcal"),
            ("not finite", {**base, "values": {"fat_g": float("nan")}}, "fat_g"),
            ("text", {**base, "values": {"fat_g": "5"}}, "fat_g"),
            ("boolean", {**base, "values": {"fat_g": True}}, "fat_g"),
            ("empty", {**base, "values": {}}, "values"),
            ("origin", {**base, "origin": "guess"}, "origin"),
            ("web without page", {**base, "origin": "web"}, "source_url"),
            (
                "web with other scheme",
                {**base, "origin": "web", "source_url": "file:///x"},
                "source_url",
            ),
            (
                "one bad field rejects the item",
                {**base, "values": {"fat_g": 5, "salt_g": -2}},
                "salt_g",
            ),
            ("not an object", "fat_g", "Objekt"),
            (
                "no lookup returned it",
                {**base, "origin": "open_food_facts", "values": {"fat_g": 99}},
                f"{unbacked} fat_g aus open_food_facts",
            ),
            ("another value", {**base, "values": {"fat_g": 6}}, unbacked),
            ("another origin", {**base, "origin": "yazio"}, unbacked),
            (
                "another page",
                {**base, "origin": "web", "source_url": "https://example.test/b"},
                unbacked,
            ),
            (
                "one unbacked field rejects the item",
                {**base, "values": {"fat_g": 5, "salt_g": 1}},
                f"{unbacked} salt_g",
            ),
            (
                "above the basis",
                {**base, "origin": "manual", "values": {"salt_g": 101}},
                "unplausibel",
            ),
            (
                "more energy than pure fat",
                {**base, "origin": "manual", "values": {"kcal": 1000}},
                "unplausibel",
            ),
        ):
            with self.subTest(label):
                result = catalog.fill_product_gaps([item])
                self.assertEqual(result["changes"], [])
                self.assertIn(reason, result["unchanged"][0]["rejected"])
        stored = catalog.get_product(own["id"])
        self.assertEqual((stored["fat_g"], stored["salt_g"]), (None, None))
        for items in ([], "x", [base] * 26):
            with self.subTest(items=items), self.assertRaises(AppError):
                catalog.fill_product_gaps(items)
        # An archived product is no longer the athlete's, so it is not filled.
        catalog.archive_product(own["id"])
        self.assertEqual(
            catalog.fill_product_gaps([base])["unchanged"][0]["rejected"],
            "Produkt nicht gefunden.",
        )

    def test_a_gap_fill_origin_needs_a_lookup_that_returned_the_value(self):
        catalog = self.catalog_with_lookups(
            self.found_food("bls:C1", fat_g=4, kcal=200)
        )
        half = catalog.save_product(
            self.product_payload(basis_amount=50, kcal=None, fat_g=None, salt_g=None)
        )
        item = {"id": half["id"], "values": {"fat_g": 2, "kcal": 100}, "origin": "bls"}

        def written(items):
            changes = catalog.fill_product_gaps(items)["changes"][0]["written"]
            return [(w["field"], w["origin"]) for w in changes]

        # A value of the lookup, scaled to the product's own basis, keeps its origin.
        self.assertEqual(written([item]), [("fat_g", "bls"), ("kcal", "bls")])
        # The athlete's own value carries no database origin and needs no lookup.
        manual = {**item, "values": {"salt_g": 0.4}, "origin": "manual"}
        self.assertEqual(written([manual]), [("salt_g", "manual")])
        filled = catalog.get_product(half["id"])["filled_fields"]
        self.assertEqual(filled["salt_g"]["origin"], "manual")
        # A known field is only skipped; its value needs no backing (review).
        partial = catalog.save_product(
            self.product_payload(barcode="4006381333962", fat_g=None)
        )
        known = catalog.fill_product_gaps(
            [
                {
                    "id": partial["id"],
                    "values": {"protein_g": 99, "fat_g": 4},
                    "origin": "bls",
                }
            ]
        )
        self.assertEqual(known["changes"][0]["skipped"], ["protein_g"])
        self.assertEqual(catalog.get_product(partial["id"])["fat_g"], 4)
        # A dense liquid weighs up to two grams per millilitre.
        syrup = catalog.save_product(
            self.product_payload(
                barcode="4006381333955", basis_unit="ml", carbs_g=None, kcal=None
            )
        )
        self.assertEqual(
            written(
                [{"id": syrup["id"], "values": {"carbs_g": 115}, "origin": "manual"}]
            ),
            [("carbs_g", "manual")],
        )

        # After an hour the lookup no longer backs an origin.
        other = catalog.save_product(
            self.product_payload(barcode="4006381333948", fat_g=None, salt_g=None)
        )
        with patch("backend.nutrition.food_database.time.monotonic") as clock:
            clock.return_value = FOUND_TTL_SECONDS + 1e9
            result = catalog.fill_product_gaps(
                [{**item, "id": other["id"], "values": {"fat_g": 4}}]
            )
        self.assertEqual(result["changes"], [])
        self.assertIn("Kein Suchergebnis", result["unchanged"][0]["rejected"])
        self.assertIsNone(catalog.get_product(other["id"])["fat_g"])

    def test_confirmed_product_is_persistent_and_can_be_archived(self):
        saved = self.library.product_catalog.save_product(self.product_payload())

        self.assertTrue(saved["id"])
        self.assertEqual(saved["barcode"], "4006381333931")
        self.assertEqual(saved["source"], "packaging_label")
        self.assertEqual(saved["status"], "active")
        self.assertEqual(
            self.library.product_catalog.get_product(saved["id"])["name"], saved["name"]
        )
        self.assertEqual(
            self.library.product_catalog.list_products(barcode="4006381333931")[0][
                "id"
            ],
            saved["id"],
        )

        updated = self.library.product_catalog.update_product(
            saved["id"], {"protein_g": 80.0}
        )
        self.assertEqual(updated["protein_g"], 80.0)
        self.assertEqual(
            self.library.product_catalog.get_product(saved["id"])["protein_g"], 80.0
        )

        archived = self.library.product_catalog.archive_product(saved["id"])
        self.assertEqual(archived["status"], "archived")
        self.assertEqual(
            self.library.product_catalog.list_products(barcode="4006381333931"), []
        )
        self.assertEqual(
            self.library.product_catalog.list_products(
                barcode="4006381333931", include_archived=True
            )[0]["status"],
            "archived",
        )

    def test_archived_products_cannot_be_calculated_or_logged(self):
        catalog = self.library.product_catalog
        product = catalog.save_product(
            self.product_payload(name="Synthetic whey", brand="Synthetic")
        )
        catalog.archive_product(product["id"])

        for operation in (
            lambda: catalog.calculate_product(product["id"], 50, "g"),
            lambda: self.diary.log_product(product["id"], 50, "g"),
        ):
            with (
                self.subTest(operation=operation),
                self.assertRaises(AppError) as caught,
            ):
                operation()
            self.assertEqual(caught.exception.reason, "nutrition_product_archived")

    def test_product_edit_keeps_extraction_confidence(self):
        saved = self.library.product_catalog.save_product(
            self.product_payload(confidence=0.8)
        )
        self.assertEqual(saved["extraction_confidence"], 0.8)

        updated = self.library.product_catalog.update_product(
            saved["id"], {"protein_g": 80.0}
        )

        self.assertEqual(updated["extraction_confidence"], 0.8)
        self.assertEqual(
            self.library.product_catalog.get_product(saved["id"])[
                "extraction_confidence"
            ],
            0.8,
        )

    def test_product_amount_accepts_a_comma_decimal(self):
        saved = self.library.product_catalog.save_product(self.product_payload())

        result = self.library.product_catalog.calculate_product(
            saved["id"], "12,5", "g"
        )

        self.assertEqual(result["amount"], 12.5)
        with self.assertRaises(AppError):
            self.library.product_catalog.calculate_product(saved["id"], "1,200", "g")

    def test_product_for_a_past_day_has_no_invented_time(self):
        saved = self.library.product_catalog.save_product(self.product_payload())

        entry = self.diary.log_product(saved["id"], 50, "g", meal_date="2026-10-01")

        self.assertIs(entry["logged_time_known"], False)
        self.assertEqual(entry["meal_type"], "snack")
        self.assertEqual(entry["logged_at"], "2026-10-01T12:00:00")

    def test_barcode_lookup_prefers_local_product_and_never_calls_remote(self):
        saved = self.library.product_catalog.save_product(self.product_payload())

        result = self.library.product_catalog.lookup_product(
            {"barcode": "4006381333931"}
        )

        self.assertEqual(result["source"], "local")
        self.assertEqual(result["foods"][0]["id"], saved["id"])
        self.food_database.lookup.assert_not_called()

    def test_precise_label_values_survive_save_and_consumption_snapshot(self):
        saved = self.library.product_catalog.save_product(
            self.product_payload(sugar_g=4.1234, fiber_g=0.05, salt_g=0.03)
        )
        reloaded = self.library.product_catalog.get_product(saved["id"])
        self.assertEqual(reloaded["sugar_g"], 4.1234)
        self.assertEqual(reloaded["fiber_g"], 0.05)
        self.assertEqual(reloaded["salt_g"], 0.03)
        entry = self.diary.log_product(saved["id"], 100, "g")
        self.assertEqual(entry["nutrition_basis"]["product"]["salt_g"], 0.03)

    def test_text_lookup_matches_saved_product_by_words_in_any_order(self):
        saved = self.library.product_catalog.save_product(self.product_payload())

        result = self.library.product_catalog.lookup_product(
            {"query": "rheinnatur cocoa whey"}
        )

        self.assertEqual(result["source"], "local")
        self.assertEqual(result["foods"][0]["id"], saved["id"])
        self.assertEqual(
            self.library.product_catalog.list_products(query="Whey Vanilla"), []
        )
        self.food_database.lookup.assert_not_called()

    def test_text_search_treats_wildcards_literally_and_blank_queries_match_nothing(
        self,
    ):
        self.library.product_catalog.save_product(self.product_payload())

        for query in ("   ", "%", "_", "whey %"):
            with self.subTest(query=query):
                self.assertEqual(
                    self.library.product_catalog.list_products(query=query), []
                )

    def test_short_search_words_must_start_a_word(self):
        self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Reisnudeln mit Brokkoli")
        )
        self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Bio Eier")
        )
        self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Hof-Eier")
        )

        names = {
            p["name"] for p in self.library.product_catalog.list_products(query="Ei")
        }

        self.assertEqual(names, {"Bio Eier", "Hof-Eier"})
        self.assertEqual(
            self.library.product_catalog.list_products(query="Ei Brokkoli"), []
        )
        self.assertEqual(
            len(self.library.product_catalog.list_products(query="nudeln brokkoli")), 1
        )

    def test_search_finds_an_own_product_by_any_whole_word_and_one_wrong_letter(self):
        # #4992: "Gouda" and "Geschmack" find the product whether its name is
        # hyphenated or not; "Gauda" (one wrong letter in a five-letter word) too.
        for name in ("Gouda Geschmack", "Gouda-Geschmack"):
            saved = self.library.product_catalog.save_product(
                self.product_payload(barcode=None, name=name, brand="Violife")
            )
            for query in ("Gouda", "gouda", "Geschmack", "Violife", "Gauda", "Gouad"):
                with self.subTest(name=name, query=query):
                    result = self.library.product_catalog.lookup_product(
                        {"query": query}, online_fallback=False
                    )
                    self.assertEqual([p["name"] for p in result["foods"]], [name])
            self.library.product_catalog.archive_product(saved["id"])
        self.assertEqual(
            self.library.product_catalog.list_products(query="Goudas Käse"), []
        )

    def test_search_tolerates_plurals_umlauts_and_typos_but_needs_every_word(self):
        self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Champignon braun", brand=None)
        )
        self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Hüttenkäse", brand="Milsani")
        )
        self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Zucchini", brand=None)
        )
        self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Haferflocken", brand=None)
        )

        for query, name in (
            # A partial word still finds the saved product (#4465).
            ("Hafer", "Haferflocken"),
            ("Champignons braun", "Champignon braun"),
            ("HÜTTENKÄSE", "Hüttenkäse"),
            ("Huettenkase milsani", "Hüttenkäse"),
            ("zuccini", "Zucchini"),
        ):
            with self.subTest(query=query):
                result = self.library.product_catalog.lookup_product({"query": query})
                self.assertEqual(result["source"], "local")
                self.assertEqual([p["name"] for p in result["foods"]], [name])
        self.food_database.lookup.assert_not_called()
        # A word the product lacks leaves the search to the food database.
        self.assertEqual(
            self.library.product_catalog.list_products(query="Champignons roh"), []
        )
        # Letters across a word boundary are no word: "Glutenfrei Salzstangen"
        # and "Erdbeer" by "Eisberg" do not contain "Reis".
        self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Glutenfrei Salzstangen")
        )
        self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Erdbeer", brand="Eisberg")
        )
        self.assertEqual(self.library.product_catalog.list_products(query="Reis"), [])

    def test_search_ignores_separators_around_words(self):
        self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Haferflocken Banane", brand=None)
        )
        self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Müsli", brand="Bio")
        )

        for query, name in (
            ("Haferflocken, Banane", "Haferflocken Banane"),
            ("Müsli (Bio)", "Müsli"),
            ("Banane!", "Haferflocken Banane"),
        ):
            with self.subTest(query=query):
                names = [
                    p["name"]
                    for p in self.library.product_catalog.list_products(query=query)
                ]
                self.assertEqual(names, [name])
        self.assertEqual(self.library.product_catalog.list_products(query="( - )"), [])

    def test_unknown_barcode_falls_back_to_food_database_and_labels_source(self):
        result = self.library.product_catalog.lookup_product(
            {"barcode": "4006381333999"}
        )

        self.assertEqual(result["source"], "open_food_facts")
        self.assertEqual(result["foods"][0]["id"], "off:4006381333999")
        self.food_database.lookup.assert_called_once_with({"barcode": "4006381333999"})

    def test_online_search_adds_database_hits_to_a_matching_own_product(self):
        # #4951: the plain lookup answers from the own products without a provider
        # call; "Online suchen" asks the databases although an own product matches.
        saved = self.library.product_catalog.save_product(
            self.product_payload(barcode=None, name="Haferflocken Fixture", brand=None)
        )
        off_hit = {
            "id": "off:4006381333999",
            "name": "Synthetic Haferflocken",
            "brands": "",
            "source": "Open Food Facts",
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 380.0, "carbs_g": 7.0, "protein_g": 80.0, "fat_g": 5.0},
        }
        self.off.search.return_value = [off_hit]
        _diary, library = build_nutrition_services(
            self.manager,
            lambda: "2026-10-05T12:00:00+00:00",
            lambda: datetime(2026, 10, 5, 14, 0, tzinfo=UTC),
            food_database=FoodDatabaseService(self.off),
        )
        catalog = library.product_catalog

        plain = catalog.lookup_product({"query": "haferflocken"}, online_fallback=False)
        self.assertEqual([food["id"] for food in plain["foods"]], [saved["id"]])
        self.assertIs(plain["local"], True)
        self.off.search.assert_not_called()
        # No own match: still no provider call without the tap.
        nothing = catalog.lookup_product({"query": "quark"}, online_fallback=False)
        self.assertEqual((nothing["foods"], nothing["local"]), ([], True))
        self.off.search.assert_not_called()

        online = catalog.lookup_product({"query": "haferflocken"}, online=True)
        ids = [food["id"] for food in online["foods"]]
        self.assertIn("off:4006381333999", ids)
        self.assertTrue(any(i.startswith("bls:") for i in ids))
        self.assertNotIn(saved["id"], ids)
        self.assertEqual(online["failed_sources"], [])
        self.assertIs(online["local"], False)
        self.off.search.assert_called_once_with("haferflocken")

    def test_default_lookup_still_asks_the_databases_after_a_local_miss(self):
        # The MCP lookup_food path keeps its behaviour (#4951 adds no argument).
        result = self.library.product_catalog.lookup_product({"query": "quark"})

        self.assertIs(result["local"], False)
        self.food_database.lookup.assert_called_once_with({"query": "quark"})

    def test_packaging_extraction_returns_candidate_only_until_confirmation(self):
        candidate = validate_packaging_extraction(
            {
                "name": "RheinNatur Whey",
                "brand": "RheinNatur",
                "barcode": "4006381333931",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 376,
                "carbs_g": 8,
                "protein_g": 78,
                "fat_g": 5.5,
                "confidence": 0.96,
                "image": "must-not-be-accepted-or-persisted",
            }
        )

        self.assertTrue(candidate["ok"])
        self.assertTrue(candidate["requires_confirmation"])
        self.assertEqual(candidate["provenance"], "packaging_label")
        self.assertNotIn("image", candidate["candidate"])
        self.assertEqual(self.library.product_catalog.list_products(), [])

    def test_grouped_thousands_become_unknown_while_other_fields_extract(self):
        for kcal in ("1,200", "1.200"):
            candidate = {
                "name": "Synthetic whey",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": kcal,
                "carbs_g": "1,200",
                "sugar_g": "1.200",
                "fat_g": "5,5",
                "protein_g": 78,
            }
            with self.subTest(kcal=kcal):
                result = validate_packaging_extraction(candidate)["candidate"]
                self.assertIsNone(result["kcal"])
                self.assertIsNone(result["carbs_g"])
                self.assertEqual(
                    (result["sugar_g"], result["fat_g"], result["protein_g"]),
                    (1.2, 5.5, 78),
                )

    def test_packaging_extraction_rejects_invalid_or_estimated_values(self):
        for payload in (
            {"name": "", "basis_amount": 100, "basis_unit": "g", "kcal": 100},
            {"name": "Product", "basis_amount": 0, "basis_unit": "g", "kcal": 100},
            {
                "name": "Product",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": "not-a-number",
            },
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError):
                validate_packaging_extraction(payload)
        with self.assertRaises(AppError):
            self.library.product_catalog.save_product(
                self.product_payload(source="coach")
            )

    def test_product_nutrients_are_snapshotted_when_consumed(self):
        saved = self.library.product_catalog.save_product(self.product_payload())
        entry = self.diary.log_product(saved["id"], 50, "g")
        self.assertEqual(entry["kcal"], 188)
        self.assertEqual(entry["protein_g"], 39)
        self.assertEqual(entry["nutrition_basis"]["kind"], "local_product")

        self.library.product_catalog.update_product(
            saved["id"], {"kcal": 400, "protein_g": 82}
        )

        fetched = self.diary.get_meal(entry["id"])
        self.assertEqual(fetched["kcal"], 188)
        self.assertEqual(fetched["protein_g"], 39)
        self.assertEqual(fetched["nutrition_basis"]["product"]["kcal"], 376)

    def test_product_calculation_preserves_unknown_nutrients_and_does_not_convert_units(
        self,
    ):
        saved = self.library.product_catalog.save_product(
            self.product_payload(basis_unit="ml", carbs_g=None, protein_g=None)
        )

        result = self.library.product_catalog.calculate_product(saved["id"], 250, "ml")

        self.assertEqual(result["kcal"], 940)
        self.assertIsNone(result["carbs_g"])
        self.assertIsNone(result["protein_g"])
        with self.assertRaises(AppError):
            self.library.product_catalog.calculate_product(saved["id"], 250, "g")

    def test_portion_and_package_are_stored_and_refused_in_another_unit(self):
        catalog = self.library.product_catalog
        sizes = ("portion_amount", "portion_unit", "package_amount", "package_unit")
        saved = catalog.save_product(
            self.product_payload(
                portion_amount="30",
                portion_unit="g",
                package_amount=450,
                package_unit="g",
            )
        )
        self.assertEqual([saved[key] for key in sizes], [30.0, "g", 450.0, "g"])
        # An edit without the sizes keeps them; an empty size clears it.
        kept = catalog.update_product(saved["id"], {"protein_g": 80.0})
        self.assertEqual([kept[key] for key in sizes], [30.0, "g", 450.0, "g"])
        cleared = catalog.update_product(
            saved["id"], {"package_amount": None, "package_unit": None}
        )
        self.assertEqual([cleared[key] for key in sizes], [30.0, "g", None, None])
        for changes in (
            {"portion_amount": 30, "portion_unit": "ml"},  # not the basis unit
            {"portion_amount": 0, "portion_unit": "g"},
            {"portion_amount": "viel", "portion_unit": "g"},
            {"portion_amount": None, "portion_unit": "g"},
            {"package_amount": 450, "package_unit": None},
            {"package_amount": 450, "package_unit": "kg"},
            # A product counted per portion takes no size.
            {
                "basis_unit": "portion",
                "basis_amount": 1,
                "portion_amount": 30,
                "portion_unit": "g",
            },
        ):
            with (
                self.subTest(changes=changes),
                self.assertRaises(AppError) as caught,
            ):
                catalog.update_product(saved["id"], changes)
            self.assertEqual(caught.exception.reason, "invalid_product_size")
        self.assertEqual(
            [catalog.get_product(saved["id"])[key] for key in sizes],
            [30.0, "g", None, None],
        )
        # A new basis unit drops the sizes, which counted in the old one.
        moved = catalog.update_product(saved["id"], {"basis_unit": "ml"})
        self.assertEqual([moved[key] for key in sizes], [None] * 4)

    def test_caffeine_is_optional_stored_in_details_and_checked(self):
        # #4930: mg per basis from the label; unknown (None) is never 0.
        catalog = self.library.product_catalog
        plain = catalog.save_product(self.product_payload())
        self.assertIsNone(plain["caffeine_mg"])
        saved = catalog.save_product(
            self.product_payload(barcode="4006381333948", caffeine_mg="32,5")
        )
        self.assertEqual(saved["caffeine_mg"], 32.5)
        self.assertEqual(catalog.get_product(saved["id"])["caffeine_mg"], 32.5)
        with self.manager.reader() as db:
            raw = db.execute(
                "SELECT details FROM nutrition_products WHERE id=?", (saved["id"],)
            ).fetchone()["details"]
        self.assertEqual(json.loads(raw), {"caffeine_mg": 32.5})
        # An edit without the value keeps it; 0 is a known value; null empties it.
        self.assertEqual(
            catalog.update_product(saved["id"], {"protein_g": 80.0})["caffeine_mg"],
            32.5,
        )
        self.assertEqual(
            catalog.update_product(saved["id"], {"caffeine_mg": 0})["caffeine_mg"], 0
        )
        emptied = catalog.update_product(saved["id"], {"caffeine_mg": None})
        self.assertIsNone(emptied["caffeine_mg"])
        for bad in (-1, 1000.5, "viel", True):
            with self.subTest(bad=bad), self.assertRaises(AppError) as caught:
                catalog.update_product(saved["id"], {"caffeine_mg": bad})
            self.assertEqual(caught.exception.reason, "invalid_food_extraction")
        self.assertEqual(
            catalog.update_product(saved["id"], {"caffeine_mg": 1000})["caffeine_mg"],
            1000,
        )

    def test_a_caffeine_change_is_recorded_and_undone(self):
        catalog = self.library.product_catalog
        saved = catalog.save_product(self.product_payload(caffeine_mg=40))
        with change_history.collect_changes() as changes:
            catalog.update_product(saved["id"], {"caffeine_mg": 75})
        self.assertEqual(len(changes), 1)
        with self.manager.reader() as db:
            diff = db.execute(
                "SELECT diff FROM change_history WHERE entity_id=? AND action='update'",
                (saved["id"],),
            ).fetchone()["diff"]
        self.assertEqual(
            json.loads(diff)["fields"], {"caffeine_mg": {"before": 40, "after": 75}}
        )
        with self.manager.unit_of_work() as db:
            restored = catalog.restore_in_transaction(
                db, saved["id"], catalog.get_product(saved["id"]), {"caffeine_mg": 40}
            )
        self.assertEqual(restored["caffeine_mg"], 40)
        self.assertEqual(catalog.get_product(saved["id"])["caffeine_mg"], 40)

    def test_a_portion_or_package_counts_its_stored_amount(self):
        catalog = self.library.product_catalog
        saved = catalog.save_product(
            self.product_payload(portion_amount=30, portion_unit="g")
        )
        portion = catalog.calculate_product(saved["id"], 1, "portion")
        self.assertEqual((portion["amount"], portion["unit"]), (30.0, "g"))
        self.assertEqual(portion["kcal"], 112.8)
        # Without a stored package, "package" is no amount of this product.
        for calculate in (
            lambda: catalog.calculate_product(saved["id"], 1, "package"),
            lambda: catalog.calculate_components(
                [{"kind": "local_product", "product_id": saved["id"], "amount": 1, "unit": "package"}]
            ),
        ):  # fmt: skip
            with self.assertRaises(AppError) as caught:
                calculate()
            self.assertEqual(caught.exception.reason, "product_size_missing")
        catalog.update_product(
            saved["id"], {"package_amount": 450, "package_unit": "g"}
        )
        meal = catalog.calculate_components(
            [
                {"kind": "local_product", "product_id": saved["id"], "amount": 1, "unit": "portion"},
                {"kind": "local_product", "product_id": saved["id"], "amount": 0.5, "unit": "package"},
            ]
        )  # fmt: skip
        self.assertEqual(
            [
                (item["amount"], item["unit"])
                for item in meal["nutrition_basis"]["components"]
            ],
            [(30.0, "g"), (225.0, "g")],
        )
        self.assertEqual(meal["kcal"], round(376 * 2.55))

    def test_a_proposal_keeps_only_the_sizes_in_the_basis_unit(self):
        candidate = validate_packaging_extraction(
            {
                "name": "Synthetic skyr",
                "basis_amount": 100,
                "basis_unit": "g",
                "portion_amount": "150",
                "portion_unit": "g",
                "package_amount": 1,
                "package_unit": "ml",
            }
        )["candidate"]
        self.assertEqual(
            [candidate[key] for key in ("portion_amount", "portion_unit", "package_amount", "package_unit")],
            [150.0, "g", None, None],
        )  # fmt: skip

    def test_open_food_facts_serving_and_package_become_sizes_in_the_basis_unit(self):
        for amount, unit, text, basis, expected in (
            (30, "g", "1 Riegel (30 g)", "g", (30.0, "g")),
            (None, None, "30 g", "g", (30.0, "g")),
            (None, None, "0,5 l", "ml", (500.0, "ml")),
            (None, None, "1 kg", "g", (1000.0, "g")),
            (None, None, "33 cl", "ml", (330.0, "ml")),
            # Not plain g or ml, another unit than the basis, or no basis.
            (None, None, "1 Riegel (30 g)", "g", (None, None)),
            (None, None, "6 x 0,33 l", "ml", (None, None)),
            (250, "ml", "", "g", (None, None)),
            (30, "g", "", None, (None, None)),
            (0, "g", "", "g", (None, None)),
        ):
            with self.subTest(text=text, unit=unit, basis=basis):
                self.assertEqual(product_size(amount, unit, text, basis), expected)
        food = project_product(
            {
                "code": "4006381333999",
                "product_name": "Synthetic skyr",
                "nutrition_data_per": "100g",
                "nutriments": {"energy-kcal_100g": 63},
                "serving_size": "150 g",
                "quantity": "450 g",
            }
        )
        self.assertEqual(
            [food[key] for key in ("portion_amount", "portion_unit", "package_amount", "package_unit")],
            [150.0, "g", 450.0, "g"],
        )  # fmt: skip

    def test_database_backup_contains_confirmed_products(self):
        self.library.product_catalog.save_product(self.product_payload())
        config = DatabaseBackupConfig(
            database_path=self.manager.path,
            data_dir=Path(self.temporary.name),
            maximum_bytes=1_000_000,
            minimum_free_bytes=1,
            time_limit_seconds=10,
            monotonic=lambda: 0.0,
            disk_usage=lambda _path: SimpleNamespace(free=2_000_000),
        )

        backup = DatabaseBackupService(self.manager, config, Mock()).read_bytes()
        backup_path = Path(self.temporary.name) / "nutrition-products-backup.db"
        backup_path.write_bytes(backup)
        try:
            snapshot = sqlite3.connect(backup_path)
            try:
                row = snapshot.execute(
                    "SELECT barcode, name, source FROM nutrition_products"
                ).fetchone()
                self.assertEqual(
                    row,
                    (
                        "4006381333931",
                        "RheinNatur Bio Whey Protein Cocoa",
                        "packaging_label",
                    ),
                )
            finally:
                snapshot.close()
        finally:
            backup_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
