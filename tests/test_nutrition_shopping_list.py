"""The shopping list of the draft meals of today to today + 7 (#4933, #4994)."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

from support import dispatch_route

from backend.coach.mcp_packs import McpContextPacks
from backend.errors import AppError
from backend.http_api.nutrition import NutritionGetRoutes, NutritionPutRoutes
from backend.http_api.route_table import Access
from backend.nutrition import shopping_list as sl

TODAY = date(2026, 12, 13)

SKYR: dict[str, Any] = {
    "id": "p-skyr",
    "name": "Skyr natur",
    "package_amount": 500,
    "package_unit": "g",
}
OATS: dict[str, Any] = {
    "id": "p-oats",
    "name": "Haferflocken",
    "package_amount": None,
    "package_unit": None,
}
RICE = {"id": "f-rice", "name": "Reis roh"}


def _product(product: dict[str, Any], amount: float, unit: str = "g") -> dict[str, Any]:
    return {
        "kind": "local_product",
        "name": product["name"],
        "amount": amount,
        "unit": unit,
        "nutrition_basis": {
            "kind": "local_product",
            "product": {"id": product["id"], "name": product["name"]},
            "amount": amount,
            "unit": unit,
        },
    }


def _draft(draft_id: str, description: str, basis: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": draft_id,
        "meal_date": "2026-12-13",
        "description": description,
        "planned": True,
        "nutrition_basis": basis,
    }


def _composite(*components: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "composite", "version": 1, "components": list(components)}


def _service(
    drafts: list[dict[str, Any]], state: dict[str, Any]
) -> sl.ShoppingListService:
    products = {p["id"]: p for p in (SKYR, OATS)}
    return sl.ShoppingListService(
        lambda: TODAY,
        lambda start, end: drafts,
        lambda ids: {i: products[i] for i in ids if i in products},
        lambda: state.get("value"),
        lambda value: state.update(value=value),
    )


DRAFTS = [
    _draft(
        "d1",
        "Skyr mit Haferflocken",
        _composite(_product(SKYR, 400), _product(OATS, 80)),
    ),
    # A single product as a draft: its basis is the product with the amount.
    _draft("d2", "Skyr", _product(SKYR, 350)["nutrition_basis"]),
    _draft(
        "d3",
        "Reis mit Huhn",
        _composite(
            {
                "kind": "database",
                "name": "Reis roh",
                "amount": 120,
                "unit": "g",
                "nutrition_basis": {
                    "kind": "database",
                    "food": {"id": "f-rice", "name": "Reis roh"},
                },
            },
            {
                "kind": "estimate",
                "name": "Hähnchen",
                "amount": 1,
                "unit": "portion",
                "nutrition_basis": {"kind": "estimate"},
            },
        ),
    ),
    _draft("d4", "Brot mit Honig", {"kind": "manual"}),
]


def _pot_draft(draft_id: str, day: str, amount: str, **extra: Any) -> dict[str, Any]:
    """A draft of the pot "Chili" (#5000): 100 g Skyr in its basis per draft."""
    return {
        **_draft(
            draft_id,
            f"Chili · {amount}: Bohnen",
            _composite(_product(SKYR, 100)),
        ),
        "meal_date": day,
        "logged_at": f"{day}T19:00:00",
        **extra,
    }


CHILI = {
    "template_id": "t-chili",
    "name": "Chili",
    "cooked_weight_g": 2400.0,
    "remaining_g": 900.0,
}


class PotShoppingTests(unittest.TestCase):
    """Drafts a cooked pot's remainder covers buy nothing (#5000)."""

    def _read(self, drafts: list[dict[str, Any]], pots: list[Any]) -> dict[str, Any]:
        service = _service(drafts, {})
        service._pots = lambda: pots
        return service.read()

    def test_the_remainder_covers_the_earliest_drafts_and_a_part_of_the_next(
        self,
    ) -> None:
        drafts = [
            # Linked by template_id; a share of the pot is that share of its cook.
            _pot_draft("a", "2026-12-13", "0,25 Portionen", template_id="t-chili"),
            # Before v41: by its name; 600 g of which 300 g are left to cover.
            _pot_draft("b", "2026-12-14", "600 g von 2400 g"),
            # Its grams cannot be read: bought whole.
            _pot_draft("c", "2026-12-15", "etwas", template_id="t-chili"),
            # Another pot's draft is not this pot's.
            _pot_draft("d", "2026-12-15", "600 g von 2400 g", template_id="t-other"),
        ]
        read = self._read(drafts, [CHILI])
        # a: 0 of 100 g, b: half (300 of 600 g uncovered), c and d whole.
        self.assertEqual([250.0], [row["amount"] for row in read["items"]])
        self.assertEqual([{"name": "Chili", "covered_g": 900.0}], read["from_pots"])

    def test_without_a_remainder_every_draft_buys_again(self) -> None:
        drafts = [_pot_draft("a", "2026-12-13", "600 g von 2400 g")]
        self.assertEqual([], self._read(drafts, [CHILI])["items"])
        read = self._read(drafts, [])
        self.assertEqual(
            ([100.0], []), ([r["amount"] for r in read["items"]], read["from_pots"])
        )


class ShoppingListTests(unittest.TestCase):
    def test_rows_total_the_products_of_every_draft_with_packages_and_text_rows(
        self,
    ) -> None:
        items, text = sl.list_items(DRAFTS, {p["id"]: p for p in (SKYR, OATS)})
        by_name = {str(row["name"]): row for row in items}
        # 400 g + 350 g of one product over 2 drafts: 750 g, 2 packages of 500 g.
        self.assertEqual(
            (750.0, "g", 2, {"amount": 500.0, "unit": "g"}, 2),
            tuple(
                by_name["Skyr natur"][k]
                for k in ("amount", "unit", "packages", "package_size", "meals")
            ),
        )
        # No package size on the product: the amount alone.
        self.assertEqual(
            (80.0, None),
            (by_name["Haferflocken"]["amount"], by_name["Haferflocken"]["packages"]),
        )
        # A database food counts, its package size is not known.
        self.assertEqual(
            ("food", 120.0, None),
            tuple(by_name["Reis roh"][k] for k in ("kind", "amount", "packages")),
        )
        self.assertEqual(
            ["Hähnchen", "Brot mit Honig"],
            sorted([r["name"] for r in text], reverse=True),
        )
        self.assertEqual(
            ["Haferflocken", "Reis roh", "Skyr natur"], [r["name"] for r in items]
        )

    def test_an_estimated_draft_buys_nothing_until_its_mark_goes(self) -> None:
        # The eating-out placeholder (#5003) and any other estimated draft.
        away = {
            **_draft("e1", "Restaurant: Italiener", {"kind": "manual"}),
            "estimate_uncertain": True,
        }
        skyr = {
            **_draft("e2", "Skyr", _product(SKYR, 350)["nutrition_basis"]),
            "estimate_uncertain": True,
        }
        self.assertEqual(([], []), sl.list_items([away, skyr], {"p-skyr": SKYR}))
        items, text = sl.list_items(
            [
                {**away, "estimate_uncertain": False},
                {**skyr, "estimate_uncertain": False},
            ],
            {"p-skyr": SKYR},
        )
        self.assertEqual(
            (["Skyr natur"], ["Restaurant: Italiener"]),
            ([r["name"] for r in items], [r["name"] for r in text]),
        )

    def test_the_same_product_in_another_unit_is_another_row_and_packages_need_the_same_unit(
        self,
    ) -> None:
        drafts = [
            _draft(
                "a", "x", _composite(_product(SKYR, 400), _product(SKYR, 2, "package"))
            ),
            _draft("b", "y", _composite(_product(SKYR, 400, "ml"))),
        ]
        items, _ = sl.list_items(drafts, {"p-skyr": SKYR})
        rows = {(r["unit"]): r for r in items}
        self.assertEqual(3, len(items))
        self.assertEqual(1, rows["g"]["packages"])
        self.assertEqual(2, rows["package"]["packages"])
        self.assertIsNone(rows["ml"]["packages"])

    def test_the_list_reads_the_drafts_of_today_to_plus_seven(self) -> None:
        asked: list[tuple[date, date]] = []

        def drafts(start: date, end: date) -> list[dict[str, Any]]:
            asked.append((start, end))
            return []

        service = sl.ShoppingListService(
            lambda: TODAY,
            drafts,
            lambda ids: {},
            lambda: None,
            lambda value: None,
        )
        found = service.read()
        self.assertEqual([(TODAY, date(2026, 12, 20))], asked)
        self.assertEqual(
            ("2026-12-13", "2026-12-20", [], [], 0),
            (
                found["start"],
                found["end"],
                found["items"],
                found["without_product"],
                found["open"],
            ),
        )

    def test_a_check_holds_while_the_total_is_unchanged_and_goes_with_the_row(
        self,
    ) -> None:
        state: dict[str, Any] = {}
        drafts = list(DRAFTS)
        service = _service(drafts, state)
        key = "product:p-skyr:g"
        self.assertEqual(5, service.read()["open"])
        after = service.check(key, True)
        self.assertEqual(4, after["open"])
        self.assertTrue(next(r for r in after["items"] if r["key"] == key)["checked"])
        # The same call again changes nothing; unchecking opens the row.
        self.assertEqual(after, service.check(key, True))
        self.assertEqual(5, service.check(key, False)["open"])
        service.check(key, True)
        # A draft changes another row's amount: its check stays. This row's
        # total grows (more to buy): its check is gone.
        drafts.append(_draft("d5", "Skyr", _composite(_product(SKYR, 100))))
        grown = service.read()
        self.assertFalse(next(r for r in grown["items"] if r["key"] == key)["checked"])
        # A removed draft shrinks it back: the old total counts as unchanged.
        drafts.pop()
        self.assertTrue(
            next(r for r in service.read()["items"] if r["key"] == key)["checked"]
        )
        # A row that is gone drops its mark with the next write.
        drafts[:] = [d for d in drafts if d["id"] != "d1" and d["id"] != "d2"]
        service.check(service.read()["items"][0]["key"], True)
        self.assertNotIn(key, json.loads(state["value"]))

    def test_a_text_row_reopens_when_another_draft_names_the_same_text(self) -> None:
        drafts = [_draft("d4", "Brot mit Honig", {"kind": "manual"})]
        service = _service(drafts, {})
        key = sl._text_key("Brot mit Honig")
        self.assertTrue(service.check(key, True)["without_product"][0]["checked"])
        drafts.append(_draft("d6", "Brot mit Honig", {"kind": "manual"}))
        again = service.read()["without_product"][0]
        self.assertEqual((2, False), (again["meals"], again["checked"]))

    def test_a_mark_needs_a_boolean_and_a_row_of_the_list(self) -> None:
        service = _service(list(DRAFTS), {})
        for key, checked, reason in (
            (None, True, "invalid_shopping"),
            ("product:p-skyr:g", "ja", "invalid_shopping"),
            ("product:nope:g", True, "unknown_shopping_item"),
        ):
            with (
                self.subTest(key=key, checked=checked),
                self.assertRaises(AppError) as raised,
            ):
                service.check(key, checked)
            self.assertEqual(reason, raised.exception.reason)

    def test_a_damaged_state_reads_as_no_marks(self) -> None:
        for value in ("{", "[]", '{"product:p-skyr:g": "ja"}'):
            with self.subTest(value=value):
                found = _service(list(DRAFTS), {"value": value}).read()
                self.assertEqual(5, found["open"])

    def test_the_routes_read_with_a_session_and_mark_with_csrf(self) -> None:
        service = _service(list(DRAFTS), {})
        get = NutritionGetRoutes(
            Mock(),
            Mock(),
            lambda: datetime(2026, 12, 13, 12, 0, tzinfo=UTC),
            shopping=lambda: service,
        )
        put = NutritionPutRoutes(Mock(), shopping=lambda: service)
        read = next(r for r in get.routes() if r.path == "/api/nutrition/shopping")
        mark = next(
            r for r in put.routes() if r.path == "/api/nutrition/shopping/check"
        )
        self.assertEqual(
            [("GET", Access.SESSION), ("PUT", Access.SESSION_CSRF)],
            [(read.method, read.access), (mark.method, mark.access)],
        )
        handler = Mock()
        dispatch_route(get, handler, "/api/nutrition/shopping")
        self.assertEqual(5, handler.send_json.call_args.args[1]["open"])
        handler.read_json.return_value = {"key": "product:p-skyr:g", "checked": True}
        dispatch_route(put, handler, "/api/nutrition/shopping/check", method="PUT")
        self.assertEqual(4, handler.send_json.call_args.args[1]["open"])
        # Without the service neither route exists.
        self.assertFalse(
            [r for r in NutritionPutRoutes(Mock()).routes() if "shopping" in r.path]
        )

    def test_the_shopping_pack_task_carries_the_list_and_needs_its_read(self) -> None:
        reads: Any = SimpleNamespace(
            context_sections=lambda sections: (sections, {k: {} for k in sections})
        )
        listed = {"shopping": {"items": [{"name": "Skyr natur"}]}}
        pack = McpContextPacks(
            lambda: reads, lambda: TODAY, shopping=lambda: listed
        ).build({"task": "shopping"})
        self.assertEqual("Skyr natur", pack["facts"]["shopping"]["items"][0]["name"])
        self.assertIn("plan", pack["more"])
        with self.assertRaises(AppError) as raised:
            McpContextPacks(lambda: reads, lambda: TODAY).build({"task": "shopping"})
        self.assertEqual("unknown_pack", raised.exception.reason)


if __name__ == "__main__":
    unittest.main()
