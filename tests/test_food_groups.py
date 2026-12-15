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
    # Plant drinks and yoghurt alternatives count as dairy only with calcium.
    ("Sojadrink ungesüßt", "other", False),
    ("Sojadrink ungesüßt, angereichert mit Vitaminen und Calcium", "dairy", False),
    ("Mandeldrink gesüßt, aromatisiert, angereichert mit Calcium", "dairy", False),
    # Oat and rice drinks sit under C6.
    (
        "Haferdrink ungesüßt, angereichert mit Vitaminen, Calcium und Jod",
        "dairy",
        False,
    ),
    ("Reisdrink ungesüßt, angereichert mit Vitaminen und Calcium", "dairy", False),
    (
        "Soja-Joghurtalternative ungesüßt, angereichert mit Vitaminen und Calcium",
        "dairy",
        False,
    ),
    (
        "Dessert/Puddingalternative, pflanzlich, angereichert mit Vitaminen und Calcium",
        "other",
        False,
    ),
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


class CarrierTests(unittest.TestCase):
    """Dairy kinds, oily fish and leafy vegetables (#5005)."""

    def mark(self, food: dict[str, Any], hint: dict[str, Any] | None = None) -> Any:
        return fg.carrier(food, fg.food_group(food, hint)[0], hint)

    def test_bls_dairy_counts_in_the_portion_of_its_kind(self) -> None:
        for name, kind in (
            ("Vollmilch frisch, 3,5 % Fett, pasteurisiert", "milk"),
            ("Buttermilch", "milk"),
            ("Joghurt mild, mind. 3,5 % Fett", "yoghurt"),
            ("Sahnejoghurt mind. 10 % Fett", "yoghurt"),
            ("Speisequark Magerstufe, Magerquark < 10 % Fett i. Tr.", "yoghurt"),
            ("Skyr, Frischkäse < 10 % Fett i. Tr.", "yoghurt"),
            ("Kefir mind. 3,5 % Fett", "yoghurt"),
            ("Dickmilch/Sauermilch, entrahmt, max. 0,5 % Fett", "yoghurt"),
            ("Gouda 48 % Fett i. Tr.", "cheese"),
            ("Mozzarella mind. 45 % Fett i. Tr.", "cheese"),
            ("Sauermilchkäse < 10 % Fett i. Tr.", "cheese"),
            ("Frischkäsezubereitung Natur, mind. 60 % Fett i. Tr.", "cheese"),
            # Fortified plant drinks and alternatives follow their model.
            ("Sojadrink ungesüßt, angereichert mit Vitaminen und Calcium", "milk"),
            (
                "Soja-Joghurtalternative ungesüßt, angereichert mit Vitaminen und Calcium",
                "yoghurt",
            ),
            (
                "Haferdrink ungesüßt, angereichert mit Vitaminen, Calcium und Jod",
                "milk",
            ),
            ("Reisdrink ungesüßt, angereichert mit Vitaminen und Calcium", "milk"),
            # Fresh cheeses are eaten by the spoonful: the 150 g portion.
            ("Körniger Frischkäse < 10 % Fett i. Tr.", "yoghurt"),
            ("Schichtkäse mind. 10 % Fett i. Tr.", "yoghurt"),
            ("Ricotta, Molkeneiweißkäse, mind. 45 % Fett i. Tr.", "yoghurt"),
            # "Magermilchpulverzusatz" is an ingredient, not milk powder.
            ("Joghurt mind. 3,5 % Fett, mit Magermilchpulverzusatz", "yoghurt"),
            # Cream, mascarpone, condensed milk, powder and whey give no portion.
            ("Mascarpone mind. 80 % Fett i. Tr.", None),
            ("Schlagsahne mind. 36 % Fett", None),
            ("Sauerrahm/Schmand, mind. 20 % Fett", None),
            ("Sahneersatz (Mischung aus pflanzlichen Fetten und Milch)", None),
            ("Kondensmilch 10 % Fett", None),
            ("Vollmilchpulver", None),
            ("Süßmolke", None),
            # Not dairy, not a carrier.
            ("Sojadrink ungesüßt", None),
        ):
            with self.subTest(name=name):
                self.assertEqual(kind, self.mark(bls(name)))

    def test_oily_fish_is_the_named_list_never_tuna_or_roe(self) -> None:
        for name, kind in (
            ("Lachs roh", "oily_fish"),
            ("Lachs geräuchert (Räucherlachs)", "oily_fish"),
            ("Hering roh", "oily_fish"),
            ("Heringsfilet in Tomatencreme/Tomatensauce, Konserve", "oily_fish"),
            ("Makrele roh", "oily_fish"),
            ("Sardine in Öl, Konserve, abgetropft", "oily_fish"),
            ("Bückling (Hering) heiß geräuchert", "oily_fish"),
            ("Wildlachs roh", "oily_fish"),
            ("Königslachs roh", "oily_fish"),
            ("Buckellachs roh", "oily_fish"),
            ("Bismarckhering Präserve, abgetropft", "oily_fish"),
            ("Brathering Konserve, abgetropft", "oily_fish"),
            ("Bratmakrele Konserve, abgetropft", "oily_fish"),
            ("Rollmops Konserve, abgetropft", "oily_fish"),
            # Lean look-alikes: pollock, horse mackerel, sea trout, tuna.
            ("Köhler/Seelachs, roh", None),
            ("Schildmakrele/Stöcker, roh", None),
            ("Meerforelle roh", None),
            ("Thunfisch roh", None),
            ("Forelle roh", None),
            ("Karpfen roh", None),
            ("Lachsrogen roh", None),
            ("Heringsrogen roh", None),
        ):
            with self.subTest(name=name):
                self.assertEqual(kind, self.mark(bls(name)))
        # Seelachs (pollock) is lean; compounds of the named fish are not.
        self.assertIsNone(fg.carrier({"id": "own-1", "name": "Seelachs"}, "fish"))
        for own in ("Räucherlachs", "Wildlachsfilet", "Ölsardinen", "Lachsersatz"):
            expected = None if "ersatz" in own else "oily_fish"
            self.assertEqual(expected, fg.carrier({"id": "own-1", "name": own}, "fish"))

    def test_leafy_vegetables_are_the_leaf_and_salad_subgroups(self) -> None:
        for name, kind in (
            ("Spinat roh", "leafy"),
            ("Spinat tiefgefroren, gekocht", "leafy"),
            ("Mangold gekocht", "leafy"),
            ("Rucola roh", "leafy"),
            ("Feldsalat/Rapunzel, roh", "leafy"),
            ("Bleichsellerie roh", None),
            ("Petersilienblatt roh", None),
            ("Zucchini roh", None),
            ("Karotte/Möhre, gekocht", None),
        ):
            with self.subTest(name=name):
                self.assertEqual(kind, self.mark(bls(name)))

    def test_category_tags_and_names_mark_the_carriers(self) -> None:
        def mark(*tags: str, name: str = "Produkt") -> Any:
            return self.mark({"id": "off:1", "name": name, "categories": list(tags)})

        for tags, kind in (
            (("en:dairies", "en:milks"), "milk"),
            (("en:dairies",), "milk"),
            (("en:dairies", "en:yogurts"), "yoghurt"),
            (("en:dairies", "en:quarks"), "yoghurt"),
            (("en:dairies", "en:cheeses"), "cheese"),
            (("en:dairies", "en:creams"), None),
            (("en:fishes", "en:salmons"), "oily_fish"),
            (("en:fishes", "en:smoked-salmons"), "oily_fish"),
            (("en:fishes", "en:herrings"), "oily_fish"),
            (("en:fishes", "en:tunas"), None),
            (("en:vegetables", "en:leaf-vegetables"), "leafy"),
            (("en:fresh-vegetables",), None),
            (("en:meats",), None),
        ):
            with self.subTest(tags=tags):
                self.assertEqual(kind, mark(*tags))
        self.assertEqual("yoghurt", mark("en:dairies", name="Skyr natur"))
        # A hint (the product's current categories) beats a frozen snapshot.
        food = {"id": "own-1", "name": "Frischer Lachs"}
        self.assertIsNone(self.mark(food))
        self.assertEqual("oily_fish", self.mark(food, {"food_group": "fish"}))

    def test_a_plant_milk_is_dairy_only_when_its_name_says_calcium(self) -> None:
        tags = ["en:plant-based-milk-alternatives", "en:soy-milks"]
        plain = {"id": "off:2", "name": "Sojadrink natur", "categories": tags}
        enriched = {**plain, "name": "Sojadrink mit Calcium"}
        self.assertEqual((None, False), fg.food_group(plain))
        self.assertEqual(("dairy", False), fg.food_group(enriched))
        self.assertEqual("milk", self.mark(enriched))
        self.assertIsNone(self.mark(plain))
        # A name that negates calcium is no fortified drink.
        for name in ("Hafermilch ohne Calcium", "Sojadrink calciumfrei"):
            with self.subTest(name=name):
                self.assertEqual((None, False), fg.food_group({**plain, "name": name}))

    def test_cream_and_whey_give_no_portion_in_any_word_of_the_name(self) -> None:
        def dairy(name: str) -> dict[str, Any]:
            return {"id": "own:1", "name": name, "food_group": "dairy"}

        for name, kind in (
            ("Bio Schlagsahne 32 %", None),
            ("Saure Sahne 10 %", None),
            ("Crème fraîche", None),
            ("Molke natur", None),
            ("Schmand 24 %", None),
            # An ingredient or a compound keeps its kind.
            ("Grießpudding mit Sahne", "milk"),
            ("Sahnejoghurt Kirsche", "yoghurt"),
            ("Ricotta, Molkeneiweißkäse", "yoghurt"),
        ):
            with self.subTest(name=name):
                self.assertEqual(kind, self.mark(dairy(name)))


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

    def test_saturated_fat_counts_only_the_components_that_state_it(self) -> None:
        # #5045: a label with 12 g fat, 4 g of it saturated, 300 kcal per 100 g,
        # and a product that states no saturated fat.
        stated = {"id": "own-1", "basis_amount": 100, "fat_g": 12, "saturated_fat_g": 4}
        silent = {"id": "own-2", "basis_amount": 100, "fat_g": 6}
        label = meal(component(stated, 100, fat_g=12, kcal=300))
        unknown = meal(component(silent, 100, fat_g=6, kcal=100))
        report = fg.group_report([label, unknown], {})
        # 4 of 12 g known fat is 33 %, 36 kcal of 300 kcal is 12 %; the second
        # entry is named, never counted as 0 (which would give 25 % and 9 %).
        self.assertEqual(
            {
                "g": 4.0,
                "known_fat_g": 12.0,
                "share_of_known_fat_pct": 33,
                "share_of_energy_pct": 12,
                "entries_without": 1,
            },
            report["saturated"],
        )
        # A component without fat has none: a product with 0 g fat and an
        # estimate with 0 g fat count as 0 g, their energy joins the base.
        fat_free = {"id": "own-3", "basis_amount": 100, "fat_g": 0}
        more = fg.group_report(
            [
                label,
                unknown,
                meal(component(fat_free, 100, fat_g=0, kcal=50)),
                meal(component(None, 1, "portion", fat_g=0, kcal=50)),
            ],
            {},
        )
        self.assertEqual(
            {
                "g": 4.0,
                "known_fat_g": 12.0,
                "share_of_known_fat_pct": 33,
                "share_of_energy_pct": 9,
                "entries_without": 1,
            },
            more["saturated"],
        )
        # An item's scale multiplies its components, like the fat.
        self.assertEqual(
            {
                "g": 8.0,
                "known_fat_g": 24.0,
                "share_of_known_fat_pct": 33,
                "share_of_energy_pct": 12,
                "entries_without": 0,
            },
            fg.group_report([{**label, "scale": 2}], {})["saturated"],
        )

    def test_saturated_fat_is_left_out_unstated_and_a_share_without_its_base(
        self,
    ) -> None:
        # Nothing states it: left out (no 0 that reads as known), like the
        # carriers when zero; the plan pack stays small.
        silent = {"id": "own-2", "basis_amount": 100, "fat_g": 6}
        for entries in ([], [meal(component(silent, 100, fat_g=6, kcal=100))]):
            self.assertNotIn("saturated", fg.group_report(entries, {}))
        # Only a fat-free component states it (0 g): known, with no fat to share.
        fat_free = meal(component(None, 1, "portion", fat_g=0, kcal=40))
        self.assertEqual(
            {
                "g": 0.0,
                "known_fat_g": 0.0,
                "share_of_energy_pct": 0,
                "entries_without": 0,
            },
            fg.group_report([fat_free], {})["saturated"],
        )
        # Known fat but no energy: only the share of the fat.
        stated = {"id": "own-1", "basis_amount": 100, "fat_g": 12, "saturated_fat_g": 4}
        no_kcal = fg.group_report([meal(component(stated, 100, fat_g=12))], {})
        self.assertEqual(
            {
                "g": 4.0,
                "known_fat_g": 12.0,
                "share_of_known_fat_pct": 33,
                "entries_without": 0,
            },
            no_kcal["saturated"],
        )
        # Saturated fat stated without the component's fat cannot be set against
        # the fat: unknown (6 of 12 g would read 50 %, not 33 %).
        fatless = {"id": "own-4", "basis_amount": 100, "saturated_fat_g": 2}
        mixed = fg.group_report(
            [meal(component(stated, 100, fat_g=12)), meal(component(fatless, 100))],
            {},
        )["saturated"]
        self.assertEqual(
            (4.0, 12.0, 33, 1),
            tuple(
                mixed[k]
                for k in (
                    "g",
                    "known_fat_g",
                    "share_of_known_fat_pct",
                    "entries_without",
                )
            ),
        )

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

    def test_carriers_count_known_portions_and_never_the_unknown(self) -> None:
        milk = bls("Vollmilch frisch, 3,5 % Fett, pasteurisiert")
        report = fg.group_report(
            [
                meal(
                    component(milk, 500, "ml"),
                    component(bls("Joghurt mild, mind. 3,5 % Fett"), 150),
                    component(bls("Gouda 48 % Fett i. Tr."), 60),
                    # Cream is dairy grams but no portion.
                    component(bls("Schlagsahne mind. 36 % Fett"), 200),
                ),
                meal(
                    component(bls("Lachs roh"), 180),
                    component(bls("Thunfisch roh"), 200),
                    component(bls("Spinat roh"), 100),
                ),
                # A portion without a size: unknown, no portions counted.
                meal(component({"id": "own-1", "name": "Skyr"}, 1, "portion")),
            ],
            {"own-1": {"food_group": "dairy"}},
        )
        # 500 ml milk are 2 portions, 150 g yoghurt 1, 60 g cheese 2; 180 g
        # salmon 1.5 (the tuna counts for fish, not as oily fish).
        self.assertEqual(
            {
                "dairy_portions": 5.0,
                "oily_fish_portions": 1.5,
                "leafy_vegetables_g": 100.0,
            },
            report["carriers"],
        )
        self.assertEqual(1, report["unknown"]["entries"])
        self.assertEqual(380.0, report["grams"]["fish"])
        # A scaled item scales its portions; no carrier leaves the key empty.
        scaled = fg.group_report([meal(component(milk, 250, "ml"), scale=2)], {})
        self.assertEqual({"dairy_portions": 2.0}, scaled["carriers"])
        plain = fg.group_report([meal(component(bls("Apfel roh"), 100))], {})
        self.assertEqual({}, plain["carriers"])
        # Portions are cut down to a tenth, never rounded up to a whole one.
        for grams, portions in ((114, 0.9), (119.9, 0.9), (120, 1.0), (126, 1.0)):
            with self.subTest(grams=grams):
                one = fg.group_report([meal(component(bls("Lachs roh"), grams))], {})
                self.assertEqual({"oily_fish_portions": portions}, one["carriers"])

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
