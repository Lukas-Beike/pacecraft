"""Validation of a packaging-label extraction candidate."""

from __future__ import annotations

import math
import re
from typing import Any

from backend.errors import AppError
from backend.nutrition.models import ambiguous_number_text, nutrition_number

INVALID_BASIS_AMOUNT = "Ungültige Bezugsmenge."
# Portion and package size of a product (#3452), with their editor labels.
PRODUCT_SIZES = (("portion", "Portion"), ("package", "Packung"))


def _validated_number(value: Any, *, field: str) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise AppError(
            400, f"Ungültiger Wert für {field}.", reason="invalid_food_extraction"
        )
    if ambiguous_number_text(value, kcal=field == "kcal"):
        return None
    try:
        number = nutrition_number(value)
    except (TypeError, ValueError) as exc:
        raise AppError(
            400, f"Ungültiger Wert für {field}.", reason="invalid_food_extraction"
        ) from exc
    if not math.isfinite(number) or number < 0 or number > 10000:
        raise AppError(
            400, f"Ungültiger Wert für {field}.", reason="invalid_food_extraction"
        )
    return round(number, 4)


def _basis_amount(value: Any) -> float | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise AppError(400, INVALID_BASIS_AMOUNT, reason="invalid_food_extraction")
    try:
        amount = nutrition_number(value)
    except (TypeError, ValueError) as exc:
        raise AppError(
            400, INVALID_BASIS_AMOUNT, reason="invalid_food_extraction"
        ) from exc
    if not math.isfinite(amount) or not 0 < amount <= 10000:
        raise AppError(
            400,
            "Bezugsmenge muss zwischen 0 und 10000 liegen.",
            reason="invalid_food_extraction",
        )
    return amount


def validate_packaging_extraction(
    payload: Any, *, require_name: bool = True
) -> dict[str, Any]:
    """Validate a provider candidate without retaining the source image."""
    if not isinstance(payload, dict):
        raise AppError(
            400,
            "Die erkannte Nährwerttabelle ist ungültig.",
            reason="invalid_food_extraction",
        )
    name = str(payload.get("name") or "").strip()
    if (require_name and not name) or len(name) > 200:
        raise AppError(
            400, "Ein Produktname ist erforderlich.", reason="invalid_food_extraction"
        )
    basis_unit = str(payload.get("basis_unit") or "").strip().lower()
    if basis_unit and basis_unit not in {"g", "ml", "portion"}:
        raise AppError(400, INVALID_BASIS_AMOUNT, reason="invalid_food_extraction")
    result: dict[str, Any] = {
        "name": name,
        "brand": str(payload.get("brand") or "").strip()[:120],
        "barcode": _barcode(payload.get("barcode")),
        "basis_amount": _basis_amount(payload.get("basis_amount")),
        "basis_unit": basis_unit or None,
        "source": "packaging_label",
    }
    for key in (
        "kcal",
        "carbs_g",
        "protein_g",
        "fat_g",
        "sugar_g",
        "fiber_g",
        "salt_g",
        "saturated_fat_g",
    ):
        result[key] = _validated_number(payload.get(key), field=key)
    result.update(product_sizes(payload, result["basis_unit"], strict=False))
    _add_confidence(result, payload.get("confidence"))
    return {
        "ok": True,
        "candidate": result,
        "provenance": "packaging_label",
        "requires_confirmation": True,
    }


def product_sizes(
    payload: dict[str, Any], basis_unit: str | None, *, strict: bool
) -> dict[str, Any]:
    """The portion and package size of a product, each an amount and a unit.

    A size counts in the product's basis unit, as g and ml cannot be converted;
    a product counted per portion takes none. A proposal (``strict`` false)
    leaves an unusable size empty; a saved product refuses it.
    """
    sizes: dict[str, Any] = {}
    for size, label in PRODUCT_SIZES:
        amount = payload.get(f"{size}_amount")
        unit = str(payload.get(f"{size}_unit") or "").strip().lower()
        sizes[f"{size}_amount"] = sizes[f"{size}_unit"] = None
        if amount in (None, "") and not unit:
            continue
        try:
            value = _basis_amount(amount)
        except AppError:
            value = None
        if value is not None and unit in {"g", "ml"} and unit == (basis_unit or unit):
            sizes[f"{size}_amount"], sizes[f"{size}_unit"] = value, unit
        elif strict:
            raise AppError(
                400,
                f"{label} braucht eine Menge über 0 in der Einheit der Bezugsmenge (g oder ml).",
                reason="invalid_product_size",
            )
    return sizes


def _add_confidence(result: dict[str, Any], confidence: Any) -> None:
    if confidence is not None:
        try:
            confidence_value = float(confidence)
            result["confidence"] = (
                max(0.0, min(1.0, confidence_value))
                if math.isfinite(confidence_value)
                else None
            )
        except TypeError, ValueError:
            result["confidence"] = None


def _barcode(value: Any) -> str | None:
    if value in (None, ""):
        return None
    text = re.sub(r"\D", "", str(value))
    if len(text) not in {8, 12, 13, 14}:
        return None
    return text
