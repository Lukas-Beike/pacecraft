"""Correct the past meals of a product whose values changed, as one run (#4926).

Meals keep the product's values from the day they were logged. After the athlete
corrects a product, a confirmed run re-prices exactly the meals that use it with
the product's current values, keeping each component's amount and unit. This
deliberately rewrites past snapshots: a named exception to the snapshot rule
(athlete, 2026-12-12, #4926). It never runs unasked.

A use is a single product meal, a component of a composite meal or an ingredient
of a database meal. Every component is priced by ``MealComponentCalculator``, then
the meal's totals are summed again; the frozen sugar, fibre, salt and saturated
fat follow from the new snapshot. A meal whose snapshot already holds the current
values is not touched. A meal that cannot be priced (the unit moved, the energy is unknown,
the product is archived) stays as it is.

The server finds the meals itself, only on a confirmed request, inside the
transaction that rewrites them, and marks every changed day for the Intervals.icu
totals like any edit of an old meal. The run is one change-history entry of
``ENTITY_TYPE`` holding the earlier meals, so one undo puts them all back; it
stays in the key-value store until it is undone.

``fill_saturated_fat`` is the second, narrower rewrite (athlete, 2026-12-17,
#5093): after a refresh it gives the empty saturated fat of the product's past
meals and saved meals the product's value, where the snapshot holds the
product's current other values and basis (the same product state); kcal,
macros and every known value stay. It runs on every refresh, without asking,
and is recorded as a run of the places it filled.
"""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final, NamedTuple

from backend import change_history
from backend.db.repositories import (
    CORE_NUTRIENT_COLUMNS,
    NUTRIENT_COLUMNS,
    FoodDatabaseEntryRepository,
    KeyValueRepository,
    NutritionProductRepository,
    NutritionRepository,
    NutritionTemplateRepository,
)
from backend.errors import AppError
from backend.nutrition.components import PRODUCT_NOT_FOUND, MealComponentCalculator
from backend.nutrition.diary import ENTITY_TYPE as ENTRY_ENTITY_TYPE
from backend.nutrition.food_database import NUTRIENTS

ENTITY_TYPE: Final = "nutrition_product_reprice"
_RUN_PREFIX: Final = "nutrition_product_reprice:"
_SATURATED: Final = "saturated_fat_g"
_STALE: Final = "Ein Eintrag wurde inzwischen weiter geändert; Undo wurde abgebrochen."
_TOO_MANY: Final = "Die Korrektur ist zu groß, um sie rückgängig machen zu können."


class _Target(NamedTuple):
    """The corrected product, and for a stored database food its stored food."""

    id: str
    product: dict[str, Any]
    food: dict[str, Any] | None


class _Repriced(NamedTuple):
    entry: dict[str, Any]
    values: dict[str, Any]
    basis: dict[str, Any]


