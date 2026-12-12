"""The top sources of a period's nutrients over MCP (#4924)."""

from __future__ import annotations

import unittest
from datetime import date
from types import SimpleNamespace
from typing import Any

from backend.coach.context import coach_context_json_size
from backend.coach.mcp_packs import PACK_CHARS, McpContextPacks
from backend.db.repositories import nutrition_macro_totals
from backend.errors import AppError
from backend.nutrition.intake_totals import add_intake_totals
from backend.nutrition.nutrient_sources import (
    SOURCE_NUTRIENTS,
    read_nutrient_sources,
    sources_review,
)

TODAY = date(2026, 12, 12)
START, END = date(2026, 11, 14), date(2026, 12, 11)


def _product(product_id: str, name: str, **values: float) -> dict[str, Any]:
    """A saved product per 100 g; a value not named is unknown."""
    return {
        "id": product_id,
        "name": name,
        "basis_amount": 100,
        "basis_unit": "g",
        **values,
    }


OATS = _product(
    "p-oats",
    "Haferflocken",
    kcal=370,
    carbs_g=60,
    protein_g=13,
    fiber_g=10,
    salt_g=0.05,
)
SKYR = _product(
    "p-skyr", "Skyr", kcal=63, carbs_g=4, protein_g=11, fiber_g=0, salt_g=0.1
)


def _part(
    product: dict[str, Any],
    amount: float,
    kcal: float,
    carbs: float | None,
    protein: float,
) -> dict[str, Any]:
    return {
        "kind": "local_product",
        "name": product["name"],
        "amount": amount,
        "unit": "g",
        "kcal": kcal,
        "carbs_g": carbs,
        "protein_g": protein,
        "fat_g": 0.0,
        "nutrition_basis": {"kind": "local_product", "product": product},
    }


def _meal(
    entry_id: str,
    day: str,
    basis: dict[str, Any],
    kcal: int,
    carbs: float | None,
    protein: float | None,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "id": entry_id,
        "meal_date": day,
        "description": entry_id,
        "source": "manual",
        "kcal": kcal,
        "carbs_g": carbs,
        "protein_g": protein,
        "fat_g": 0.0,
        "estimate_uncertain": False,
        "nutrition_basis": basis,
        **extra,
    }


def _single(
    entry_id: str,
    day: str,
    product: dict[str, Any],
    amount: float,
    kcal: int,
    carbs: float,
    protein: float,
    **extra: Any,
) -> dict[str, Any]:
    basis = {
        "kind": "local_product",
        "product": product,
        "amount": amount,
        "unit": "g",
    }
    return _meal(entry_id, day, basis, kcal, carbs, protein, **extra)


def _diary() -> list[dict[str, Any]]:
    """Seven meals worked out by hand (per 100 g: oats 370 kcal, 60 g carbs,
    13 g protein, 10 g fibre, 0.05 g salt; skyr 63 / 4 / 11 / 0 / 0.1)."""
    rice = {
        "id": "f-rice",
        "name": "Reis",
        "basis_unit": "g",
        "per_100": {
            "kcal": 130,
            "carbs_g": 28,
            "protein_g": 2.7,
            "fat_g": 0.3,
            "fiber_g": 0.4,
            "salt_g": 0,
        },
    }
    chicken = {
        "id": "f-chicken",
        "name": "Hähnchen",
        "basis_unit": "g",
        "per_100": {
            "kcal": 110,
            "carbs_g": 0,
            "protein_g": 23,
            "fat_g": 1.5,
            "fiber_g": 0,
            "salt_g": 0.15,
        },
    }
    berries = {
        "kind": "estimate",
        "name": "Beeren",
        "amount": 1,
        "unit": "portion",
        "kcal": 30,
        "carbs_g": 6,
        "protein_g": 0.5,
        "fat_g": 0.1,
        "nutrition_basis": {"kind": "estimate"},
    }
    composite = {
        "kind": "composite",
        "version": 1,
        "components": [
            _part(OATS, 60, 222, 36, 7.8),
            _part(SKYR, 100, 63, 4, 11),
            berries,
        ],
    }
    database = {
        "kind": "database",
        "ingredients": [
            {**rice, "amount": 100, "unit": "g"},
            {**chicken, "amount": 100, "unit": "g"},
        ],
    }
    return [
        _single("m1", "2026-11-20", OATS, 80, 296, 48.0, 10.4),
        _single("m2", "2026-11-20", SKYR, 200, 126, 8.0, 22.0),
        _meal("m3", "2026-11-25", composite, 315, 46.0, 19.3),
        _meal("m4", "2026-11-25", database, 240, 28.0, 25.7),
        _single(
            "m5", "2026-12-01", OATS, 100, 370, 60.0, 13.0, estimate_uncertain=True
        ),
        _meal(
            "m6",
            "2026-12-01",
            {"kind": "estimate"},
            700,
            90.0,
            25.0,
            source="coach",
        ),
        _meal("m7", "2026-12-01", {"kind": "manual"}, 200, None, 5.0),
    ]


