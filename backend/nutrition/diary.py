"""Daily nutrition entries, totals, and synchronization state."""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, timedelta
from typing import Any

from backend import change_history
from backend.db import garmin_activity_store
from backend.db.manager import DatabaseManager
from backend.db.repositories import NutritionRepository, nutrition_macro_totals
from backend.errors import AppError
from backend.nutrition.food_database import NUTRIENTS
from backend.nutrition.intake_totals import add_intake_totals
from backend.nutrition.meal_components import (
    INVALID_EDIT,
    components_revision,
    edited_components,
    entry_components,
    refreshed_description,
    swap_foods,
    validated_meal_changes,
    wrapped_component,
)
from backend.nutrition.meal_library import (
    SAVED_MEAL_NOT_FOUND,
    NutritionMealLibraryService,
    validate_component_payload,
)
from backend.nutrition.models import (
    MAX_DESCRIPTION_LEN,
    SESSION_MEAL_TYPES,
    NutritionDaySummary,
    NutritionEntry,
    default_meal_logged_at,
    normalize_nutrition_entry,
    nutrition_number,
    validate_iso_date,
)
from backend.nutrition.sync_status import (
    DayStatuses,
    NutritionSyncStatusService,
    OwnDayTotals,
)
from backend.runtime.ports import ObservationReader

INVALID_ENTRY_ID = "Ungültige Eintrags-ID."
ENTRY_NOT_FOUND = "Ernährungseintrag nicht gefunden."
ENTITY_TYPE = "nutrition_entry"
# Draft meals of a meal plan reach from today this many days ahead (#4932),
# a week since #4994: the one source of the window.
DRAFT_DAYS_AHEAD = 7
# Alternative names the Coach and API clients use for stored entry fields.
MEAL_FIELD_ALIASES = {
    "date": "meal_date",
    "meal_time": "logged_at",
    "calories": "kcal",
    "carbs": "carbs_g",
    "carbohydrates": "carbs_g",
    "protein": "protein_g",
    "fat": "fat_g",
}


def in_draft_window(day: date, today: date) -> bool:
    """Whether a draft meal may sit on ``day``: today to today + ``DRAFT_DAYS_AHEAD``."""
    return today <= day <= today + timedelta(days=DRAFT_DAYS_AHEAD)


def require_drafts(drafts_on: Callable[[], bool] | None) -> None:
    """Refuse a new or changed draft while "Mahlzeitenvorschläge" is off
    (#5085), before anything is written."""
    if drafts_on is not None and not drafts_on():
        raise AppError(
            409,
            "Mahlzeitenvorschläge sind im Profil ausgeschaltet: "
            "Entwürfe lassen sich erst nach dem Einschalten planen.",
            reason="meal_drafts_off",
        )


def check_draft_day(meal_date: str, today: date) -> None:
    if not in_draft_window(date.fromisoformat(meal_date), today):
        raise AppError(
            400,
            "Entwürfe gibt es nur für heute bis in sieben Tagen.",
            reason="draft_out_of_range",
        )


def _canonical_meal_changes(changes: dict[str, Any]) -> dict[str, Any]:
    """Rename alias keys to stored field names; reject conflicting values."""
    canonical: dict[str, Any] = {}
    for key, value in changes.items():
        name = str(MEAL_FIELD_ALIASES.get(key, key))
        if name in canonical and canonical[name] != value:
            raise AppError(400, f"Widersprüchliche Werte für {name}.")
        canonical[name] = value
    return canonical


def _with_remote(value: dict[str, Any], remote: str | None) -> dict[str, Any]:
    """A save's answer with its Intervals.icu totals state (``remote_intervals``),
    the receipt line of #4867; unchanged without one."""
    return value if remote is None else {**value, "remote_intervals": remote}


