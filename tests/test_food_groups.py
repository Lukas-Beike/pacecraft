"""Food groups of the balanced meal plan: BLS codes, categories, grams (#4993)."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

from backend.nutrition import food_groups as fg

_BLS = json.loads(
    (Path(fg.__file__).with_name("bls_4_0.json")).read_text(encoding="utf-8")
)["foods"]
_CODES = {row["name"]: row["code"] for row in _BLS}
# (BLS name, group, fat source): a sample of every group and every named
# exception, the expectation written from the athlete's decision, not the table.
BLS_CASES = (
    ("Apfel roh", "fruit", False),
    ("Quitte roh", "fruit", False),
    ("Apfel ungesüßt, Konserve, abgetropft", "fruit", False),
    ("Apfelkompott/Apfelmus, gezuckert, Konserve", "fruit", False),
    ("Nektarine roh", "fruit", False),
    ("Orangensaft", "juice", False),
    ("Smoothie purpur (Früchte)", "juice", False),
    # Canned in juice is fruit; nectar, dried, plantain and lemon juice are none.
    (
        "Fruchtmischung/Fruchtcocktail, in Fruchtsaft, Konserve, abgetropft",
        "fruit",
        False,
    ),
    ("Apfelnektar", "other", False),
    ("Apfel getrocknet", "other", False),
    ("Rosine/Sultanine (Weinbeere getrocknet)", "other", False),
    ("Fruchtschnitte/Fruchtriegel", "other", False),
    ("Kochbanane roh", "other", False),
    ("Zitronensaft", "other", False),
    ("Cashewnussmus", "nuts_seeds", True),
    ("Avocado roh", "fruit", True),
    ("Spinat roh", "vegetables", False),
    ("Rucola roh", "vegetables", False),
    ("Karotte/Möhre, gekocht", "vegetables", False),
    ("Zucchini roh", "vegetables", False),
    ("Erbse grün, gedünstet", "vegetables", False),
    ("Gemüsemischung Kaisergemüse, roh", "vegetables", False),
    ("Suppengrün/Suppenkraut, roh", "vegetables", False),
    ("Suppengrün/Suppenkraut, getrocknet, gekocht", "vegetables", False),
    ("Champignon roh", "vegetables", False),
    ("Champignon getrocknet, gekocht", "vegetables", False),
    ("Sojabohnensprossen/Sojabohnenkeimlinge, roh", "vegetables", False),
    ("Sojabohne unreif (Edamame) roh", "vegetables", False),
    ("Oliven grün, gesäuert, abgetropft", "vegetables", True),
    ("Basilikum roh", "other", False),
    ("Gemüsesaft aus Karotte/Möhre", "other", False),
    ("Salzgurke/Salzdillgurke, milchsauer fermentiert, abgetropft", "other", False),
    ("Tomate getrocknet", "other", False),
    ("Champignon getrocknet", "other", False),
    ("Kichererbse reif, gekocht", "legumes", False),
    ("Linse reif, gekocht", "legumes", False),
    ("Tofu", "legumes", False),
    ("Hummus/Kichererbsenmus", "legumes", False),
    ("Mandeldrink ungesüßt", "other", False),
    ("Veganes Schnitzel", "other", False),
    ("Walnuss", "nuts_seeds", True),
    ("Mandel süß", "nuts_seeds", True),
    ("Leinsamen", "nuts_seeds", True),
    ("Erdnussbutter/Erdnusscreme", "nuts_seeds", True),
    ("Tahin (Sesammus)", "nuts_seeds", True),
    ("Kokos Fruchtfleisch, roh", "other", False),
    ("Edelkastanie/Marone", "other", False),
    ("Olivenöl", "plant_oil", True),
    ("Sonnenblumenöl", "plant_oil", True),
    ("Bratöl/Frittieröl, pflanzlich", "plant_oil", True),
    (
        "Sonnenblumenmargarine Vollfett, angereichert mit Vitamin D",
        "plant_spread",
        True,
    ),
    ("Butter gesalzen", "butter", False),
    ("Palmfett/Palmöl, raffiniert", "other", False),
    ("Kokosöl", "other", False),
    ("Rinderfett/Rindertalg", "other", False),
    ("Fischleberöl/Lebertran", "other", False),
    ("Mayonnaise (Fertigprodukt)", "other", False),
    ("Weizenbrötchen", "grain", False),
    ("Weizenmischbrot", "grain", False),
    ("Reis poliert, roh", "grain", False),
    ("Teigwaren eifrei, gekocht", "grain", False),
    ("Roggenvollkornbrot", "whole_grain", False),
    ("Vollkornteigwaren eifrei, gekocht", "whole_grain", False),
    ("Hafer ganzes Korn, roh", "whole_grain", False),
    ("Hafer Flocken", "whole_grain", False),
    ("Haferdrink ungesüßt", "other", False),
    ("Gerstenmalzextrakt", "other", False),
    (
        "Teigwaren eifrei, Ravioli (Gemüsefüllung) in Tomatensoße, Konserve",
        "other",
        False,
    ),
    ("Hühnerei roh", "egg", False),
    ("Kartoffel geschält, gekocht", "potatoes", False),
    ("Batate/Süßkartoffel, gekocht", "potatoes", False),
    ("Kartoffelstärke (Kartoffelmehl)", "other", False),
    ("Kartoffelchips/Stapelchips, diverse Sorten", "other", False),
    ("Joghurt mild, mind. 3,5 % Fett", "dairy", False),
    ("Gouda mind. 40 % Fett i. Tr.", "dairy", False),
    ("Mousse au chocolat, Milchbasis, gesüßt", "other", False),
    ("Hering roh", "fish", True),
    ("Dorsch/Kabeljau, roh", "fish", True),
    ("Dorsch/Kabeljau, paniert, gebraten ohne Fett (Pfanne)", "other", False),
    ("Alaska-Seelachs paniert, tiefgefroren", "other", False),
    ("Rind Gulasch (Bug) geschmort ohne Fett", "meat", False),
    ("Schweinebraten (Pulled Pork) Konserve", "meat", False),
    ("Rindfleischbrühe Konserve", "other", False),
    ("Wiener Würstchen", "sausage", False),
    ("Parmaschinken", "sausage", False),
    ("Hähnchencreme (Brotaufstrich)", "sausage", False),
    ("Hähnchenpastete gebacken", "sausage", False),
    ("Champignonpastete mit Mürbeteig, gebacken", "other", False),
    ("Mürbeteig für Fleisch-/Wurstpasteten, roh", "other", False),
    ("Honig", "other", False),
    ("Hühnerbrühe", "other", False),
    # Unpolished and whole-kernel grains are whole grain; flour and semolina
    # of them, and breads that only name the grain, are not.
    ("Reis unpoliert, roh", "whole_grain", False),
    ("Wildreis roh", "whole_grain", False),
    ("Hafer Grütze", "whole_grain", False),
    ("Gerste Schrot", "whole_grain", False),
    ("Weizen Flocken", "whole_grain", False),
    ("Roggen Flocken", "whole_grain", False),
    ("Dinkel Flocken", "whole_grain", False),
    ("Gerste Flocken", "whole_grain", False),
    ("Hirse Flocken", "whole_grain", False),
    ("Quinoa weiß, roh", "whole_grain", False),
    ("Buchweizen roh", "whole_grain", False),
    ("Hirse roh", "whole_grain", False),
    ("Buchweizen Mehl", "grain", False),
    ("Buchweizen Grieß", "grain", False),
    ("Hirse Mehl", "grain", False),
    ("Reis Mehl", "grain", False),
    ("Buchweizenbrot glutenfrei", "grain", False),
    ("Hirsebrot glutenfrei", "grain", False),
    # Prepared dishes (X, Y) are unknown: a plain side is what it is called,
    # sauces, plain broths, compotes and ice cream are known.
    ("Grüne Bohnen gekocht", "vegetables", False),
    ("Karotten/Möhren, gekocht", "vegetables", False),
    ("Selleriegemüse gekocht", "vegetables", False),
    ("Kidneybohnen gedünstet", "legumes", False),
    ("Linsengemüse gekocht", "legumes", False),
    ("Gemischter Salat ohne Salatmarinade", None, False),
    ("Gemüsesuppe", None, False),
    ("Linsen-Eintopf mit Suppengemüse", None, False),
    ("Kichererbsensalat (gegart) mit warmer Essigmarinade", None, False),
    ("Reis gekocht", None, False),
    ("Artischocken gedünstet mit Orangensaft", None, False),
    ("Schweinebraten ohne Sauce", None, False),
    ("Mayonnaise mit Essig", "other", False),
    ("Fleischbrühe (Rind)", "other", False),
    ("Himbeerkompott", "fruit", False),
    ("Schokoladenflammeri/Schokoladenpudding", "other", False),
    ("Vanillecremeeis", "other", False),
    ("Tomaten passiert/Tomatenpüree", "vegetables", False),
    ("Tomatenmark", "vegetables", False),
)


def bls(name: str) -> dict[str, Any]:
    return {"id": "bls:" + _CODES[name], "name": name}


def component(
    food: dict[str, Any] | None, amount: float, unit: str = "g", **values: Any
) -> dict[str, Any]:
    return {
        "kind": "local_product",
        "name": (food or {}).get("name", "Estimate"),
        "amount": amount,
        "unit": unit,
        "fat_g": None,
        "nutrition_basis": {"kind": "local_product", "product": food} if food else {},
        **values,
    }


def meal(*components: dict[str, Any], **values: Any) -> dict[str, Any]:
    return {
        "kcal": 100,
        "nutrition_basis": {"kind": "composite", "components": list(components)},
        **values,
    }


class BlsGroupTests(unittest.TestCase):
    def test_every_sample_and_exception_has_its_group(self) -> None:
        for name, group, fat in BLS_CASES:
            with self.subTest(name=name):
                self.assertEqual((group, fat), fg.food_group(bls(name)))

    def test_only_the_prepared_dishes_are_unknown(self) -> None:
        # The table covers all 7140 foods; the dishes X and Y hold vegetables,
        # legumes and meat in unknown shares, so they are unknown, not zero.
        unknown = {
            row["code"][0]
            for row in _BLS
            if fg.food_group({"id": "bls:" + row["code"], "name": row["name"]})[0]
            is None
        }
        self.assertEqual({"X", "Y"}, unknown)
        self.assertEqual(
            (None, False), fg.food_group({"id": "bls:A000000", "name": "Unbekannt"})
        )

    def test_a_group_is_always_one_of_the_decided_names(self) -> None:
        found = {fg.food_group(bls(name))[0] for name, _, _ in BLS_CASES}
        self.assertEqual(set(fg.GROUPS) | {fg.OTHER, None}, found)

    def test_dry_pulses_count_cooked_by_the_dge_factor(self) -> None:
        # 70 g dry lentils are 126 g cooked (factor 1.8), over the 125 g floor.
        for name, expected in (
            ("Linse reif", 126.0),
            ("Linsenmehl", 126.0),
            ("Kichererbse reif", 126.0),
            ("Sojaschnetzel/Sojagranulat, texturiert, trocken", 126.0),
            ("Linse reif, gekocht", 70.0),
            ("Linse reif, Konserve, abgetropft", 70.0),
            ("Tofu", 70.0),
            ("Bohne grün, roh", 70.0),
        ):
            with self.subTest(name=name):
                food = bls(name)
                group = fg.food_group(food)[0] or ""
                self.assertEqual(
                    expected, fg.component_grams(component(food, 70), group)
                )


class CategoryGroupTests(unittest.TestCase):
    def group(self, *tags: str) -> tuple[str | None, bool]:
        return fg.food_group({"id": "off:1234567890123", "categories": list(tags)})

    def test_a_specific_category_gives_one_group(self) -> None:
        for tags, expected in (
            (("en:plant-based-foods", "en:fresh-vegetables"), ("vegetables", False)),
            (("en:fresh-fruits",), ("fruit", False)),
            (("en:fruits", "en:fruit-juices"), ("juice", False)),
            (("en:breads", "en:wholemeal-breads"), ("whole_grain", False)),
            (("en:pastas",), ("grain", False)),
            (("en:legumes",), ("legumes", False)),
            (("en:nuts", "en:seeds"), ("nuts_seeds", True)),
            (("en:vegetable-oils", "en:olive-oils"), ("plant_oil", True)),
            (("en:fishes", "en:smoked-salmons"), ("fish", True)),
            (("en:fruits", "en:avocados"), ("fruit", True)),
            (("en:vegetables", "en:olives"), ("vegetables", True)),
            (("en:dairies", "en:cheeses"), ("dairy", False)),
            (("en:meats", "en:sausages"), ("sausage", False)),
            (("en:eggs",), ("egg", False)),
        ):
            with self.subTest(tags=tags):
                self.assertEqual(expected, self.group(*tags))

    def test_realistic_category_chains_ignore_the_broad_ancestors(self) -> None:
        # en:seeds is the ancestor of cereal grains and legume seeds: it is no
        # group, so rice and lentils are one group, quinoa unknown, chia seeds.
        base = ("en:plant-based-foods-and-beverages", "en:plant-based-foods")
        for name, tags, expected in (
            (
                "rice",
                (*base, "en:cereals-and-potatoes", "en:cereals-and-their-products")
                + ("en:cereal-grains", "en:seeds", "en:rices"),
                ("grain", False),
            ),
            (
                "lentils",
                (*base, "en:legumes-and-their-products", "en:legumes")
                + ("en:legume-seeds", "en:seeds", "en:lentils"),
                ("legumes", False),
            ),
            (
                "quinoa",
                (*base, "en:cereals-and-potatoes", "en:cereal-grains")
                + ("en:seeds", "en:quinoa"),
                (None, False),
            ),
            (
                "chia seeds",
                (*base, "en:seeds", "en:chia-seeds"),
                ("nuts_seeds", True),
            ),
            (
                "olive oil",
                (*base, "en:fats", "en:vegetable-fats-and-oils")
                + ("en:vegetable-oils", "en:olive-tree-products", "en:olive-oils"),
                ("plant_oil", True),
            ),
            (
                "ready meal",
                (*base, "en:meals", "en:legumes", "en:legume-seeds", "en:seeds"),
                (None, False),
            ),
            (
                "potato",
                (*base, "en:vegetables", "en:tubers", "en:potatoes"),
                ("potatoes", False),
            ),
        ):
            with self.subTest(name=name):
                self.assertEqual(expected, self.group(*tags))
        # A bare seeds ancestor says nothing.
        self.assertEqual((None, False), self.group("en:seeds"))

    def test_several_groups_a_processed_product_or_none_is_unknown(self) -> None:
        for tags in (
            ("en:fruits", "en:legumes"),
            ("en:vegetables", "en:meals"),
            ("en:breakfast-cereals", "en:breads"),
            ("en:beverages",),
            (),
        ):
            with self.subTest(tags=tags):
                self.assertEqual((None, False), self.group(*tags))
        self.assertEqual(
            (None, False), fg.food_group({"id": "own-1", "name": "Riegel"})
        )

    def test_the_manual_tag_wins_and_a_hint_is_the_current_value(self) -> None:
        # Manual tag > BLS code > categories; the hint is what the product holds now.
        food = {**bls("Zucchini roh"), "food_group": "fruit"}
        self.assertEqual(("fruit", False), fg.food_group(food))
        own = {"id": "own-1", "name": "Mandelmix"}
        self.assertEqual((None, False), fg.food_group(own))
        self.assertEqual(
            ("nuts_seeds", True), fg.food_group(own, {"food_group": "nuts_seeds"})
        )
        self.assertEqual(
            ("legumes", False),
            fg.food_group(
                {"id": "off:1", "categories": ["en:meals"]}, {"food_group": "legumes"}
            ),
        )
        # An invalid tag is no tag.
        self.assertEqual((None, False), fg.food_group({**own, "food_group": "pizza"}))


class GramsTests(unittest.TestCase):
    def test_grams_come_from_g_ml_of_liquid_groups_and_known_portions(self) -> None:
        sized = {"id": "own-1", "portion_amount": 30.0, "portion_unit": "g"}
        for part, group, expected in (
            (component(None, 150), "vegetables", 150),
            (component(None, 200, "ml"), "juice", 200),
            (component(None, 200, "ml"), "dairy", 200),
            (component(None, 100, "ml"), "plant_oil", 92),
            (component(None, 200, "ml"), "vegetables", None),
            (component(sized, 2, "portion"), "nuts_seeds", 60),
            (component({"id": "own-2"}, 2, "portion"), "nuts_seeds", None),
            (component({**sized, "package_amount": 1}, 1, "package"), "fish", None),
            (component(None, 0), "vegetables", None),
        ):
            with self.subTest(unit=part["unit"], group=group, amount=part["amount"]):
                self.assertEqual(expected, fg.component_grams(part, group))


class GroupReportTests(unittest.TestCase):
    def test_components_sum_each_in_their_own_group(self) -> None:
        # A composite meal: its components count in their own groups.
        report = fg.group_report(
            [
                meal(
                    component(bls("Spinat roh"), 200, fat_g=0.6),
                    component(bls("Olivenöl"), 10, fat_g=10),
                    component(bls("Reis poliert, roh"), 80, fat_g=0.5),
                ),
                meal(component(bls("Spinat roh"), 100, fat_g=0.3)),
            ],
            {},
        )
        self.assertEqual(
            {"grain": 80.0, "plant_oil": 10.0, "vegetables": 300.0}, report["grams"]
        )
        self.assertEqual(10.0, report["fat_sources_g"])
        # 10 g of 11.4 g known fat comes from the oil.
        self.assertEqual(88, report["fat_from_sources_pct"])
        self.assertEqual({"entries": 0, "kcal": 0}, report["unknown"])

    def test_unknown_group_or_grams_are_counted_never_fulfilled(self) -> None:
        sauce = {"id": "off:1", "name": "Sauce", "categories": ["en:meals"]}
        report = fg.group_report(
            [
                meal(component(bls("Spinat roh"), 200), kcal=50),
                # An item with own values and no food, an unknown product, and a
                # portion without a size: three unknown entries.
                {"kcal": 400, "fat_g": 5, "nutrition_basis": {"kind": "manual"}},
                meal(component(sauce, 100), kcal=120),
                meal(component({"id": "own-1"}, 1, "portion"), kcal=80),
            ],
            {"own-1": {"food_group": "legumes"}},
        )
        self.assertEqual({"vegetables": 200.0}, report["grams"])
        self.assertEqual({"entries": 3, "kcal": 600}, report["unknown"])
        # The only known fat (5 g) is no fat source's.
        self.assertEqual(0, report["fat_from_sources_pct"])

    def test_other_foods_are_known_and_need_no_grams(self) -> None:
        report = fg.group_report([meal(component(bls("Honig"), 1, "portion"))], {})
        self.assertEqual({"entries": 0, "kcal": 0}, report["unknown"])
        self.assertEqual({}, report["grams"])

    def test_a_scaled_item_counts_its_components_by_the_scale(self) -> None:
        saved = meal(component(bls("Spinat roh"), 200, fat_g=1), scale=1.5)
        report = fg.group_report([saved], {})
        self.assertEqual({"vegetables": 300.0}, report["grams"])

    def test_item_group_is_the_one_group_all_components_share(self) -> None:
        spinach = meal(component(bls("Spinat roh"), 100))
        self.assertEqual("vegetables", fg.item_group(spinach, {}))
        mixed = meal(component(bls("Spinat roh"), 100), component(bls("Olivenöl"), 5))
        self.assertIsNone(fg.item_group(mixed, {}))
        self.assertIsNone(fg.item_group({"kcal": 3, "nutrition_basis": None}, {}))

    def test_food_ids_name_every_saved_product_and_database_food(self) -> None:
        found = fg.food_ids(
            [
                meal(component(bls("Spinat roh"), 1), component({"id": "own-1"}, 1)),
                {"kcal": 1, "nutrition_basis": {"kind": "manual"}},
            ]
        )
        self.assertEqual({"bls:" + _CODES["Spinat roh"], "own-1"}, found)


if __name__ == "__main__":
    unittest.main()