class ProductRepriceService:
    """Preview, run and undo the correction of past meals of one product."""

    def __init__(
        self,
        database_manager: Any,
        calculator: MealComponentCalculator,
        now: Callable[[], str],
        on_change: Callable[[Any, Iterable[str]], str | None] | None = None,
    ) -> None:
        self._database_manager = database_manager
        self._calculator = calculator
        self._now = now
        # Told the changed days inside the run's transaction (Intervals.icu totals).
        self._on_change = on_change
        self._entries = NutritionRepository(now)
        self._products = NutritionProductRepository()
        self._foods = FoodDatabaseEntryRepository()
        self._key_values = KeyValueRepository(now)
        self._templates = NutritionTemplateRepository()

    def preview(self, product_id: Any) -> dict[str, Any]:
        """The meals a run would correct, newest first, with their kcal change."""
        with self._database_manager.reader() as db:
            target, found = self._found(db, _product_id(product_id))
        totals = {
            key: sum((item.values[key] or 0) - (item.entry[key] or 0) for item in found)
            for key in NUTRIENTS
        }
        return {
            "product": {"id": target.id, "name": target.product["name"]},
            "count": len(found),
            "days": len({item.entry["meal_date"] for item in found}),
            "entries": [
                {
                    "id": item.entry["id"],
                    "meal_date": item.entry["meal_date"],
                    "meal_type": item.entry["meal_type"],
                    "kcal_before": item.entry["kcal"],
                    "kcal_after": item.values["kcal"],
                }
                for item in found
            ],
            "totals": {
                key: round(value) if key == "kcal" else round(value, 1)
                for key, value in totals.items()
            },
        }

    def run(self, payload: Any) -> dict[str, Any]:
        """Re-price the meals the server finds for the confirmed product."""
        if not isinstance(payload, Mapping) or payload.get("confirmed") is not True:
            raise AppError(
                400,
                "Die Korrektur muss ausdrücklich bestätigt werden.",
                reason="confirmation_required",
            )
        product_id = _product_id(payload.get("id"))
        with self._database_manager.unit_of_work() as db:
            _, found = self._found(db, product_id)
            if not found:
                return {"ok": True, "count": 0, "change": None}
            entries = []
            for item in found:
                after = self._entries.update(
                    db,
                    item.entry["id"],
                    {
                        **item.entry,
                        **item.values,
                        "nutrition_basis": item.basis,
                        "sync_state": "local",
                    },
                )
                entries.append(_written(item.entry, _projection(after)))
            change = self._record(db, product_id, entries, [])
            remote = self._changed(db, entries)
        result: dict[str, Any] = {"ok": True, "count": len(entries), "change": change}
        if remote is not None:
            result["remote_intervals"] = remote
        return result

    def fill_saturated_fat(self, product_id: str) -> dict[str, Any]:
        """Fill the empty saturated fat of the past meals and saved meals of a
        refreshed product (#5093); ``saturated_entries`` names the meals.

        An own product brings the stored foods of its EAN, which its refresh
        re-checked. The run records each filled place with its value, so its
        undo empties exactly those places and fills of other products in the
        same meal stay. A run too large for the history fills nothing. The
        days' Intervals.icu totals do not carry saturated fat.
        """
        try:
            return self._fill_saturated_fat(product_id)
        except AppError as error:
            if error.reason != "change_history_limit":
                raise
            return {"saturated_entries": [], "saturated_change": None}

    def _fill_saturated_fat(self, product_id: str) -> dict[str, Any]:
        with self._database_manager.unit_of_work() as db:
            product = self._products.get_any(db, product_id)
            if product is None:
                return {"saturated_entries": [], "saturated_change": None}
            ids = {product_id}
            if self._foods.get(db, product_id) is None:
                ids |= {
                    food["id"]
                    for food in self._foods.by_barcode(
                        db, str(product.get("barcode") or "")
                    )
                }
            products = {id: self._products.get_any(db, id) for id in ids}
            foods = {id: self._foods.get(db, id) for id in ids}
            targets = _Fills(
                {id: value for id, value in products.items() if value is not None},
                {id: value for id, value in foods.items() if value is not None},
            )
            # A meal holding the product and a stored food of its EAN is written once.
            used = {
                entry["id"]: entry
                for id in sorted(ids)
                for entry in self._entries.list_by_product(db, id)
            }
            entries = []
            for entry in used.values():
                basis = copy.deepcopy(entry["nutrition_basis"])
                if places := _fill_places(basis, targets, []):
                    self._entries.update(
                        db, entry["id"], {**entry, "nutrition_basis": basis}
                    )
                    entries.append({"id": entry["id"], "places": places})
            templates = []
            for template in self._templates.list(db):
                basis = copy.deepcopy(template.get("nutrition_basis"))
                if places := _fill_places(basis, targets, []):
                    self._templates.save(db, {**template, "nutrition_basis": basis})
                    templates.append({"id": template["id"], "places": places})
            change = self._record(db, product_id, entries, templates, _SATURATED)
        return {
            "saturated_entries": [item["id"] for item in entries],
            "saturated_change": change,
        }

    def _record(
        self,
        db: Any,
        product_id: str,
        entries: list[dict[str, Any]],
        templates: list[dict[str, Any]],
        filled: str | None = None,
    ) -> dict[str, Any] | None:
        """Store one run with every earlier meal and saved meal, and its change;
        the undo reference of the change, None when nothing was written."""
        if not entries and not templates:
            return None
        operation_id = str(uuid.uuid4())
        run = {
            "operation_id": operation_id,
            "product_id": product_id,
            "repriced_at": self._now(),
            "entries": entries,
            **({"templates": templates} if templates else {}),
            **({"filled": filled} if filled else {}),
        }
        # A field over the history's size limit would be dropped, and the undo with it.
        kept = change_history.audit_projection(ENTITY_TYPE, run) or {}
        if kept.get("entries") != entries or kept.get("templates") != (
            templates or None
        ):
            raise AppError(400, _TOO_MANY, reason="change_history_limit")
        self._prune_runs(db)
        self._key_values.set(db, _RUN_PREFIX + operation_id, json.dumps(run))
        change = change_history.record_change(
            db, ENTITY_TYPE, operation_id, "create", None, run
        )
        # Only what the undo needs; the recorded run holds every earlier meal.
        return (
            None
            if change is None
            else {key: change[key] for key in change_history.UNDO_REFERENCE_FIELDS}
        )

    def current(
        self, db: Any, entity_id: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The stored run of one recorded change, for change history."""
        text = self._key_values.get(db, _RUN_PREFIX + entity_id)
        value = json.loads(text) if text else None
        return value, change_history.audit_projection(ENTITY_TYPE, value)

    def restore_in_transaction(
        self,
        db: Any,
        entity_id: str,
        current: dict[str, Any] | None,
        target: dict[str, Any] | None,
    ) -> None:
        """Put every meal of one run back, unless one was edited since."""
        if target is not None or current is None:
            raise AppError(409, "Eine zurückgenommene Korrektur wird nicht wiederholt.")
        if "filled" in current:
            self._unfill(db, current)
            self._key_values.delete(db, _RUN_PREFIX + entity_id)
            return
        for item in current["entries"]:
            stored = self._entries.get(db, item["id"])
            if stored is None or item["after_hash"] not in (
                change_history.accepted_audit_hashes(
                    ENTRY_ENTITY_TYPE, _projection(stored)
                )
            ):
                raise AppError(409, _STALE)
            self._entries.update(db, item["id"], item["before"])
        self._changed(db, current["entries"])
        self._key_values.delete(db, _RUN_PREFIX + entity_id)

    def _unfill(self, db: Any, run: dict[str, Any]) -> None:
        """Empty every place a saturated-fat fill wrote (#5093), unless one holds
        another value since. No total Intervals.icu receives changes."""
        for item in run["entries"]:
            entry = self._entries.get(db, item["id"])
            if entry is None:
                raise AppError(409, _STALE)
            basis = copy.deepcopy(entry["nutrition_basis"])
            _empty_places(basis, item["places"])
            self._entries.update(db, item["id"], {**entry, "nutrition_basis": basis})
        for item in run.get("templates") or []:
            template = self._templates.get(db, item["id"])
            if template is None:
                raise AppError(409, _STALE)
            basis = copy.deepcopy(template.get("nutrition_basis"))
            _empty_places(basis, item["places"])
            self._templates.save(db, {**template, "nutrition_basis": basis})

    def _changed(self, db: Any, entries: list[dict[str, Any]]) -> str | None:
        if self._on_change is None:
            return None
        return self._on_change(
            db, sorted({str(item["before"]["meal_date"]) for item in entries})
        )

    def _prune_runs(self, db: Any) -> None:
        """Drop stored runs whose change-history row is gone: they cannot be undone."""
        db.execute(
            "DELETE FROM kv WHERE substr(key, 1, ?) = ? AND substr(key, ?) NOT IN "
            "(SELECT entity_id FROM change_history WHERE entity_type = ?)",
            (len(_RUN_PREFIX), _RUN_PREFIX, len(_RUN_PREFIX) + 1, ENTITY_TYPE),
        )

    def _found(self, db: Any, product_id: str) -> tuple[_Target, list[_Repriced]]:
        """The product and each meal that uses it with other values than it has now."""
        product = self._products.get_any(db, product_id)
        if product is None:
            raise AppError(404, PRODUCT_NOT_FOUND, reason="nutrition_product_not_found")
        target = _Target(product_id, product, self._foods.get(db, product_id))
        if product.get("status") != "active":
            return target, []
        found = []
        for entry in self._entries.list_by_product(db, product_id):
            try:
                repriced = self._repriced(db, entry, target)
            except AppError, KeyError, TypeError, ValueError:
                continue
            if repriced is not None:
                found.append(repriced)
        return target, found

    def _repriced(
        self, db: Any, entry: dict[str, Any], target: _Target
    ) -> _Repriced | None:
        """One meal with the target's current values, None when nothing changes."""
        basis = entry["nutrition_basis"]
        kind = basis.get("kind")
        if kind == "composite":
            parts = [
                self._component(db, part, target)
                for part in basis.get("components") or []
            ]
            new_basis = {**basis, "components": [part for part, _ in parts]}
        elif kind == "local_product":
            part, changed = self._component(
                db,
                {
                    "amount": basis.get("amount"),
                    "unit": basis.get("unit"),
                    "nutrition_basis": {
                        "kind": "local_product",
                        "product": basis.get("product"),
                    },
                },
                target,
            )
            parts = [(part, changed)]
            new_basis = {
                **basis,
                "product": part["nutrition_basis"]["product"],
            }
        elif kind == "database":
            foods, changed, new_basis = self._database(
                db, basis, basis.get("amount"), basis.get("unit"), target
            )
            parts = [(part, changed) for part in foods]
        else:
            return None
        if not any(changed for _, changed in parts):
            return None
        values = _totals(part for part, _ in parts)
        if values["kcal"] is None:
            return None
        return _Repriced(entry, values, new_basis)

    def _component(
        self, db: Any, component: dict[str, Any], target: _Target
    ) -> tuple[dict[str, Any], bool]:
        """The component priced with the target's current values; unchanged when it
        is another product's or already holds them."""
        nb = component.get("nutrition_basis") or {}
        amount, unit = component.get("amount"), component.get("unit")
        if nb.get("kind") == "local_product" and _holds(nb.get("product"), target.id):
            if not _differs(
                nb["product"], target.product, ("basis_amount", "basis_unit")
            ):
                return component, False
            priced = self._price_product(db, target.id, amount, unit)
            # A portion or package counted by the old size is no longer this amount.
            if (priced["amount"], priced["unit"]) != (amount, unit):
                raise AppError(400, "Die Menge passt nicht zum Produkt.")
            return (
                {
                    **component,
                    **{key: priced[key] for key in NUTRIENTS},
                    "nutrition_basis": priced["nutrition_basis"],
                },
                True,
            )
        if nb.get("kind") == "database":
            # A database meal, also one wrapped into a component of a composite meal.
            foods, changed, new_basis = self._database(db, nb, amount, unit, target)
            if not changed:
                return component, False
            return (
                {
                    **component,
                    **_totals(foods, rounded=False),
                    "nutrition_basis": new_basis,
                },
                True,
            )
        return component, False

    def _database(
        self,
        db: Any,
        basis: dict[str, Any],
        amount: Any,
        unit: Any,
        target: _Target,
    ) -> tuple[list[dict[str, Any]], bool, dict[str, Any]]:
        """The priced foods of a database basis, whether the target's changed, and
        the basis with them: its ingredients, or its single food with the amount."""
        if isinstance(basis.get("ingredients"), list):
            items = basis["ingredients"]
        elif isinstance(basis.get("food"), dict):
            items = [{**basis["food"], "amount": amount, "unit": unit}]
        else:
            return [], False, basis
        priced, kept, changed = [], [], False
        for item in items:
            food = {k: v for k, v in item.items() if k not in {"amount", "unit"}}
            item_unit = item.get("unit") or food.get("basis_unit")
            moved = (
                _holds(food, target.id)
                and target.food is not None
                and _differs(food.get("per_100") or {}, target.food["per_100"])
            )
            if moved and target.food is not None:
                food = {**food, "per_100": target.food["per_100"]}
            priced.append(self._price_food(db, food, item["amount"], item_unit))
            kept.append(
                {**food, "amount": item["amount"], "unit": item_unit} if moved else item
            )
            changed = changed or moved
        if isinstance(basis.get("ingredients"), list):
            return priced, changed, {**basis, "ingredients": kept}
        food = {k: v for k, v in kept[0].items() if k not in {"amount", "unit"}}
        return priced, changed, {**basis, "food": food}

    def _price_product(
        self, db: Any, product_id: str, amount: Any, unit: Any
    ) -> dict[str, Any]:
        spec = {
            "kind": "local_product",
            "product_id": product_id,
            "amount": amount,
            "unit": unit,
        }
        return self._calculator.calculate(db, [spec], None)["nutrition_basis"][
            "components"
        ][0]

    def _price_food(
        self, db: Any, food: dict[str, Any], amount: Any, unit: Any
    ) -> dict[str, Any]:
        spec = {
            "kind": "database",
            "food_id": str(food.get("id")),
            "amount": amount,
            "unit": unit,
        }
        return self._calculator.calculate(db, [spec], {0: food})["nutrition_basis"][
            "components"
        ][0]


def _product_id(value: Any) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise AppError(400, "Produkt-ID fehlt.", reason="invalid_product_id")
    return text


def _projection(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    return change_history.audit_projection(ENTRY_ENTITY_TYPE, entry)


def _written(before: dict[str, Any], after: dict[str, Any] | None) -> dict[str, Any]:
    """One rewritten row of a run: its earlier value and the hash of the new one."""
    return {
        "id": before["id"],
        "before": before,
        "after_hash": change_history.audit_hash(after),
    }


class _Fills(NamedTuple):
    """The current product and stored food of each refreshed id (#5093)."""

    products: dict[str, dict[str, Any]]
    foods: dict[str, dict[str, Any]]


def _fill_places(basis: Any, fills: _Fills, path: list[Any]) -> list[list[Any]]:
    """Fill the refreshed saturated fat into the empty places of a basis, in
    place (#5093); each filled place as [its path, the value, whether the key
    was there]. A place fills only where the snapshot holds the current other
    values and basis and states a fat other than 0 (which already counts as 0)."""
    if not isinstance(basis, dict):
        return []
    kind = basis.get("kind")
    if kind == "composite":
        return [
            place
            for index, part in enumerate(basis.get("components") or [])
            if isinstance(part, dict)
            for place in _fill_places(
                part.get("nutrition_basis"),
                fills,
                [*path, "components", index, "nutrition_basis"],
            )
        ]
    if kind == "local_product":
        old = basis.get("product")
        if not isinstance(old, dict) or old.get("id") not in fills.products:
            return []
        new = fills.products[old["id"]]
        value = _fill(old, new, ("basis_amount", "basis_unit"))
        return _put(old, old, value, [*path, "product"])
    if kind != "database":
        return []
    items = basis.get("ingredients")
    listed = (
        [(item, [*path, "ingredients", index]) for index, item in enumerate(items)]
        if isinstance(items, list)
        else [(basis.get("food"), [*path, "food"])]
    )
    return [place for item, at in listed for place in _fill_food(item, fills, at)]


def _fill_food(item: Any, fills: _Fills, path: list[Any]) -> list[list[Any]]:
    """A database snapshot's food with the stored food's saturated fat."""
    if not isinstance(item, dict) or not isinstance(item.get("per_100"), dict):
        return []
    food = fills.foods.get(item["id"]) if isinstance(item.get("id"), str) else None
    if food is None or item.get("basis_unit") != food.get("basis_unit"):
        return []
    per_100 = item["per_100"]
    value = _fill(per_100, food.get("per_100") or {})
    return _put(item, per_100, value, [*path, "per_100"])


def _put(
    holder: dict[str, Any], values: dict[str, Any], value: Any, path: list[Any]
) -> list[list[Any]]:
    """Write one place; it is [path, value, key was there, the holder's id]."""
    if value is None:
        return []
    place = [path, value, _SATURATED in values, holder.get("id")]
    values[_SATURATED] = value
    return [place]


def _at(basis: Any, path: list[Any]) -> dict[str, Any]:
    values = basis
    try:
        for key in path:
            values = values[key]
    except KeyError, IndexError, TypeError:
        raise AppError(409, _STALE) from None
    if not isinstance(values, dict):
        raise AppError(409, _STALE)
    return values


def _empty_places(basis: Any, places: list[list[Any]]) -> None:
    """Empty the places a fill wrote; 409 when one holds another value or
    another product since (a moved component)."""
    for path, value, had, holder_id in places:
        nested = path[-1:] == ["per_100"]
        holder = _at(basis, path[:-1] if nested else path)
        values = _at(holder, ["per_100"]) if nested else holder
        if holder.get("id") != holder_id or values.get(_SATURATED) != value:
            raise AppError(409, _STALE)
        if had:
            values[_SATURATED] = None
        else:
            del values[_SATURATED]


def _fill(
    old: Mapping[str, Any], new: Mapping[str, Any], extra: tuple[str, ...] = ()
) -> Any:
    """The saturated fat for an empty snapshot place, None when it stays empty."""
    value = new.get(_SATURATED)
    if (
        value is None
        or old.get(_SATURATED) is not None
        or old.get("fat_g") in (None, 0)
        or any(old.get(k) != new.get(k) for k in (*CORE_NUTRIENT_COLUMNS, *extra))
    ):
        return None
    return value


def _holds(snapshot: Any, product_id: str) -> bool:
    return isinstance(snapshot, dict) and snapshot.get("id") == product_id


def _differs(
    old: Mapping[str, Any], new: Mapping[str, Any], extra: tuple[str, ...] = ()
) -> bool:
    return any(old.get(key) != new.get(key) for key in (*NUTRIENT_COLUMNS, *extra))


def _totals(
    parts: Iterable[Mapping[str, Any]], *, rounded: bool = True
) -> dict[str, Any]:
    """The kcal and macros of parts, unknown when a part does not know one; a
    meal's own are rounded like its logging, a component's are not."""
    parts = list(parts)
    totals: dict[str, Any] = {}
    for key in NUTRIENTS:
        values = [part.get(key) for part in parts]
        known = [value for value in values if value is not None]
        if len(known) < len(values):
            totals[key] = None
        elif not rounded:
            totals[key] = sum(known)
        else:
            totals[key] = round(sum(known)) if key == "kcal" else round(sum(known), 1)
    return totals