def _merged_entry(existing: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    """The stored entry with ``changes``; leaving a session slot clears its session."""
    merged = {**existing, **changes}
    old_default = default_meal_logged_at(
        str(existing.get("meal_date") or ""), existing.get("meal_type")
    )
    new_default = default_meal_logged_at(
        str(merged.get("meal_date") or ""), merged.get("meal_type")
    )
    # A new type moves only a default time to its own default, never a named one (#3834).
    if (
        "meal_type" in changes
        and not {"logged_at", "meal_time", "logged_time_known"} & set(changes)
        and existing.get("logged_time_known", True)
        and old_default is not None
        and existing.get("logged_at") == old_default
        and new_default
    ):
        merged["logged_at"] = new_default
    if "session_id" not in changes and (
        str(merged.get("meal_type") or "").strip().lower() not in SESSION_MEAL_TYPES
    ):
        merged["session_id"] = None
    return merged


def _portion_text(amount: float) -> str:
    """ "1 Portion", "0,5 Portionen": decimal comma, singular only for exactly one."""
    unit = "Portion" if amount == 1 else "Portionen"
    return f"{amount:g}".replace(".", ",") + f" {unit}"


def _gram_text(grams: float) -> str:
    """ "350 g", "1850,5 g": decimal comma, no thousands separator."""
    return f"{grams:.10g}".replace(".", ",") + " g"


def _requested_amount(portions: Any, cooked_g: Any) -> tuple[float, float | None]:
    """The checked portions (default 1) and the cooked grams, never both given."""
    if cooked_g is not None and portions is not None:
        raise AppError(
            400, "Gegartes Gewicht und Portionsanzahl lassen sich nicht kombinieren."
        )
    try:
        amount = nutrition_number(1 if portions is None else portions)
        cooked = None if cooked_g is None else nutrition_number(cooked_g)
    except (TypeError, ValueError) as exc:
        raise AppError(
            400,
            "Ungültige Portionsanzahl."
            if cooked_g is None
            else "Ungültiges gegartes Gewicht.",
        ) from exc
    if cooked is None and (not math.isfinite(amount) or not 0 < amount <= 20):
        raise AppError(400, "Portionsanzahl muss größer als 0 und höchstens 20 sein.")
    if cooked is not None and not (math.isfinite(cooked) and cooked > 0):
        raise AppError(400, "Das gegarte Gewicht muss größer als 0 sein.")
    return amount, cooked


def _logged_amount(
    template: dict[str, Any], amount: float, portions: Any, cooked: float | None
) -> tuple[float, str]:
    """The scale factor of a log and its description text.

    Portions (default 1) count the saved values; the cooked grams of a batch
    meal are their share of its pot, which needs one of the two.
    """
    pot = template.get("cooked_weight_g")
    if cooked is None:
        if pot and portions is None:
            raise AppError(
                400, "Für einen Topf fehlt die Menge in Gramm oder der Anteil."
            )
        return amount, _portion_text(amount)
    if not pot:
        raise AppError(
            400,
            "Diese Mahlzeit hat kein gegartes Gesamtgewicht; erfasse sie in Portionen.",
        )
    if cooked > pot * 20:
        raise AppError(
            400,
            "Das gegarte Gewicht darf höchstens das 20-Fache des Gesamtgewichts betragen.",
        )
    return cooked / pot, f"{_gram_text(cooked)} von {_gram_text(pot)}"


def _names_time_without_flag(changes: dict[str, Any]) -> bool:
    """A newly named meal time is known even when the stored entry had none."""
    return bool({"logged_at", "meal_time"} & set(changes)) and (
        "logged_time_known" not in changes
    )


# The longest inclusive span one range read returns (#2137, F-017).
MAX_RANGE_DAYS = 366


class NutritionDiaryService:
    """Manage consumption entries, daily aggregates, and sync markers."""

    def __init__(
        self,
        database_manager: DatabaseManager,
        nutrition_repository: NutritionRepository,
        utc_now: Callable[[], str],
        local_now: Callable[[], datetime],
        meal_library: NutritionMealLibraryService,
        observation_reader: Callable[[], ObservationReader],
        own_day_totals: OwnDayTotals | None = None,
        on_change: Callable[[Any, Iterable[str]], str | None] | None = None,
        day_statuses: DayStatuses | None = None,
        on_draft: Callable[[Any, Mapping[str, Any]], None] | None = None,
        drafts_on: Callable[[], bool] | None = None,
    ) -> None:
        # "Mahlzeitenvorschläge" off hides the drafts and refuses new ones (#5085).
        self._drafts_on = drafts_on
        # Told the changed days inside the entry's transaction, also an undone
        # one: the Intervals.icu nutrition totals (#4867). Returns the receipt state.
        self._on_change = on_change
        # Told a saved or edited draft inside its transaction: the day's target
        # it was planned against is kept with it (#4994).
        self._on_draft = on_draft
        self._database_manager = database_manager
        self._nutrition_repository = nutrition_repository
        self._utc_now = utc_now
        self._local_now = local_now
        self._meal_library = meal_library
        self._sync_status = NutritionSyncStatusService(
            database_manager,
            nutrition_repository,
            utc_now,
            local_now,
            observation_reader,
            own_day_totals,
            day_statuses,
        )
        self._day_statuses = day_statuses

    @property
    def sync_status(self) -> NutritionSyncStatusService:
        return self._sync_status

    def log_product(
        self,
        product_id: str,
        amount: Any,
        unit: str,
        *,
        meal_date: str | None = None,
        meal_time: str | None = None,
    ) -> dict[str, Any]:
        calculation = self._meal_library.product_catalog.calculate_product(
            product_id, amount, unit
        )
        if calculation.get("kcal") is None:
            raise AppError(
                400,
                "Für dieses Produkt fehlt der Kalorienwert.",
                reason="food_energy_missing",
            )
        return self.log_meal(
            {
                "product_id": product_id,
                "amount": amount,
                "unit": unit,
                "meal_date": meal_date,
                "meal_time": meal_time,
                "description": f"{calculation['product']['name']} · {calculation['amount']:g} {unit}",
                "kcal": calculation["kcal"],
                "carbs_g": calculation["carbs_g"],
                "protein_g": calculation["protein_g"],
                "fat_g": calculation["fat_g"],
                "nutrition_basis": calculation["nutrition_basis"],
                "source": "manual",
            }
        )

    def log_template(
        self,
        template_id: str,
        portions: Any = None,
        *,
        meal_date: str | None = None,
        meal_time: str | None = None,
        meal_type: str | None = None,
        volume_ml: Any = None,
        cooked_g: Any = None,
        planned: Any = None,
    ) -> dict[str, Any]:
        """Log a saved meal; a batch meal can be logged by `cooked_g` of its pot."""
        amount, cooked = _requested_amount(portions, cooked_g)
        with self._database_manager.unit_of_work() as db:
            template = self._meal_library.get_template_in_transaction(db, template_id)
            if not template:
                raise AppError(404, SAVED_MEAL_NOT_FOUND)
            amount, portion_text = _logged_amount(template, amount, portions, cooked)
            pot = bool(template.get("cooked_weight_g"))
            payload = {
                **template,
                "description": f"{template['name']} · {portion_text}: {template['description']}",
                "meal_date": meal_date,
                "meal_time": meal_time,
                # Without a time, an explicit template type takes its default time
                # (#3834), as does a type named for this log; a type guessed when the
                # template was saved invents none.
                "logged_time_known": bool(
                    meal_time or meal_type or template.get("meal_type_explicit")
                ),
            }
            payload.pop("id")
            payload.pop("meal_type", None)
            # An unknown time keeps the template's own meal type instead of inferring one.
            if template.get("meal_type_explicit") or not meal_time:
                payload["meal_type"] = template["meal_type"]
            # The entry may sit in a session slot a template never has (#3234).
            if meal_type:
                payload["meal_type"] = meal_type
            payload.update(volume_ml=volume_ml)
            payload["source"] = (
                "coach" if template.get("source") == "coach" else template["source"]
            )
            for key in NUTRIENTS:
                payload[key] = None if template[key] is None else template[key] * amount
            basis = template.get("nutrition_basis", {})
            if basis.get("kind") == "database":
                payload["nutrition_basis"] = {
                    "kind": "database",
                    "ingredients": [
                        {**item, "amount": item["amount"] * amount}
                        for item in basis["ingredients"]
                    ],
                }
            elif basis.get("kind") == "composite":
                payload["nutrition_basis"] = self._scale_composite_basis(basis, amount)
                self._set_composite_totals(payload)
            elif basis.get("kind") == "local_product":
                payload["nutrition_basis"] = {
                    **basis,
                    "amount": basis["amount"] * amount,
                }
            entry = self._as_draft(
                normalize_nutrition_entry(payload, local_now_factory=self._local_now),
                planned,
            )
            entry["id"] = uuid.uuid4().hex
            if pot:
                # An entry from a pot names it, for the pot's remainder (#5000).
                entry["template_id"] = str(template["id"])
            return self._create(db, entry)

    @staticmethod
    def _scale_composite_basis(basis: dict[str, Any], amount: float) -> dict[str, Any]:
        return {
            **basis,
            "components": [
                {
                    **item,
                    "amount": item["amount"] * amount,
                    **{
                        key: None if item.get(key) is None else item[key] * amount
                        for key in NUTRIENTS
                    },
                }
                for item in basis.get("components", [])
            ],
        }

    @staticmethod
    def _set_composite_totals(payload: dict[str, Any]) -> None:
        components = payload["nutrition_basis"]["components"]
        for key in NUTRIENTS:
            values = [item.get(key) for item in components]
            if any(value is None for value in values):
                payload[key] = None
            else:
                precision = 0 if key == "kcal" else 1
                payload[key] = round(sum(values), precision)

    def log_meal(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise AppError(400, "Ernährungseintrag muss ein Objekt sein.")
        if "components" in payload:
            validate_component_payload(payload)
            resolved_database = (
                self._meal_library.component_calculator.prepare_resolutions(
                    payload["components"]
                )
            )
            with self._database_manager.unit_of_work() as db:
                calculation = self._meal_library.component_calculator.calculate(
                    db, payload["components"], resolved_database
                )
                values = {
                    **payload,
                    **{key: calculation[key] for key in NUTRIENTS},
                    "nutrition_basis": calculation["nutrition_basis"],
                }
                entry = self._as_draft(
                    normalize_nutrition_entry(
                        values, local_now_factory=self._local_now
                    ),
                    payload.get("planned"),
                )
                entry["id"] = str(entry.get("id") or uuid.uuid4().hex)
                return self._create(db, entry, "session_id" in payload)
        values = self._meal_library.prepare_values(payload)
        if payload.get("product_id"):
            calculation = self._meal_library.product_catalog.calculate_product(
                str(payload["product_id"]),
                payload.get("amount"),
                str(payload.get("unit") or ""),
            )
            values.update(
                {key: calculation[key] for key in NUTRIENTS},
                nutrition_basis=calculation["nutrition_basis"],
                description=payload.get("description")
                or f"{calculation['product']['name']} · {calculation['amount']:g} {calculation['unit']}",
            )
        entry = self._as_draft(
            normalize_nutrition_entry(values, local_now_factory=self._local_now),
            payload.get("planned"),
        )
        if not entry.get("id"):
            entry["id"] = uuid.uuid4().hex
        with self._database_manager.unit_of_work() as db:
            return self._create(db, entry, "session_id" in payload)

    def _as_draft(self, entry: dict[str, Any], planned: Any) -> dict[str, Any]:
        """The entry as a draft meal of a meal plan when ``planned`` is true
        (#4932): only for today to today + 7, and it counts nowhere until
        confirmed."""
        if planned is None or planned is False:
            return entry
        if planned is not True:
            raise AppError(400, "planned muss true oder false sein.")
        self._draft_day(entry["meal_date"])
        return {**entry, "planned": True}

    def _draft_day(self, meal_date: str) -> None:
        require_drafts(self._drafts_on)
        check_draft_day(meal_date, self._local_now().date())

    def get_meal(self, entry_id: str) -> dict[str, Any]:
        clean_id = str(entry_id or "").strip()
        if not clean_id:
            raise AppError(400, INVALID_ENTRY_ID)
        with self._database_manager.unit_of_work() as db:
            entry = self._nutrition_repository.get(db, clean_id)
        if not entry:
            raise AppError(404, ENTRY_NOT_FOUND)
        return entry

    def update_meal(self, entry_id: str, payload: Any) -> dict[str, Any]:
        clean_id = str(entry_id or "").strip()
        if not clean_id:
            raise AppError(400, INVALID_ENTRY_ID)
        if not isinstance(payload, dict):
            raise AppError(400, "Ernährungseintrag muss ein Objekt sein.")
        payload = _canonical_meal_changes(payload)
        resolved_database = (
            self._meal_library.component_calculator.prepare_resolutions(
                payload["components"]
            )
            if "components" in payload
            else None
        )
        calculation = (
            self._meal_library.food_database.calculate(payload["food_ingredients"])
            if "food_ingredients" in payload and "components" not in payload
            else None
        )
        with self._database_manager.unit_of_work() as db:
            existing = self._nutrition_repository.get(db, clean_id)
            if not existing:
                raise AppError(404, ENTRY_NOT_FOUND)
            merged_payload = _merged_entry(existing, payload)
            if _names_time_without_flag(payload):
                merged_payload["logged_time_known"] = True
            if "components" in payload:
                validate_component_payload(payload)
                prepared = {
                    **merged_payload,
                    **self._meal_library.component_calculator.calculate(
                        db, payload["components"], resolved_database
                    ),
                }
                prepared.pop("components", None)
                if "description" not in payload:
                    prepared["description"] = refreshed_description(
                        existing["description"],
                        prepared["nutrition_basis"]["components"],
                    )
            else:
                prepared = self._meal_library.prepare_values(
                    merged_payload, calculation
                )
            entry = normalize_nutrition_entry(
                prepared, local_now_factory=self._local_now
            )
            if (
                "food_ingredients" not in payload
                and "components" not in payload
                and not any(entry.get(key) != existing.get(key) for key in NUTRIENTS)
            ):
                entry["nutrition_basis"] = existing.get(
                    "nutrition_basis", {"kind": "manual"}
                )
            entry["id"] = clean_id
            updated = self._update(db, existing, entry, "session_id" in payload)
        if not updated:
            raise AppError(404, ENTRY_NOT_FOUND)
        return updated

    def add_product_to_meal(
        self, entry_id: str, product_id: str, amount: Any, unit: str
    ) -> dict[str, Any]:
        """Add a saved product to a logged meal as one more component.

        A meal that is not yet a composite becomes one whose first component is
        its previous values, so no earlier nutrient or origin is lost.
        """
        clean_id = str(entry_id or "").strip()
        if not clean_id:
            raise AppError(400, INVALID_ENTRY_ID)
        component = {
            "kind": "local_product",
            "product_id": str(product_id or "").strip(),
            "amount": amount,
            "unit": unit,
        }
        with self._database_manager.unit_of_work() as db:
            existing = self._nutrition_repository.get(db, clean_id)
            if not existing:
                raise AppError(404, ENTRY_NOT_FOUND)
            added = self._meal_library.component_calculator.calculate(
                db, [component], None
            )["nutrition_basis"]["components"][0]
            basis = existing.get("nutrition_basis") or {}
            earlier = (
                list(basis["components"])
                if basis.get("kind") == "composite" and basis.get("components")
                else [wrapped_component(existing)]
            )
            if len(earlier) >= 20:
                raise AppError(
                    400, "Eine Mahlzeit kann höchstens 20 Komponenten enthalten."
                )
            entry = {
                **existing,
                "description": self._extended_description(
                    existing["description"], added["name"]
                ),
                "nutrition_basis": {
                    "kind": "composite",
                    "version": 1,
                    "components": [*earlier, added],
                },
            }
            self._set_composite_totals(entry)
            updated = self._update(
                db,
                existing,
                normalize_nutrition_entry(entry, local_now_factory=self._local_now)
                | {"id": clean_id},
            )
        if not updated:
            raise AppError(404, ENTRY_NOT_FOUND)
        return updated

    @staticmethod
    def _extended_description(description: str, name: str) -> str:
        # The newest product always stays visible; earlier text gives way.
        suffix = f" + {name}"[:MAX_DESCRIPTION_LEN]
        return str(description)[: MAX_DESCRIPTION_LEN - len(suffix)] + suffix

    def meal_components(self, entry_id: str) -> dict[str, Any]:
        """The components a meal is edited by and their `revision` (#3948)."""
        components = entry_components(self.get_meal(entry_id))
        return {"components": components, "revision": components_revision(components)}

    def edit_components(
        self, entry_id: str, edits: Any, revision: Any, meal: Any = None
    ) -> dict[str, Any]:
        """Remove, resize or swap components of a logged meal, and change its day,
        type or time, in one write (#3948, #3985).

        Nutrients are scaled from the stored snapshot or calculated from the
        food ID or product ID and the amount; the meal becomes a composite. A
        change of `meal` alone leaves the components as stored.
        """
        clean_id = str(entry_id or "").strip()
        if not clean_id:
            raise AppError(400, INVALID_ENTRY_ID)
        changes = (
            {}
            if meal is None
            else _canonical_meal_changes(validated_meal_changes(meal))
        )
        if edits is None and not changes:
            raise AppError(400, INVALID_EDIT)
        calculator = self._meal_library.component_calculator
        foods = swap_foods(edits, calculator)
        with self._database_manager.unit_of_work() as db:
            existing = self._nutrition_repository.get(db, clean_id)
            if not existing:
                raise AppError(404, ENTRY_NOT_FOUND)
            entry = {**_merged_entry(existing, changes), "sync_state": "local"}
            if _names_time_without_flag(changes):
                entry["logged_time_known"] = True
            if edits is not None:
                entry["nutrition_basis"] = {
                    "kind": "composite",
                    "version": 1,
                    "components": edited_components(
                        existing, edits, revision, calculator, db, foods
                    ),
                }
                self._set_composite_totals(entry)
                entry["description"] = refreshed_description(
                    existing["description"], entry["nutrition_basis"]["components"]
                )
            updated = self._update(
                db,
                existing,
                normalize_nutrition_entry(entry, local_now_factory=self._local_now)
                | {"id": clean_id},
            )
        if not updated:
            raise AppError(404, ENTRY_NOT_FOUND)
        return updated

    def correct_meal(self, entry_id: str, changes: Any) -> dict[str, Any]:
        clean_id = str(entry_id or "").strip()
        if not clean_id:
            raise AppError(400, INVALID_ENTRY_ID)
        if not self._is_valid_meal_correction(changes):
            raise AppError(
                400, "Korrektur muss mindestens ein gültiges Ernährungsfeld enthalten."
            )
        changes = _canonical_meal_changes(changes)
        resolved_database = (
            self._meal_library.component_calculator.prepare_resolutions(
                changes["components"]
            )
            if "components" in changes
            else None
        )
        calculation = (
            self._meal_library.food_database.calculate(changes["food_ingredients"])
            if "food_ingredients" in changes
            else None
        )
        with self._database_manager.unit_of_work() as db:
            existing = self._nutrition_repository.get(db, clean_id)
            if not existing:
                raise AppError(404, ENTRY_NOT_FOUND)
            entry = self._apply_meal_correction(
                db, existing, changes, calculation, resolved_database
            )
            updated = self._update(db, existing, entry, "session_id" in changes)
        if not updated:
            raise AppError(404, ENTRY_NOT_FOUND)
        return updated

    @staticmethod
    def _is_valid_meal_correction(changes: Any) -> bool:
        editable = {
            "meal_date",
            "date",
            "logged_at",
            "meal_time",
            "meal_type",
            "volume_ml",
            "session_id",
            "logged_time_known",
            "estimate_uncertain",
            "description",
            "kcal",
            "calories",
            "carbs_g",
            "carbs",
            "carbohydrates",
            "protein_g",
            "protein",
            "fat_g",
            "fat",
            "food_ingredients",
            "components",
            "packaging_label",
        }
        return (
            isinstance(changes, dict)
            and bool(changes)
            and not (set(changes) - editable)
        )

    def _apply_meal_correction(
        self,
        db: Any,
        existing: dict[str, Any],
        changes: dict[str, Any],
        calculation: dict[str, Any] | None,
        resolved_database: dict[int, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        merged = _merged_entry(existing, changes)
        if _names_time_without_flag(changes):
            merged["logged_time_known"] = True
        if "components" in changes:
            validate_component_payload(changes)
            merged.update(
                self._meal_library.component_calculator.calculate(
                    db, changes["components"], resolved_database
                )
            )
            merged.pop("components", None)
            if "description" not in changes:
                merged["description"] = refreshed_description(
                    existing["description"], merged["nutrition_basis"]["components"]
                )
        elif set(changes) & {*NUTRIENTS, "food_ingredients", "packaging_label"}:
            merged.update(
                calculation
                if calculation is not None
                else self._meal_library.prepare_values(merged)
            )
            if (
                "food_ingredients" not in changes
                and changes.get("packaging_label") is not True
            ):
                merged["nutrition_basis"] = {"kind": "manual_correction"}
        entry = normalize_nutrition_entry(merged, local_now_factory=self._local_now)
        entry.update(id=existing["id"], source=existing["source"])
        return entry

    def confirm_draft(
        self, entry_id: str, *, keep_time: bool = False
    ) -> dict[str, Any]:
        """Take a draft meal over as eaten (#4932): from now on it counts
        everywhere, at the time of the tap (athlete) unless ``keep_time`` keeps
        a time just named; a later day's draft cannot be eaten yet."""
        now = self._local_now()
        with self._database_manager.unit_of_work() as db:
            existing = self._confirmable(db, entry_id)
            eaten = {**existing, "planned": False}
            if not keep_time:
                eaten.update(
                    logged_at=f"{existing['meal_date']}T{now:%H:%M}",
                    logged_time_known=True,
                )
            updated = self._update(db, existing, eaten)
        if not updated:
            raise AppError(404, ENTRY_NOT_FOUND)
        return updated

    def check_confirmable(self, entry_id: str, changes: Any = None) -> None:
        """Refuse what ``confirm_draft`` would refuse, before a change to it:
        for the day the ``changes`` would give the draft, too."""
        day = None
        if isinstance(changes, dict):
            named = _canonical_meal_changes(changes).get("meal_date")
            day = None if named is None else validate_iso_date(named)
        with self._database_manager.reader() as db:
            self._confirmable(db, entry_id, day)

    def _confirmable(
        self, db: Any, entry_id: str, meal_date: str | None = None
    ) -> dict[str, Any]:
        # A hidden draft is taken over by none while drafts are off (#5085).
        require_drafts(self._drafts_on)
        clean_id = str(entry_id or "").strip()
        if not clean_id:
            raise AppError(400, INVALID_ENTRY_ID)
        existing = self._nutrition_repository.get(db, clean_id)
        if not existing:
            raise AppError(404, ENTRY_NOT_FOUND)
        if not existing["planned"]:
            raise AppError(409, "Die Mahlzeit ist schon erfasst.", reason="not_a_draft")
        if (
            meal_date or str(existing["meal_date"])
        ) > self._local_now().date().isoformat():
            raise AppError(
                409,
                "Ein Entwurf eines späteren Tages kann noch nicht gegessen sein.",
                reason="draft_in_future",
            )
        return existing

    def drafts(self, day: str) -> list[dict[str, Any]]:
        """The draft meals of ``day``; a past day shows none, they expire, and
        none while "Mahlzeitenvorschläge" is off (#5085)."""
        if day < self._local_now().date().isoformat():
            return []
        if self._drafts_on is not None and not self._drafts_on():
            return []
        with self._database_manager.reader() as db:
            return self._nutrition_repository.list_by_date(db, day, planned=True)

    def expire_drafts(self) -> int:
        """Delete the draft meals of past days (athlete, #4932). They never
        counted; each delete is in the change history, without a receipt."""
        yesterday = (self._local_now().date() - timedelta(days=1)).isoformat()
        with self._database_manager.unit_of_work() as db:
            drafts = self._nutrition_repository.list_by_range(
                db, "0001-01-01", yesterday, planned=True
            )
            for draft in drafts:
                self._nutrition_repository.delete(db, str(draft["id"]))
                change_history.record_change(
                    db, ENTITY_TYPE, str(draft["id"]), "delete", draft, None
                )
        return len(drafts)

    def delete_meal(self, entry_id: str) -> dict[str, Any]:
        clean_id = str(entry_id or "").strip()
        if not clean_id:
            raise AppError(400, INVALID_ENTRY_ID)
        remote = None
        with self._database_manager.unit_of_work() as db:
            existing = self._nutrition_repository.get(db, clean_id)
            deleted = bool(existing) and self._nutrition_repository.delete(db, clean_id)
            if deleted and existing:
                change_history.record_change(
                    db, ENTITY_TYPE, clean_id, "delete", existing, None
                )
                if not existing["planned"]:
                    remote = self._changed(db, existing["meal_date"])
        if not deleted:
            raise AppError(404, ENTRY_NOT_FOUND)
        return _with_remote({"status": "ok", "deleted_id": clean_id}, remote)

    @staticmethod
    def _linked(
        db: Any,
        entry: dict[str, Any],
        existing: dict[str, Any] | None,
        chosen: bool,
    ) -> dict[str, Any]:
        """The entry's Garmin activity link (#4912, partly reversing #4866).

        Only a session-slot entry has one. ``chosen``: the write names
        ``session_id``, a Garmin activity of the list or None for "no session";
        it is kept as chosen. Otherwise a link chosen before stays, and an entry
        without one counts by its time when read (``session_fuelling``).
        """
        if entry.get("meal_type") not in SESSION_MEAL_TYPES:
            return {**entry, "session_id": None, "session_chosen": False}
        if chosen:
            linked = entry.get("session_id")
            if linked and not garmin_activity_store.has_activity(db, str(linked)):
                raise AppError(
                    400, "Einheit nicht gefunden.", reason="session_not_found"
                )
            return {**entry, "session_chosen": True}
        kept = bool(existing and existing.get("session_chosen"))
        return {
            **entry,
            "session_id": existing.get("session_id") if existing and kept else None,
            "session_chosen": kept,
        }

    def _create(
        self, db: Any, entry: dict[str, Any], session_chosen: bool = False
    ) -> dict[str, Any]:
        entry = self._linked(db, entry, None, session_chosen)
        created = self._nutrition_repository.create(db, entry)
        change_history.record_change(
            db, ENTITY_TYPE, str(created["id"]), "create", None, created
        )
        if created["planned"]:
            # A draft changes no total, so nothing is sent (#4932).
            if self._on_draft is not None:
                self._on_draft(db, created)
            return created
        return _with_remote(created, self._changed(db, created["meal_date"]))

    def _update(
        self,
        db: Any,
        existing: dict[str, Any],
        entry: dict[str, Any],
        session_chosen: bool = False,
    ) -> dict[str, Any] | None:
        entry = self._linked(db, entry, existing, session_chosen)
        if entry.get("planned", existing["planned"]):
            # A draft keeps to today..today + 7 when its day is edited (#4932).
            self._draft_day(str(entry["meal_date"]))
        updated = self._nutrition_repository.update(db, str(existing["id"]), entry)
        if updated:
            change_history.record_change(
                db, ENTITY_TYPE, str(existing["id"]), "update", existing, updated
            )
            if existing["planned"] and updated["planned"]:
                if self._on_draft is not None:
                    self._on_draft(db, updated)
                return updated
            return _with_remote(
                updated,
                self._changed(db, existing["meal_date"], updated["meal_date"]),
            )
        return updated

    def _changed(self, db: Any, *days: Any) -> str | None:
        """Mark the days of one entry change for the Intervals.icu totals; the
        receipt state, None when they are not sent."""
        if self._on_change is None:
            return None
        return self._on_change(db, [str(day) for day in days if day])

    def current(
        self, db: Any, entity_id: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The stored entry of one recorded change, for change history."""
        value = self._nutrition_repository.get(db, entity_id)
        return value, change_history.audit_projection(ENTITY_TYPE, value)

    def restore_in_transaction(
        self,
        db: Any,
        entity_id: str,
        current: dict[str, Any] | None,
        target: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Put one entry back as recorded, its session link included (#4912);
        the day is marked for sync again. An undo that would put a draft back
        is refused before any write while drafts are off (#5085)."""
        if target is not None and target.get("planned"):
            require_drafts(self._drafts_on)
        self._changed(
            db, (current or {}).get("meal_date"), (target or {}).get("meal_date")
        )
        if target is None:
            self._nutrition_repository.delete(db, entity_id)
            return None
        # The target holds the changed fields; the stored values stand for the
        # rest. A deleted entry recorded before schema v32 or #4912 restores the
        # fields it lacks as empty.
        entry = {
            "volume_ml": None,
            "session_id": None,
            "session_chosen": False,
            **(current or {}),
            **target,
            "id": entity_id,
            "sync_state": "local",
        }
        linked = entry.get("session_id")
        if entry.get("meal_type") not in SESSION_MEAL_TYPES or (
            linked and not garmin_activity_store.has_activity(db, str(linked))
        ):
            # A link the list no longer holds, such as a session before v36, goes.
            entry.update(session_id=None, session_chosen=False)
        if current:
            return self._nutrition_repository.update(db, entity_id, entry)
        return self._nutrition_repository.create(db, entry)

    def get_today_summary(self) -> dict[str, Any]:
        return self._sync_status.get_day_summary(self._local_now().date().isoformat())

    def get_range_summary(self, start_date: str, end_date: str) -> list[dict[str, Any]]:
        valid_start = validate_iso_date(start_date)
        valid_end = validate_iso_date(end_date)
        if valid_start > valid_end:
            raise AppError(400, "Startdatum muss vor oder am Enddatum liegen.")
        span = date.fromisoformat(valid_end) - date.fromisoformat(valid_start)
        if span.days >= MAX_RANGE_DAYS:
            raise AppError(
                400,
                f"Der Zeitraum darf höchstens {MAX_RANGE_DAYS} Tage umfassen.",
                reason="range_too_large",
            )
        with self._database_manager.reader() as db:
            entries = self._nutrition_repository.list_by_range(
                db, valid_start, valid_end
            )
        by_date: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            by_date.setdefault(entry["meal_date"], []).append(entry)
        summaries: list[dict[str, Any]] = []
        # Whether the energy model counts each day, and why (#4922).
        statuses = (
            self._day_statuses([date.fromisoformat(day) for day in sorted(by_date)])
            if self._day_statuses
            else {}
        )
        for date_key in sorted(by_date):
            day_entries = by_date[date_key]
            summary = NutritionDaySummary(
                date=date_key,
                total_kcal=sum(int(e["kcal"]) for e in day_entries),
                **nutrition_macro_totals(day_entries),
                entry_count=len(day_entries),
                entries=[NutritionEntry.from_dict(e).to_dict() for e in day_entries],
            ).to_dict()
            add_intake_totals(summary)
            summary["day_status"] = statuses.get(date.fromisoformat(date_key))
            summaries.append(summary)
        return summaries

    def context(self) -> dict[str, Any]:
        today = self._local_now().date().isoformat()
        past_week = (self._local_now().date() - timedelta(days=6)).isoformat()
        with self._database_manager.unit_of_work() as db:
            today_summary = self._nutrition_repository.day_summary(db, today)
            recent_entries = self._nutrition_repository.list_by_range(
                db, past_week, today
            )
        return {
            "today": today_summary,
            "recent_entries_count": len(recent_entries),
            "recent_entries": recent_entries[-10:],
            "scope": "Athlete-entered nutrition logs and calorie totals.",
        }