def _rows(review: dict[str, Any], key: str) -> dict[str, dict[str, Any]]:
    return {row["name"]: row for row in review["nutrients"][key]["sources"]}


class NutrientSourcesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.review = sources_review(_diary(), START, END)
        self.nutrients = self.review["nutrients"]

    def test_the_period_counts_its_days_and_meals(self) -> None:
        self.assertEqual(
            (28, 3, 7, "2026-11-14", "2026-12-11"),
            tuple(
                self.review[k] for k in ("days", "logged_days", "meals", "start", "end")
            ),
        )
        self.assertIn("Fuelcraft's local values", self.review["values"])
        self.assertEqual(list(SOURCE_NUTRIENTS), list(self.nutrients))

    def test_energy_shares_counts_and_the_estimated_share(self) -> None:
        kcal = self.nutrients["kcal"]
        # 296 + 126 + 315 + 240 + 370 + 700 + 200 kcal in the diary.
        self.assertEqual(
            (2247, 0, 0.0), (kcal["total"], kcal["meals_unknown"], kcal["other_pct"])
        )
        self.assertEqual(
            ["ohne Produkt", "Haferflocken", "Skyr", "Reis", "Hähnchen"],
            [row["name"] for row in kcal["sources"]],
        )
        rows = _rows(self.review, "kcal")
        # Oats 296 + 222 + 370 in 3 meals, 370 of them in the flagged meal; the
        # row without a product holds the berries (30), the Coach estimate (700)
        # and the manual meal (200), 730 of them estimated.
        self.assertEqual(
            {
                "name": "Haferflocken",
                "product_id": "p-oats",
                "value": 888,
                "share_pct": 39.5,
                "meals": 3,
                "usual_amount": 80,
                "unit": "g",
                "estimated_pct": 41.7,
            },
            rows["Haferflocken"],
        )
        self.assertEqual(
            {
                "name": "ohne Produkt",
                "product_id": None,
                "value": 930,
                "share_pct": 41.4,
                "meals": 3,
                "usual_amount": None,
                "unit": None,
                "estimated_pct": 78.5,
            },
            rows["ohne Produkt"],
        )
        # Skyr: 200 g and 100 g, so 150 g is the usual amount.
        self.assertEqual(
            (189, 8.4, 2, 150, 0.0),
            tuple(
                rows["Skyr"][k]
                for k in (
                    "value",
                    "share_pct",
                    "meals",
                    "usual_amount",
                    "estimated_pct",
                )
            ),
        )
        self.assertEqual((130, 5.8), (rows["Reis"]["value"], rows["Reis"]["share_pct"]))
        self.assertEqual(
            (110, 4.9), (rows["Hähnchen"]["value"], rows["Hähnchen"]["share_pct"])
        )

    def test_a_missing_value_stays_unknown_not_zero(self) -> None:
        carbs = self.nutrients["carbs_g"]
        # The manual meal has no carbohydrate: its 200 kcal row is not zero carbs.
        self.assertEqual((280.0, 1), (carbs["total"], carbs["meals_unknown"]))
        rows = _rows(self.review, "carbs_g")
        self.assertEqual(
            [("Haferflocken", 144.0, 51.4), ("ohne Produkt", 96.0, 34.3)],
            [(n, rows[n]["value"], rows[n]["share_pct"]) for n in list(rows)[:2]],
        )
        self.assertEqual(
            (12.0, 4.3), (rows["Skyr"]["value"], rows["Skyr"]["share_pct"])
        )
        # Chicken has 0 g carbohydrate: it holds no share, so it is no row.
        self.assertNotIn("Hähnchen", rows)

    def test_protein_ranks_by_share(self) -> None:
        protein = self.nutrients["protein_g"]
        self.assertEqual(120.4, protein["total"])
        self.assertEqual(
            [
                ("Skyr", 33.0, 27.4, 0.0),
                ("Haferflocken", 31.2, 25.9, 41.7),
                ("ohne Produkt", 30.5, 25.3, 83.6),
                ("Hähnchen", 23.0, 19.1, 0.0),
                ("Reis", 2.7, 2.2, 0.0),
            ],
            [
                (r["name"], r["value"], r["share_pct"], r["estimated_pct"])
                for r in protein["sources"]
            ],
        )

    def test_fibre_and_salt_come_from_the_frozen_snapshots(self) -> None:
        fibre = self.nutrients["fiber_g"]
        # Oats 8 + 6 + 10 g and rice 0.4 g; the berries, the Coach estimate and
        # the manual meal report none, so 3 meals are unknown.
        self.assertEqual((24.4, 3), (fibre["total"], fibre["meals_unknown"]))
        self.assertEqual(
            [("Haferflocken", 24.0, 98.4), ("Reis", 0.4, 1.6)],
            [(r["name"], r["value"], r["share_pct"]) for r in fibre["sources"]],
        )
        salt = self.nutrients["salt_g"]
        self.assertEqual((0.57, 3), (salt["total"], salt["meals_unknown"]))
        self.assertEqual(
            [
                ("Skyr", 0.3, 52.6),
                ("Hähnchen", 0.15, 26.3),
                ("Haferflocken", 0.12, 21.1),
            ],
            [(r["name"], r["value"], r["share_pct"]) for r in salt["sources"]],
        )

    def test_the_totals_equal_the_diary_sums(self) -> None:
        diary = _diary()
        summary: dict[str, Any] = {"entries": diary}
        known = nutrition_macro_totals(diary)["known_macro_totals"]
        add_intake_totals(summary)
        self.assertEqual(sum(e["kcal"] for e in diary), self.nutrients["kcal"]["total"])
        for key in ("carbs_g", "protein_g"):
            self.assertAlmostEqual(known[key], self.nutrients[key]["total"], places=6)
        for key in ("fiber_g", "salt_g"):
            self.assertAlmostEqual(
                summary["known_intake_totals"][key],
                self.nutrients[key]["total"],
                delta=0.05,
            )

    def test_the_sums_follow_the_stored_totals_of_a_composite_meal(self) -> None:
        # Two components of 173.25 kcal each: the meal stores 346 whole kcal, the
        # components alone would add 346.5. The sums are the diary's.
        parts = [
            _part(OATS, 50, 173.25, 20.0, 6.0),
            _part(SKYR, 50, 173.25, 20.0, 6.0),
        ]
        meal = _meal(
            "r1",
            "2026-11-20",
            {"kind": "composite", "version": 1, "components": parts},
            346,
            40.0,
            12.0,
        )
        review = sources_review([meal], START, END)
        self.assertEqual(346, review["nutrients"]["kcal"]["total"])
        self.assertEqual(
            [173, 173], [r["value"] for r in review["nutrients"]["kcal"]["sources"]]
        )

    def test_the_usual_amount_is_unknown_when_the_units_differ(self) -> None:
        in_ml = _single("u2", "2026-11-21", OATS, 80, 296, 48.0, 10.4)
        in_ml["nutrition_basis"]["unit"] = "ml"
        meals = [_single("u1", "2026-11-20", OATS, 80, 296, 48.0, 10.4), in_ml]
        row = _rows(sources_review(meals, START, END), "kcal")["Haferflocken"]
        self.assertEqual(
            (2, None, None), (row["meals"], row["usual_amount"], row["unit"])
        )

    def test_a_stored_total_no_component_shows_is_not_lost(self) -> None:
        # The meal stores 50 g carbohydrate, its components report 0 g each.
        parts = [_part(OATS, 50, 100, 0.0, 6.0), _part(SKYR, 50, 100, 0.0, 6.0)]
        meal = _meal(
            "z1",
            "2026-11-20",
            {"kind": "composite", "version": 1, "components": parts},
            200,
            50.0,
            12.0,
        )
        carbs = sources_review([meal], START, END)["nutrients"]["carbs_g"]
        self.assertEqual(
            (50.0, 0, 0.0), (carbs["total"], carbs["meals_unknown"], carbs["other_pct"])
        )
        self.assertEqual(
            [("ohne Produkt", 50.0, 100.0, 1)],
            [
                (r["name"], r["value"], r["share_pct"], r["meals"])
                for r in carbs["sources"]
            ],
        )

    def test_a_component_without_a_value_marks_the_meal_unknown(self) -> None:
        # The meal stores 40 g carbohydrate, the skyr component has no value.
        parts = [_part(OATS, 50, 100, 20.0, 6.0), _part(SKYR, 50, 100, None, 6.0)]
        meal = _meal(
            "z2",
            "2026-11-20",
            {"kind": "composite", "version": 1, "components": parts},
            200,
            40.0,
            12.0,
        )
        review = sources_review([meal], START, END)["nutrients"]
        self.assertEqual(
            (40.0, 1), (review["carbs_g"]["total"], review["carbs_g"]["meals_unknown"])
        )
        self.assertEqual(
            [("ohne Produkt", 40.0)],
            [(r["name"], r["value"]) for r in review["carbs_g"]["sources"]],
        )
        # Protein is complete: the meal is not unknown there.
        self.assertEqual(
            (12.0, 0),
            (review["protein_g"]["total"], review["protein_g"]["meals_unknown"]),
        )
        self.assertEqual(0.0, review["carbs_g"]["sources"][0]["estimated_pct"])
        # A meal holding an estimate: its unclaimed total counts as estimated (Gitar).
        guess = {"kind": "estimate", "name": "Soße", "amount": 1, "unit": "portion",
                 "kcal": 100, "carbs_g": None, "protein_g": 6.0, "fat_g": 1.0,
                 "nutrition_basis": {"kind": "estimate"}}  # fmt: skip
        estimated = _meal(
            "z3",
            "2026-11-20",
            {"kind": "composite", "version": 1, "components": [parts[0], guess]},
            200,
            40.0,
            12.0,
        )
        carbs = sources_review([estimated], START, END)["nutrients"]["carbs_g"]
        self.assertEqual(
            [("ohne Produkt", 40.0, 100.0)],
            [(r["name"], r["value"], r["estimated_pct"]) for r in carbs["sources"]],
        )

    def test_a_component_without_a_unit_has_an_unknown_unit(self) -> None:
        bare = {k: v for k, v in OATS.items() if k != "basis_unit"}
        meal = _single("n1", "2026-11-20", bare, 80, 296, 48.0, 10.4)
        meal["nutrition_basis"]["unit"] = None
        row = _rows(sources_review([meal], START, END), "kcal")["Haferflocken"]
        self.assertEqual(
            (1, None, None), (row["meals"], row["usual_amount"], row["unit"])
        )

    def test_only_the_top_ten_are_listed_and_the_rest_is_named(self) -> None:
        meals = [
            _single(
                f"t{n}",
                f"2026-11-{14 + n:02d}",
                _product(f"p{n}", f"Produkt {n}", kcal=100),
                100,
                100 + n,
                0.0,
                0.0,
            )
            for n in range(12)
        ]
        kcal = sources_review(meals, START, END)["nutrients"]["kcal"]
        self.assertEqual(10, len(kcal["sources"]))
        self.assertEqual("Produkt 11", kcal["sources"][0]["name"])
        # Produkt 0 and 1: 100 + 101 of 1266 kcal.
        self.assertEqual(15.9, kcal["other_pct"])

    def test_an_empty_period_has_no_totals(self) -> None:
        review = sources_review([], START, END)
        self.assertEqual(0, review["meals"])
        for nutrient in review["nutrients"].values():
            self.assertEqual(
                (None, [], None),
                (nutrient["total"], nutrient["sources"], nutrient["other_pct"]),
            )

    def test_the_read_takes_the_closed_days_before_today(self) -> None:
        asked: list[tuple[str, str]] = []

        def entries(start: str, end: str) -> list[dict[str, Any]]:
            asked.append((start, end))
            return _diary()

        review = read_nutrient_sources(28, today=TODAY, entries=entries)
        self.assertEqual([("2026-11-14", "2026-12-11")], asked)
        self.assertEqual(("2026-11-14", "2026-12-11"), (review["start"], review["end"]))
        for wrong in (30, "365", True, None):
            with self.subTest(days=wrong), self.assertRaises(AppError):
                read_nutrient_sources(wrong, today=TODAY, entries=entries)


