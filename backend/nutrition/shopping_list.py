"""The shopping list of the draft meals of today to a chosen day, today + 7 at
most (#4933, #4994, #5002).

One row per product (a saved product or a database food) and unit: the total
amount over every draft's components, from the snapshot each draft stored,
with the number of packages where the saved product's package size is known in
the same unit. Components and drafts without a product are listed as text.
Nothing is stored but the check marks, in key/value state: a product row's
mark is the amount bought (its total when checked); a larger total later
leaves only the difference to buy, a smaller or equal one keeps it checked.
A text row's mark is the number of drafts it stands in. A mark is dropped
with its row. The whole packages bought beyond the plan are listed as
leftovers. Reads only.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from typing import Any, Final

from backend.errors import AppError
from backend.nutrition.diary import DRAFT_DAYS_AHEAD
from backend.nutrition.pot_cooks import pot_shares

KV_KEY: Final = "shopping_checks"
# Every draft day, today to today + 7 since #4994; the list ends there unless
# a day up to it is chosen (#5002).
HORIZON_DAYS: Final = DRAFT_DAYS_AHEAD
UNKNOWN_ITEM: Final = "Der Posten steht nicht mehr auf der Liste."
INVALID_RANGE: Final = "until muss ein Tag von heute bis heute + 7 sein."


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value > 0 else None


def _id(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _parts(entry: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What one draft is made of: ``kind`` (product or food), ``id``, ``name``,
    ``amount`` and ``unit`` per part with a product; a part without one has
    only its ``name`` (``kind`` text)."""
    basis = entry.get("nutrition_basis") or {}
    kind = basis.get("kind")
    if kind == "composite":
        found = [
            _part(
                component.get("nutrition_basis") or {},
                component.get("name"),
                component.get("amount"),
                component.get("unit"),
            )
            for component in basis.get("components") or ()
            if isinstance(component, dict)
        ]
    elif kind == "database":
        ingredients = basis.get("ingredients")
        if ingredients is None:
            ingredients = [{**(basis.get("food") or {}), "amount": basis.get("amount")}]
        found = [
            {
                "kind": "food",
                "id": _id(item.get("id")),
                "name": item.get("name"),
                "amount": _number(item.get("amount")),
                "unit": item.get("unit") or "g",
            }
            for item in ingredients
            if isinstance(item, dict)
        ]
    elif kind == "local_product":
        found = [_part(basis, None, basis.get("amount"), basis.get("unit"))]
    else:
        found = []
    return found or [
        {"kind": "text", "name": str(entry.get("description") or "").strip()}
    ]


def _part(
    basis: Mapping[str, Any], name: Any, amount: Any, unit: Any
) -> dict[str, Any]:
    """One component: its saved product or database food, else its text."""
    product = basis.get("product") if basis.get("kind") == "local_product" else None
    food = basis.get("food") if basis.get("kind") == "database" else None
    source, found = ("product", product) if product else ("food", food)
    if isinstance(found, dict) and _id(found.get("id")) and _number(amount):
        return {
            "kind": source,
            "id": found["id"],
            "name": found.get("name") or name,
            "amount": _number(amount),
            "unit": unit or found.get("basis_unit") or "g",
        }
    return {"kind": "text", "name": str(name or "").strip()}


def _text_key(name: str) -> str:
    digest = hashlib.sha1(name.casefold().encode("utf-8"), usedforsecurity=False)
    return f"text:{digest.hexdigest()[:12]}"


def _packages(
    amount: float, unit: str, product: Mapping[str, Any] | None
) -> tuple[int | None, dict[str, Any] | None]:
    """Whole packages to buy and the package size, where the product's size is
    known in the unit of the amount (or the amount is counted in packages)."""
    if unit == "package":
        return math.ceil(amount - 1e-9), None
    size = _number((product or {}).get("package_amount"))
    if size is None or (product or {}).get("package_unit") != unit:
        return None, None
    return math.ceil(amount / size - 1e-9), {"amount": size, "unit": unit}


