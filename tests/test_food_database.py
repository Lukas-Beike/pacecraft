from __future__ import annotations

import http.client
import io
import json
import unittest
from typing import Any
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

from backend.errors import AppError
from backend.nutrition.food_database import (
    FoodDatabaseService,
    _bls_foods,
    ambiguity,
    matches_all_terms,
    names_the_food,
    rank_products,
)
from backend.providers.open_food_facts import (
    FIELDS,
    OpenFoodFactsClient,
    project_product,
)


def product(**changes):
    return {
        "code": "1234567890123",
        "product_name_de": "Synthetic food",
        "nutrition_data_per": "100g",
        "nutriments": {"energy-kcal_100g": 200, "proteins_100g": 10, "fat_100g": 5},
        **changes,
    }


def response(payload):
    result = io.BytesIO(json.dumps(payload).encode())
    result.status = 200
    return result


class FoodDatabaseTests(unittest.TestCase):
    def test_a_saved_product_names_the_food_by_every_query_word(self) -> None:
        # #3080: such a product answers a lookup without asking a provider.
        for query, name, brand, expected in (
            ("Skyr", "Skyr Natur", "Hofmolkerei", True),
            ("skyr natur", "Skyr Natur", "", True),
            ("Skyr Hofmolkerei", "Skyr Natur", "Hofmolkerei", True),
            ("Skyr 500g", "Skyr Natur", "", True),
            ("Milch", "Milch 1,5 %", "", True),
            ("Huttenkase", "Hüttenkäse körnig", "", True),
            ("Pfeffersoße", "Pfeffersauce", "", True),
            # Production read local_hit 0 of 5 under the first-word rule: an
            # adjective or brand first, a plural or an inflection is the food.
            ("Skyr", "Bio Skyr Natur", "", True),
            ("Skyr", "Natur", "Ehrmann Skyr", True),
            ("Bananen", "Banane", "", True),
            ("Haferflocken kernig", "Kernige Haferflocken", "", True),
            ("Joghurt", "Griechischer Joghurt", "", True),
            ("Reis", "Basmati Reis", "", True),
            # A German compound is what it ends in.
            ("Milch", "Frische Vollmilch", "", True),
            ("Milch", "Hafer Milch", "", True),
            ("Milch", "Milchreis", "", False),
            # A compound's first part has at least four letters.
            ("Wein", "Schweinefilet Schwein", "", False),
            ("Reis", "Preis", "", False),
            ("Fleisch", "Rindfleisch", "", True),
            ("Reis", "Reiswaffeln", "", False),
            ("Banane", "Bananenbrot", "", False),
            ("Skyr Vanille", "Skyr Natur", "", False),
            ("500g", "Skyr Natur", "", False),
            ("Skyr", "", "Skyr", False),
            # #4465: packaging and connector words name no food.
            ("Gehackte Tomaten Dose", "Gehackte Tomaten in Tomatensaft", "", True),
            ("Tomaten Dose", "Tomaten gehackt in Tomatensaft", "", True),
            ("Linsen Glas", "Rote Linsen", "", True),
            ("Dose", "Gehackte Tomaten", "", False),
            ("Gehackte Tomaten Dose", "Gehackte Zwiebeln", "", False),
        ):
            with self.subTest(query=query, name=name):
                self.assertIs(expected, names_the_food(query, name, brand))

    def test_saved_products_rank_by_the_words_they_hold(self) -> None:
        # #4465: real-looking names; one word more than half must be held.
        tomatoes = [
            {"id": "a", "name": "Tomaten passiert"},
            {"id": "b", "name": "Gehackte Tomaten in Tomatensaft"},
            {"id": "c", "name": "Gehackte Zwiebeln"},
            {"id": "d", "name": "Tomaten gehackt", "brand": "Hofmolkerei"},
        ]
        ranked = rank_products("Gehackte Tomaten Dose", tomatoes)
        # The plainer (shorter) name first among the products with every word.
        self.assertEqual(
            [("d", "all"), ("b", "all")], [(p["id"], p["local_match"]) for p in ranked]
        )
        lentils = [
            {"id": "x", "name": "Rote Linsen"},
            {"id": "y", "name": "Linsen getrocknet"},
            {"id": "z", "name": "Rote Beete"},
        ]
        self.assertEqual(
            [("x", "partial"), ("y", "partial")],
            [
                (p["id"], p["local_match"])
                for p in rank_products("Rote Linsen getrocknet Packung", lentils)
            ],
        )
        self.assertEqual([], rank_products("Dose", tomatoes))

    def test_external_hits_of_different_energy_density_are_ambiguous(self) -> None:
        def hit(kcal: float | None) -> dict[str, Any]:
            return {"basis_unit": "g", "per_100": {"kcal": kcal}}

        # Lentils dried, cooked and canned: far apart in kcal per 100 (#4465).
        found = ambiguity([hit(352), hit(116), hit(95)])
        self.assertIs(True, found["ambiguous"])
        self.assertEqual([95, 352], found["kcal_per_100"])
        self.assertIn("nicht den ersten nehmen", found["ambiguity_notice"])
        # Close values, one hit, hits without an energy value: nothing to ask.
        for foods in ([hit(350), hit(340)], [hit(352)], [hit(None), hit(120)], None):
            with self.subTest(foods=foods):
                self.assertEqual({}, ambiguity(foods))

    def test_additional_off_nutrients_preserve_label_values_and_unknowns(self):
        legacy = project_product(
            product(
                nutriments={
                    "sugars_100g": 3,
                    "fiber_100g": 0,
                    "salt_100g": -1,
                }
            )
        )
        self.assertEqual(legacy["per_100"]["sugar_g"], 3)
        self.assertEqual(legacy["per_100"]["fiber_g"], 0)
        self.assertIsNone(legacy["per_100"]["salt_g"])
        # #5045: saturated fat is read from the label, unknown stays None.
        self.assertIsNone(legacy["per_100"]["saturated_fat_g"])
        stated = project_product(product(nutriments={"saturated-fat_100g": 1.5}))
        self.assertEqual(stated["per_100"]["saturated_fat_g"], 1.5)
        self.assertEqual(
            project_product(product(nutriments={"saturated-fat_100g": 0}))["per_100"][
                "saturated_fat_g"
            ],
            0,
        )
        modern = project_product(
            product(
                nutrition={
                    "aggregated_set": {
                        "per": "100g",
                        "nutrients": {
                            "sugars": {"value": 4, "unit": "g", "source": "packaging"},
                            "fiber": {"value": 2, "unit": "g", "source": "estimate"},
                            "salt": {"value": 1, "unit": "g", "modifier": "<"},
                            "saturated-fat": {
                                "value": 2.5,
                                "unit": "g",
                                "source": "packaging",
                            },
                        },
                    }
                }
            )
        )
        self.assertEqual(modern["per_100"]["sugar_g"], 4)
        self.assertIsNone(modern["per_100"]["fiber_g"])
        self.assertIsNone(modern["per_100"]["salt_g"])
        self.assertEqual(modern["per_100"]["saturated_fat_g"], 2.5)

    def test_current_off_schema_uses_label_values_and_excludes_provider_estimates(self):
        raw = product(
            nutrition={
                "aggregated_set": {
                    "per": "100ml",
                    "preparation": "as_sold",
                    "nutrients": {
                        "energy-kcal": {
                            "value": 50,
                            "unit": "kcal",
                            "source": "manufacturer",
                        },
                        "carbohydrates": {
                            "value": 10,
                            "unit": "g",
                            "source": "estimate",
                        },
                        "proteins": {"value": 2, "unit": "g", "source": "packaging"},
                        "fat": {
                            "value": 4,
                            "unit": "g",
                            "source": "packaging",
                            "modifier": "<",
                        },
                    },
                }
            }
        )
        projected = project_product(raw)
        self.assertEqual(projected["per_100"]["kcal"], 50)
        self.assertEqual(projected["basis_unit"], "ml")
        self.assertEqual(projected["per_100"]["protein_g"], 2)
        self.assertIsNone(projected["per_100"]["carbs_g"])
        self.assertIsNone(projected["per_100"]["fat_g"])
        self.assertEqual(projected["origins"]["energy-kcal"], "manufacturer")

    def test_off_categories_are_projected_as_up_to_30_english_tags(self):
        # #4993: the meal plan's food groups read them; the request asks for them.
        self.assertIn("categories_tags", FIELDS.split(","))
        tags = [f"en:tag-{n}" for n in range(40)]
        projected = project_product(
            product(categories_tags=["de:Gemüse", *tags, 7, None])
        )
        self.assertEqual(tags[:30], projected["categories"])
        self.assertEqual([], project_product(product())["categories"])
        self.assertEqual(
            [], project_product(product(categories_tags="en:fruits"))["categories"]
        )

    def test_bls_is_complete_offline_and_calculates_edible_grams(self):
        off = Mock()
        service = FoodDatabaseService(off)
        self.assertEqual(len(_bls_foods()), 7140)
        found = service.lookup({"query": "Haferflocken"})
        self.assertIn("bls:C133000", [food["id"] for food in found["foods"]])
        result = service.calculate(
            [{"food_id": "bls:C133000", "amount": 50, "unit": "g"}]
        )
        self.assertEqual(result["kcal"], 174)
        self.assertEqual(result["carbs_g"], 26.6)
        self.assertEqual(
            result["nutrition_basis"]["ingredients"][0]["license"], "CC BY 4.0"
        )
        # #5045: FASAT of the BLS 4.0 download, 1.34 g per 100 g of oat flakes;
        # a missing value ("-") stays unknown, never 0.
        self.assertEqual(
            _bls_foods()["bls:C133000"]["per_100"]["saturated_fat_g"], 1.34
        )
        self.assertIn(
            None, [food["per_100"]["saturated_fat_g"] for food in _bls_foods().values()]
        )
        off.product.assert_not_called()
        off.search.assert_not_called()

    def test_bls_search_tolerates_plurals_typos_and_compounds(self):
        service = FoodDatabaseService(Mock())

        def names(query):
            return [food["name"] for food in service.lookup({"query": query})["foods"]]

        self.assertEqual(names("Champignons roh")[0], "Champignon roh")
        self.assertEqual(names("zuccini roh"), ["Zucchini roh"])
        self.assertEqual(
            names("Pfeffersoße"), ["Pfeffersauce von dunkler/brauner Grundsauce"]
        )
        self.assertEqual(names("Haferflocken")[0], "Hafer Flocken")
        # Whole words and compound ends rank first: rice, not strawberry ice.
        rice = names("Reis")
        self.assertIn("Reis poliert, roh", rice)
        self.assertNotIn("Erdbeereis", rice)
        self.assertFalse(any("frei S" in name for name in rice))
        eggs = names("Ei")
        self.assertIn("Hühnerei roh", eggs)
        self.assertFalse(any("Reis" in name for name in eggs))
        complete = service.lookup({"query": "Rumpsteak"})
        self.assertEqual(complete["foods"][0]["name"], "Rinderrumpsteak gebraten")
        self.assertNotIn("Teiltreffer", complete["notice"])

        # Without a food containing every word, compound parts are matched
        # and the result says it holds only partial matches.
        partial = service.lookup({"query": "Risottoreis roh"})
        self.assertIn("Teiltreffer", partial["notice"])
        self.assertEqual(partial["foods"][0]["name"], "Reis poliert, roh")
        self.assertNotIn("Preiselbeere roh", names("Risottoreis roh"))
        steaks = names("Rinderhüftsteak gebraten")
        self.assertIn("Rind Hüfte, gebraten ohne Fett (Ofen)", steaks)
        self.assertTrue(any("Steak" in name for name in steaks))
        self.assertTrue(all("gebraten" in name for name in steaks))
        self.assertEqual(names("Xqzvw"), [])

    def test_one_letter_typo_matches_but_a_different_food_does_not(self):
        # #4992: one wrong letter or one swap in a word of five or more letters.
        for query, text in (
            ("Gauda", "Gouda"),
            ("Gouad", "Gouda"),
            ("Schinkem", "Schinken"),
        ):
            with self.subTest(query=query):
                self.assertTrue(matches_all_terms(query, text))
        for query, text in (
            ("Rinderhüftsteak", "Rumpsteak"),
            ("Gaudi", "Gouda"),
            ("Reis", "Reh"),
        ):
            with self.subTest(query=query):
                self.assertFalse(matches_all_terms(query, text))

    def test_unknown_macros_are_not_zero_and_units_are_not_guessed(self):
        off = Mock()
        off.product.return_value = project_product(product())
        service = FoodDatabaseService(off)
        ingredients = [{"food_id": "off:1234567890123", "amount": 150, "unit": "g"}]
        result = service.calculate(ingredients)
        self.assertEqual(result["kcal"], 300)
        self.assertIsNone(result["carbs_g"])
        ingredients[0]["unit"] = "ml"
        with self.assertRaises(AppError):
            service.calculate(ingredients)
        off.product.return_value = project_product(
            product(nutrition_data_per="serving")
        )
        ingredients[0]["unit"] = "g"
        with self.assertRaises(AppError):
            service.calculate(ingredients)

    def test_untrusted_numbers_and_ingredient_bounds(self):
        invalid = product(
            nutriments={
                "energy-kcal_100g": "nan",
                "energy-kj_100g": 418.4,
                "proteins_100g": -1,
            }
        )
        projected = project_product(invalid)
        self.assertEqual(projected["per_100"]["kcal"], 100)
        self.assertIsNone(projected["per_100"]["protein_g"])
        service = FoodDatabaseService(Mock())
        for amount in (True, -1, 0, 5001, "nan", "inf"):
            with self.subTest(amount=amount), self.assertRaises(AppError):
                service.calculate(
                    [{"food_id": "bls:C133000", "amount": amount, "unit": "g"}]
                )
        with self.assertRaises(AppError):
            service.calculate([])
        with self.assertRaises(AppError):
            service.resolve("off:https://localhost")


