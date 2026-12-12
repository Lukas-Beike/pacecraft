"""Read-only audit of the product database (#4923).

Four checks name the products the athlete should look at; none changes a
product, a fix stays an explicit edit. Product, brand and label texts are
untrusted data: only their names reach the findings, never as instructions.

A finding is ``{"kind", ...}``:

* ``kcal_mismatch`` (``stored``, ``computed``): the energy does not fit the macros.
* ``off_drift`` (``fields`` of ``field``, ``stored``, ``current``): the last
  "Alle aktualisieren" run found other Open Food Facts values.
* ``uncertain_label`` (``confidence``): a label photo read with doubt, never edited.
* ``duplicate`` (``with``: ``id``, ``name``, ``brand``, ``origin``): the same
  barcode, or the same name and brand, as another listed product.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final, TypeGuard

from backend.db.repositories import NUTRIENT_COLUMNS

# kcal check: both the share of the computed value and the floor per 100 g.
KCAL_SHARE: Final = 0.15
KCAL_FLOOR_PER_100: Final = 20.0
# The absolute floor on a basis without a mass (a portion, a piece).
KCAL_FLOOR_PORTION: Final = 5.0
# A label photo read below this confidence is doubtful.
UNCERTAIN_CONFIDENCE: Final = 0.75
# A nutrient differs from Open Food Facts above both the share and the floor.
DRIFT_SHARE: Final = 0.05
DRIFT_FLOOR_GRAMS: Final = 0.5
DRIFT_FLOOR_KCAL: Final = 1.0


def _number(value: Any) -> TypeGuard[float]:
    return isinstance(value, int | float) and not isinstance(value, bool)


def kcal_mismatch(product: Mapping[str, Any]) -> dict[str, Any] | None:
    """The stored and computed kcal when they do not fit, else None.

    Computed kcal = 4 x carbs + 4 x protein + 9 x fat + 2 x fibre (fibre only
    when known), the energy factors of EU Regulation 1169/2011 Annex XIV, on the
    product's own basis. Flagged when the gap is above 15 % of the computed
    value and above 20 kcal per 100 g; for a g or ml basis the 20 kcal scale to
    the basis amount. A basis without a mass (a portion, a piece) has no per-100
    floor; there the 15 % rule applies with an absolute floor of 5 kcal. Skipped
    when kcal, carbs, protein or fat is unknown. Alcohol and polyols carry other factors, so a
    drink or sweetened product can be flagged with a correct label.
    """
    kcal, carbs, protein, fat = (
        product.get(key) for key in ("kcal", "carbs_g", "protein_g", "fat_g")
    )
    if not (_number(kcal) and _number(carbs) and _number(protein) and _number(fat)):
        return None
    fiber = product.get("fiber_g")
    computed = 4 * carbs + 4 * protein + 9 * fat + (2 * fiber if _number(fiber) else 0)
    amount = product.get("basis_amount")
    floor = (
        KCAL_FLOOR_PER_100 * amount / 100
        if product.get("basis_unit") in {"g", "ml"} and _number(amount) and amount > 0
        else KCAL_FLOOR_PORTION
    )
    gap = abs(kcal - computed)
    if gap <= KCAL_SHARE * computed or gap <= floor:
        return None
    return {"kind": "kcal_mismatch", "stored": round(kcal), "computed": round(computed)}


def off_drift(
    product: Mapping[str, Any], entries: Iterable[Mapping[str, Any]], since: str
) -> list[dict[str, Any]] | None:
    """The nutrients whose Open Food Facts value, fetched since ``since``, differs.

    A nutrient differs when both values are known and the gap is above 5 % of
    the larger value and above 0.5 g (1 kcal for kcal); the result lists
    ``field``, ``stored`` and ``current`` and never changes a value. ``entries``
    are the stored foods of the product's EAN, newest first. Only the newest one
    counts, and only as an Open Food Facts entry fetched since ``since`` on the
    product's own basis; otherwise (a newer Yazio entry, an old copy, another
    basis) the product is unchecked and the result is None.
    """
    fresh = next(iter(entries), None)
    if (
        fresh is None
        or not str(fresh["id"]).startswith("off:")
        or str(fresh["fetched_at"]) < since
        or fresh["basis_amount"] != product.get("basis_amount")
        or fresh["basis_unit"] != product.get("basis_unit")
    ):
        return None
    found = []
    for field in NUTRIENT_COLUMNS:
        stored, current = product.get(field), fresh["per_100"].get(field)
        floor = DRIFT_FLOOR_KCAL if field == "kcal" else DRIFT_FLOOR_GRAMS
        if (
            _number(stored)
            and _number(current)
            and abs(stored - current)
            > max(DRIFT_SHARE * max(abs(stored), abs(current)), floor)
        ):
            found.append({"field": field, "stored": stored, "current": current})
    return found


def _name_key(product: Mapping[str, Any]) -> tuple[str, str]:
    name, brand = (
        " ".join(str(product.get(key) or "").casefold().split())
        for key in ("name", "brand")
    )
    return name, brand


def _duplicates(products: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each product's duplicate: the most used other product with its barcode,
    or its name and brand (case-insensitive), when one of the two is own."""
    groups: dict[tuple[str, ...], list[Mapping[str, Any]]] = defaultdict(list)
    keys: dict[str, list[tuple[str, ...]]] = {}
    for product in products:
        barcode = str(product.get("barcode") or "").strip()
        name, brand = _name_key(product)
        keys[product["id"]] = [
            *([("barcode", barcode)] if barcode else []),
            *([("name", name, brand)] if name else []),
        ]
        for key in keys[product["id"]]:
            groups[key].append(product)
    found = {}
    for product in products:
        # A pair of database foods (an off: and a yazio: entry of one EAN) is
        # normal; a duplicate needs an own product on at least one side.
        others = [
            other
            for key in keys[product["id"]]
            for other in groups[key]
            if other["id"] != product["id"]
            and "own" in (product.get("origin", "own"), other.get("origin", "own"))
        ]
        if others:
            twin = min(
                others,
                key=lambda other: (
                    -(other.get("usage_count") or 0),
                    other.get("origin", "own") != "own",
                    other["id"],
                ),
            )
            found[product["id"]] = {
                "kind": "duplicate",
                "with": {
                    "id": twin["id"],
                    "name": twin.get("name"),
                    "brand": twin.get("brand"),
                    "origin": twin.get("origin", "own"),
                },
            }
    return found