def list_items(
    drafts: Sequence[Mapping[str, Any]],
    products: Mapping[str, Mapping[str, Any]],
    shares: Mapping[str, float] | None = None,
    marks: Mapping[str, float] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The rows of ``drafts`` with a product, and those without, each with the
    number of drafts it stands in and what its ``marks`` say; rows sorted by
    name. A draft with estimated amounts (an eating-out placeholder, #5003)
    buys nothing; one a remaining pot covers only its ``shares`` part (#5000)."""
    marks = marks or {}
    rows: dict[str, dict[str, Any]] = {}
    for draft in drafts:
        share = (shares or {}).get(str(draft.get("id")), 1.0)
        if draft.get("estimate_uncertain") or share <= 0:
            continue
        for part in _parts(draft):
            row = _row(rows, part, products, share)
            if row is not None:
                row["meals"].add(draft.get("id"))
    items, text = [], []
    for row in sorted(rows.values(), key=lambda r: str(r["name"]).casefold()):
        if row["kind"] == "text":
            meals = len(row["meals"])
            text.append(
                {
                    "key": row["key"],
                    "name": row["name"],
                    "meals": meals,
                    # A new draft with the same text reopens it.
                    "checked": marks.get(row["key"]) == meals,
                }
            )
        else:
            items.append(_item(row, marks.get(row["key"])))
    return items, text


def _row(
    rows: dict[str, dict[str, Any]],
    part: Mapping[str, Any],
    products: Mapping[str, Mapping[str, Any]],
    share: float = 1.0,
) -> dict[str, Any] | None:
    """The row ``part`` belongs to, made when it is new, its amount (times
    ``share``) added; None for a text part without a name."""
    if part["kind"] == "text":
        if not part["name"]:
            return None
        key = _text_key(part["name"])
        return rows.setdefault(
            key, {"key": key, "kind": "text", "name": part["name"], "meals": set()}
        )
    key = f"{part['kind']}:{part['id']}:{part['unit']}"
    live = products.get(part["id"]) if part["kind"] == "product" else None
    row = rows.setdefault(
        key,
        {
            "key": key,
            "kind": part["kind"],
            "name": (live or {}).get("name") or part["name"] or "Produkt",
            "unit": part["unit"],
            "amount": 0.0,
            "meals": set(),
            "product": live,
        },
    )
    row["amount"] += part["amount"] * share
    return row


def _item(row: Mapping[str, Any], bought: float | None) -> dict[str, Any]:
    """A product row: ``bought`` is the amount its mark says (None: not
    bought); ``open_amount`` what is still to buy, with its packages."""
    amount = round(row["amount"], 1)
    bought = bought if bought and bought > 0 else None
    open_amount = max(round(amount - (bought or 0), 1), 0.0)
    packages, size = _packages(amount, row["unit"], row["product"])
    return {
        "key": row["key"],
        "kind": row["kind"],
        "name": row["name"],
        "amount": amount,
        "unit": row["unit"],
        "packages": packages,
        "package_size": size,
        "meals": len(row["meals"]),
        "bought": bought,
        "open_amount": open_amount,
        "open_packages": _packages(open_amount, row["unit"], row["product"])[0],
        "checked": bought is not None and open_amount == 0,
    }


def _leftovers(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """What the whole packages bought of each checked row leave over the plan,
    where the package size is known."""
    found = []
    for item in items:
        size = (item["package_size"] or {}).get("amount")
        if not (item["checked"] and size):
            continue
        left = round(math.ceil(item["bought"] / size - 1e-9) * size - item["amount"], 1)
        if left > 0:
            found.append(
                {
                    "key": item["key"],
                    "name": item["name"],
                    "amount": left,
                    "unit": item["unit"],
                }
            )
    return found


class ShoppingListService:
    """The list and its check marks."""

    def __init__(
        self,
        today: Callable[[], date],
        drafts: Callable[[date, date], Sequence[Mapping[str, Any]]],
        products: Callable[[Sequence[str]], Mapping[str, Mapping[str, Any]]],
        read_state: Callable[[], str | None],
        write_state: Callable[[str], None],
        pots: Callable[[], Sequence[Mapping[str, Any]]] = tuple,
    ) -> None:
        self._today = today
        self._drafts = drafts
        self._products = products
        self._read_state = read_state
        self._write_state = write_state
        # The cooked pots with a remainder (#5000), which cover their drafts.
        self._pots = pots

    def _marks(self) -> dict[str, float]:
        try:
            marks = json.loads(self._read_state() or "{}")
        except ValueError:
            return {}
        return (
            {k: v for k, v in marks.items() if isinstance(v, (int, float))}
            if isinstance(marks, dict)
            else {}
        )

    def _last(self, first: date, until: Any) -> date:
        """The last day of the list: ``until`` (an ISO day of today to today +
        7), else today + 7."""
        horizon = first + timedelta(days=HORIZON_DAYS)
        if until is None:
            return horizon
        try:
            last = date.fromisoformat(until)
        except TypeError, ValueError:
            last = None
        if last is None or last.isoformat() != until or not first <= last <= horizon:
            raise AppError(400, INVALID_RANGE, reason="invalid_shopping_range")
        return last

    def _rows(
        self, until: Any, marks: Mapping[str, float]
    ) -> tuple[date, date, list[dict[str, Any]], list[dict[str, Any]], list[Any]]:
        first = self._today()
        last = self._last(first, until)
        drafts = self._drafts(first, last)
        shares, used = pot_shares(drafts, self._pots()) if drafts else ({}, [])
        ids = sorted(
            {
                part["id"]
                for draft in drafts
                for part in _parts(draft)
                if part["kind"] == "product"
            }
        )
        items, text = list_items(
            drafts, self._products(ids) if ids else {}, shares, marks
        )
        return first, last, items, text, used

    def read(self, until: Any = None) -> dict[str, Any]:
        first, last, items, text, used = self._rows(until, self._marks())
        return {
            "ok": True,
            "start": first.isoformat(),
            "end": last.isoformat(),
            "items": items,
            "without_product": text,
            # The grams of each cooked pot that its drafts take instead of buying.
            "from_pots": used,
            # What the whole packages bought leave over, per checked row (#5002).
            "leftovers": _leftovers(items),
            "open": sum(not row["checked"] for row in (*items, *text)),
        }

    def check(self, key: Any, checked: Any, until: Any = None) -> dict[str, Any]:
        """Mark a row of the list up to ``until`` bought (its total is the
        amount bought) or open; marks of rows gone from today to today + 7 are
        dropped."""
        if not isinstance(key, str) or not isinstance(checked, bool):
            raise AppError(
                400, "key und checked sind erforderlich.", reason="invalid_shopping"
            )
        marks = self._marks()
        # A check queued offline may reach the server after its last day has
        # passed: it then counts up to today, never refused for that alone.
        today = self._today()
        try:
            stale = isinstance(until, str) and date.fromisoformat(until) < today
        except ValueError:
            stale = False
        if stale and date.fromisoformat(until).isoformat() == until:
            until = today.isoformat()
        _, _, items, text, _ = self._rows(until, marks)
        row = next((row for row in (*items, *text) if row["key"] == key), None)
        if row is None:
            raise AppError(404, UNKNOWN_ITEM, reason="unknown_shopping_item")
        _, _, whole, whole_text, _ = self._rows(None, marks)
        alive = {found["key"] for found in (*whole, *whole_text)}
        marks = {k: v for k, v in marks.items() if k in alive}
        if not checked:
            marks.pop(key, None)
        elif not row["checked"]:
            # A row bought for less is bought again for its whole total.
            marks[key] = float(row.get("amount", row["meals"]))
        self._write_state(json.dumps(marks, sort_keys=True))
        return self.read(until)
