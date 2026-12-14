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
# What a row says of its mark (#5002), in this order.
_BOUGHT_FIELDS = ("checked", "bought", "open_amount", "open_packages")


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
        # This row's total grows: it is open again, with only the difference.
        drafts.append(_draft("d5", "Skyr", _composite(_product(SKYR, 100))))
        grown = next(r for r in service.read()["items"] if r["key"] == key)
        self.assertEqual(
            (False, 750.0, 100.0, 1), tuple(grown[k] for k in _BOUGHT_FIELDS)
        )
        # A removed draft shrinks it back: it is checked again.
        drafts.pop()
        self.assertTrue(
            next(r for r in service.read()["items"] if r["key"] == key)["checked"]
        )
        # A row that is gone drops its mark with the next write.
        drafts[:] = [d for d in drafts if d["id"] != "d1" and d["id"] != "d2"]
        service.check(service.read()["items"][0]["key"], True)
        self.assertNotIn(key, json.loads(state["value"]))

    def test_a_check_stores_the_bought_amount_and_growth_leaves_the_difference(
        self,
    ) -> None:
        state: dict[str, Any] = {}
        drafts = [_draft("a", "Skyr", _composite(_product(SKYR, 1500)))]
        service = _service(drafts, state)
        key = "product:p-skyr:g"

        def row() -> dict[str, Any]:
            return service.read()["items"][0]

        def fields() -> tuple[Any, ...]:
            return tuple(row()[k] for k in _BOUGHT_FIELDS)

        # Not bought: all of it is open, with its packages.
        self.assertEqual((False, None, 1500.0, 3), fields())
        service.check(key, True)
        self.assertEqual({key: 1500.0}, json.loads(state["value"]))
        self.assertEqual((True, 1500.0, 0.0, 0), fields())
        # 300 g more: open again with only 300 g (1 package) to buy; the row
        # keeps the total planned next to the amount bought.
        drafts.append(_draft("b", "Skyr", _composite(_product(SKYR, 300))))
        self.assertEqual((False, 1500.0, 300.0, 1), fields())
        self.assertEqual((1800.0, 4), (row()["amount"], row()["packages"]))
        self.assertEqual(1, service.read()["open"])
        # Checking again buys the new total.
        service.check(key, True)
        self.assertEqual({key: 1800.0}, json.loads(state["value"]))
        self.assertTrue(row()["checked"])
        # Less planned keeps it checked; checking again changes nothing, and
        # unchecking clears the amount bought.
        drafts.pop()
        self.assertEqual((True, 1800.0, 0.0, 0), fields())
        service.check(key, True)
        self.assertEqual({key: 1800.0}, json.loads(state["value"]))
        service.check(key, False)
        self.assertEqual((False, None, 1500.0, 3), fields())
        self.assertEqual({}, json.loads(state["value"]))

    def test_an_old_mark_is_the_bought_amount_and_a_text_mark_counts_drafts(
        self,
    ) -> None:
        # Before #5002 a mark was the row's total when checked: the same number.
        old = {"product:p-skyr:g": 750.0, sl._text_key("Brot mit Honig"): 1.0}
        found = _service(list(DRAFTS), {"value": json.dumps(old)}).read()
        skyr = next(r for r in found["items"] if r["key"] == "product:p-skyr:g")
        bread = next(
            r for r in found["without_product"] if r["name"] == "Brot mit Honig"
        )
        self.assertEqual((True, 750.0), (skyr["checked"], skyr["bought"]))
        self.assertTrue(bread["checked"])
        self.assertEqual(3, found["open"])

    def test_the_list_ends_on_the_chosen_day_and_refuses_one_outside_the_week(
        self,
    ) -> None:
        def entry(day: int, amount: float) -> dict[str, Any]:
            return {
                **_draft(f"d{day}", "Skyr", _composite(_product(SKYR, amount))),
                "meal_date": f"2026-12-{day}",
            }

        drafts = [entry(13, 100), entry(15, 200), entry(18, 400)]

        def drafts_between(start: date, end: date) -> list[dict[str, Any]]:
            span = (start.isoformat(), end.isoformat())
            return [d for d in drafts if span[0] <= d["meal_date"] <= span[1]]

        state: dict[str, Any] = {}
        service = sl.ShoppingListService(
            lambda: TODAY,
            drafts_between,
            lambda ids: {"p-skyr": SKYR},
            lambda: state.get("value"),
            lambda value: state.update(value=value),
        )

        def total(until: str | None) -> tuple[str, float]:
            found = service.read(until)
            return found["end"], found["items"][0]["amount"]

        # Without a choice: today + 7. A chosen day: only the drafts up to it.
        self.assertEqual(("2026-12-20", 700.0), total(None))
        self.assertEqual(("2026-12-15", 300.0), total("2026-12-15"))
        self.assertEqual(("2026-12-13", 100.0), total("2026-12-13"))
        self.assertEqual(("2026-12-20", 700.0), total("2026-12-20"))
        # A check of the short list buys what it shows; the whole week then has
        # the rest open and a shorter list stays checked.
        service.check("product:p-skyr:g", True, "2026-12-15")
        whole = service.read()["items"][0]
        self.assertEqual(
            (False, 300.0, 400.0),
            (whole["checked"], whole["bought"], whole["open_amount"]),
        )
        self.assertTrue(service.read("2026-12-13")["items"][0]["checked"])
        for until in ("2026-12-12", "2026-12-21", "morgen", "20261215", "", 5):
            with self.subTest(until=until), self.assertRaises(AppError) as raised:
                service.read(until)
            self.assertEqual(
                (400, "invalid_shopping_range"),
                (raised.exception.status, raised.exception.reason),
            )
        with self.assertRaises(AppError):
            service.check("product:p-skyr:g", True, "2026-12-21")
        # A check of a short list drops no mark of a row beyond its end.
        drafts.append({**entry(19, 50), "id": "other"})
        drafts[-1]["nutrition_basis"] = _product(OATS, 50)["nutrition_basis"]
        service.check("product:p-oats:g", True, "2026-12-20")
        service.check("product:p-skyr:g", True, "2026-12-15")
        self.assertEqual(
            {"product:p-oats:g", "product:p-skyr:g"}, set(json.loads(state["value"]))
        )
        # A row only beyond the chosen day is no row of that list.
        with self.assertRaises(AppError) as unknown:
            service.check("product:p-oats:g", True, "2026-12-15")
        self.assertEqual("unknown_shopping_item", unknown.exception.reason)

    def test_the_whole_packages_bought_leave_a_remainder_while_the_row_is_checked(
        self,
    ) -> None:
        drafts = [
            _draft(
                "a",
                "Frühstück",
                _composite(
                    _product(SKYR, 480),
                    _product(OATS, 80),
                    _product(SKYR, 1, "package"),
                ),
            )
        ]
        service = _service(drafts, {})
        self.assertEqual([], service.read()["leftovers"])
        # 480 g in 500 g packages: 1 package bought, 20 g over.
        remainder = {
            "key": "product:p-skyr:g",
            "name": "Skyr natur",
            "amount": 20.0,
            "unit": "g",
        }
        self.assertEqual(
            [remainder], service.check(remainder["key"], True)["leftovers"]
        )
        # No package size known (oats), or counted in packages: no remainder.
        service.check("product:p-oats:g", True)
        found = service.check("product:p-skyr:package", True)
        self.assertEqual([remainder], found["leftovers"])
        # 20 g more are planned: open again, no remainder; bought again, the
        # package is used up exactly.
        drafts.append(_draft("b", "Mehr", _composite(_product(SKYR, 20))))
        self.assertEqual([], service.read()["leftovers"])
        self.assertEqual([], service.check(remainder["key"], True)["leftovers"])
        # Only 300 g planned of the 500 g bought: 200 g over.
        drafts[:] = [_draft("c", "Weniger", _composite(_product(SKYR, 300)))]
        self.assertEqual([200.0], [r["amount"] for r in service.read()["leftovers"]])
        # Unchecking takes the remainder along.
        self.assertEqual([], service.check(remainder["key"], False)["leftovers"])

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
        # The query's `until` ends the list; one outside the week is a 400.
        dispatch_route(get, handler, "/api/nutrition/shopping?until=2026-12-15")
        self.assertEqual("2026-12-15", handler.send_json.call_args.args[1]["end"])
        with self.assertRaises(AppError) as refused:
            dispatch_route(get, handler, "/api/nutrition/shopping?until=2026-12-30")
        self.assertEqual("invalid_shopping_range", refused.exception.reason)
        handler.read_json.return_value = {
            "key": "product:p-skyr:g",
            "checked": True,
            "until": "2026-12-15",
        }
        dispatch_route(put, handler, "/api/nutrition/shopping/check", method="PUT")
        self.assertEqual(
            ("2026-12-15", 4),
            tuple(handler.send_json.call_args.args[1][k] for k in ("end", "open")),
        )
        # A check queued offline that arrives after its last day counts up to
        # today instead of being refused; a malformed day is still a 400.
        handler.read_json.return_value = {
            "key": "product:p-skyr:g",
            "checked": True,
            "until": "2026-12-10",
        }
        dispatch_route(put, handler, "/api/nutrition/shopping/check", method="PUT")
        self.assertEqual("2026-12-13", handler.send_json.call_args.args[1]["end"])
        handler.read_json.return_value = {
            "key": "product:p-skyr:g",
            "checked": True,
            "until": "2026-1-1",
        }
        with self.assertRaises(AppError):
            dispatch_route(put, handler, "/api/nutrition/shopping/check", method="PUT")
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