def _pack(entries: list[dict[str, Any]], **arguments: Any) -> dict[str, Any]:
    reads: Any = SimpleNamespace(
        context_sections=lambda sections: (sections, {k: {} for k in sections})
    )
    return McpContextPacks(
        lambda: reads,
        lambda: TODAY,
        sources=lambda days: read_nutrient_sources(
            days, today=TODAY, entries=lambda start, end: entries
        ),
    ).build({"task": "sources", **arguments})


class NutrientSourcesPackTests(unittest.TestCase):
    def test_a_year_of_many_products_fits_the_pack(self) -> None:
        # 60 products with the longest names over a year: every nutrient lists its
        # top 10, so 50 rows, and the pack stays within its budget.
        products = [
            _product(
                f"p{n}",
                f"Produkt {n} " + "x" * 190,
                kcal=100 + n,
                carbs_g=10 + n,
                protein_g=5 + n,
                fiber_g=1 + n,
                salt_g=0.1 + n / 100,
            )
            for n in range(60)
        ]
        meals = [
            _single(
                f"y{day}",
                f"2026-{1 + day // 31:02d}-{1 + day % 28:02d}",
                products[day % 60],
                100,
                100 + day % 60,
                10.0 + day % 60,
                5.0 + day % 60,
            )
            for day in range(360)
        ]
        pack = _pack(meals)
        self.assertEqual("sources", pack["pack"])
        self.assertTrue(pack["projection"]["complete"])
        self.assertLessEqual(coach_context_json_size(pack), PACK_CHARS)
        sources = pack["facts"]["sources"]
        self.assertEqual(
            [10] * 5, [len(n["sources"]) for n in sources["nutrients"].values()]
        )
        self.assertEqual(365, sources["days"])
        self.assertEqual(["durable_profile"], list(pack["facts"]["context"]))
        self.assertIn("read_nutrition", pack["more"])

    def test_the_sources_task_needs_its_read(self) -> None:
        reads: Any = SimpleNamespace()
        weeks = McpContextPacks(lambda: reads, lambda: TODAY, lambda days: {})
        with self.assertRaises(AppError) as raised:
            weeks.build({"task": "sources"})
        self.assertEqual("unknown_pack", raised.exception.reason)


if __name__ == "__main__":
    unittest.main()