def _uncertain_label(product: Mapping[str, Any]) -> dict[str, Any] | None:
    """A label-photo product (own, source ``packaging_label``, with an extraction
    confidence) read below 0.75 and never edited: ``updated_at`` still equals
    ``created_at``, which every save of an edit moves."""
    confidence = product.get("extraction_confidence")
    if (
        product.get("origin", "own") == "own"
        and product.get("source") == "packaging_label"
        and _number(confidence)
        and confidence < UNCERTAIN_CONFIDENCE
        and product.get("created_at") == product.get("updated_at")
    ):
        return {"kind": "uncertain_label", "confidence": confidence}
    return None


def audit_products(
    products: Sequence[Mapping[str, Any]],
    drift: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    """Each audited product's findings by id; a product without any is absent.

    ``products`` is every listed product; ``drift`` the last refresh run's
    ``off_drift`` per own product id. A drifting value counts only while the
    product still holds the value the run compared, so an edit ends it.
    """
    twins = _duplicates(products)
    audit: dict[str, list[dict[str, Any]]] = {}
    for product in products:
        fields = [
            item
            for item in drift.get(product["id"], ())
            if product.get(item["field"]) == item["stored"]
        ]
        findings = [
            finding
            for finding in (
                kcal_mismatch(product),
                {"kind": "off_drift", "fields": fields} if fields else None,
                _uncertain_label(product),
                twins.get(product["id"]),
            )
            if finding
        ]
        if findings:
            audit[product["id"]] = findings
    return audit


def annotate(
    shown: Sequence[Mapping[str, Any]],
    everything: Sequence[Mapping[str, Any]],
    drift: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """The ``shown`` products, each with its ``audit`` findings (empty when none),
    judged against ``everything``, so a duplicate outside ``shown`` still counts."""
    findings = audit_products(everything, drift)
    return [{**product, "audit": findings.get(product["id"], [])} for product in shown]