class OpenFoodFactsTests(unittest.TestCase):
    def test_cache_limits_and_privacy_safe_bounded_transport(self):
        opener = Mock(
            side_effect=lambda request, timeout: response({"product": product()})
        )
        clock = Mock(return_value=0)
        client = OpenFoodFactsClient(opener=opener, clock=clock)
        client.product("1234567890123")
        client.product("1234567890123")
        self.assertEqual(opener.call_count, 1)
        req = opener.call_args.args[0]
        self.assertTrue(
            req.full_url.startswith("https://world.openfoodfacts.org/api/v3/product/")
        )
        self.assertIn("Pacecraft", req.get_header("User-agent"))
        self.assertIsNone(req.get_header("Authorization"))
        self.assertEqual(opener.call_args.kwargs["timeout"], 10)
        for index in range(13):
            client.product(str(1234567891000 + index))
        with self.assertRaises(AppError) as raised:
            client.product("1234567892000")
        self.assertEqual(raised.exception.status, 429)
        clock.return_value = 61
        client.product("1234567892000")

    def test_timeouts_in_a_row_are_counted_until_any_answer(self):
        # #3475: a timeout, also wrapped in a URLError, adds one; any answer,
        # an HTTP error included, resets the count.
        answers: list[Any] = [
            TimeoutError(),
            URLError(TimeoutError()),
            HTTPError("https://world.openfoodfacts.org/", 404, "x", {}, None),
            TimeoutError(),
            URLError("refused"),
        ]

        def opener(request, timeout):
            raise answers.pop(0)

        client = OpenFoodFactsClient(opener=opener, clock=Mock(return_value=0))
        counts = []
        for index in range(5):
            with self.assertRaises(AppError):
                client.product(str(1234567890100 + index))
            counts.append(client.consecutive_timeouts)
        self.assertEqual([1, 2, 0, 1, 0], counts)
        client = OpenFoodFactsClient(
            opener=lambda request, timeout: response({"product": product()}),
            clock=Mock(return_value=0),
        )
        client.product("1234567890123")
        self.assertEqual(0, client.consecutive_timeouts)

    def test_search_filters_germany_and_has_independent_limit(self):
        opener = Mock(
            side_effect=lambda request, timeout: response({"products": [product()]})
        )
        client = OpenFoodFactsClient(opener=opener)
        for index in range(9):
            self.assertEqual(len(client.search("Synthetic " + str(index))), 1)
        self.assertIn("tag_0=germany", opener.call_args.args[0].full_url)
        with self.assertRaises(AppError):
            client.search("Synthetic tenth")

    def test_truncated_provider_response_is_reported_as_unavailable(self):
        opener = Mock(side_effect=http.client.IncompleteRead(b"partial"))
        client = OpenFoodFactsClient(opener=opener)

        with self.assertRaises(AppError) as raised:
            client.search("Skyr")

        self.assertEqual(raised.exception.status, 502)
        self.assertEqual(raised.exception.reason, "food_database_unavailable")

    def test_provider_backoff_and_errors_do_not_expose_query_or_response(self):
        clock = Mock(return_value=0)
        opener = Mock(
            side_effect=HTTPError(
                "https://world.openfoodfacts.org/", 429, "Synthetic secret", {}, None
            )
        )
        client = OpenFoodFactsClient(opener=opener, clock=clock)
        for _ in range(2):
            with self.assertRaises(AppError) as raised:
                client.search("Synthetic food")
            self.assertEqual(raised.exception.reason, "food_database_rate_limited")
            self.assertNotIn("Synthetic", str(raised.exception))
            self.assertNotIn(chr(0xFFFC), raised.exception.message)
        self.assertEqual(opener.call_count, 1)
        clock.return_value = 61
        opener.side_effect = lambda request, timeout: response({"products": []})
        self.assertEqual(client.search("Synthetic food"), [])

    def test_search_rate_limit_does_not_block_product_lookups(self):
        def opener(request, timeout):
            if "/cgi/search.pl" in request.full_url:
                raise HTTPError(request.full_url, 429, "Too Many", {}, None)
            return response({"product": product()})

        client = OpenFoodFactsClient(opener=opener, clock=Mock(return_value=0))
        with self.assertRaises(AppError):
            client.search("Synthetic food")
        self.assertEqual(client.product("1234567890123")["id"], "off:1234567890123")

    def test_overload_is_unavailable_without_backoff(self):
        opener = Mock(
            side_effect=HTTPError(
                "https://world.openfoodfacts.org/", 503, "x", {}, None
            )
        )
        client = OpenFoodFactsClient(opener=opener, clock=Mock(return_value=0))
        for _ in range(2):
            with self.assertRaises(AppError) as raised:
                client.search("Synthetic food")
            self.assertEqual(raised.exception.status, 502)
            self.assertEqual(raised.exception.reason, "food_database_unavailable")
        self.assertEqual(opener.call_count, 2)
