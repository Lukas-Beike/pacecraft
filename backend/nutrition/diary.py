"""Daily nutrition entries, totals, and synchronization state."""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta
from typing import Any

from backend import change_history
from backend.activities.activity_reference import (
    ActivityReferenceResolver,
    NoActivityReferences,
)
from backend.db import canonical_store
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
from backend.nutrition.session_fuelling import (
    SESSION_QUESTION,
    active_sessions,
    attach,
    day_candidates,
    session_brief,
    session_window,
)
from backend.nutrition.session_fuelling import session_intake as build_session_intake
from backend.nutrition.sync_status import NutritionSyncStatusService, OwnDayTotals
from backend.runtime.ports import ObservationReader

INVALID_ENTRY_ID = "Ungültige Eintrags-ID."
ENTRY_NOT_FOUND = "Ernährungseintrag nicht gefunden."
ENTITY_TYPE = "nutrition_entry"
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
    """A save's answer with its Garmin food-log state (``remote_garmin``), the
    receipt line the browser shows and follows (#4802); unchanged without one."""
    return value if remote is None else {**value, "remote_garmin": remote}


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
        activity_summaries: Callable[[Any, date, date], Iterable[Any]] | None = None,
        references: ActivityReferenceResolver | None = None,
        own_day_totals: OwnDayTotals | None = None,
        on_change: Callable[[Any, str, bool], str | None] | None = None,
    ) -> None:
        # Told each entry change inside its transaction, also an undone one, and
        # whether to push it once committed (an undo waits for the next refresh):
        # the Garmin food log mirror (#4802).
        self._on_change = on_change
        # Without a session source every session slot entry stays unattached.
        self._activity_summaries = activity_summaries
        self._references = references or NoActivityReferences()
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
        )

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
        portions: Any = 1,
        *,
        meal_date: str | None = None,
        meal_time: str | None = None,
        meal_type: str | None = None,
        volume_ml: Any = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            amount = nutrition_number(portions)
        except (TypeError, ValueError) as exc:
            raise AppError(400, "Ungültige Portionsanzahl.") from exc
        if not math.isfinite(amount) or not 0 < amount <= 20:
            raise AppError(
                400, "Portionsanzahl muss größer als 0 und höchstens 20 sein."
            )
        portion_text = _portion_text(amount)
        with self._database_manager.unit_of_work() as db:
            template = self._meal_library.get_template_in_transaction(db, template_id)
            if not template:
                raise AppError(404, SAVED_MEAL_NOT_FOUND)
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
            payload.update(volume_ml=volume_ml, session_id=session_id)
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
            entry = normalize_nutrition_entry(
                payload, local_now_factory=self._local_now
            )
            entry["id"] = uuid.uuid4().hex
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
                entry = normalize_nutrition_entry(
                    values, local_now_factory=self._local_now
                )
                entry["id"] = str(entry.get("id") or uuid.uuid4().hex)
                return self._create(db, entry)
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
        entry = normalize_nutrition_entry(values, local_now_factory=self._local_now)
        if not entry.get("id"):
            entry["id"] = uuid.uuid4().hex
        with self._database_manager.unit_of_work() as db:
            return self._create(db, entry)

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
            updated = self._update(
                db, existing, entry, explicit_session="session_id" in payload
            )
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
            updated = self._update(
                db, existing, entry, explicit_session="session_id" in changes
            )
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

    def delete_meal(self, entry_id: str) -> dict[str, Any]:
        clean_id = str(entry_id or "").strip()
        if not clean_id:
            raise AppError(400, INVALID_ENTRY_ID)
        with self._database_manager.unit_of_work() as db:
            existing = self._nutrition_repository.get(db, clean_id)
            deleted = bool(existing) and self._nutrition_repository.delete(db, clean_id)
            if deleted:
                change_history.record_change(
                    db, ENTITY_TYPE, clean_id, "delete", existing, None
                )
                remote = self._changed(db, clean_id)
        if not deleted:
            raise AppError(404, ENTRY_NOT_FOUND)
        return _with_remote({"status": "ok", "deleted_id": clean_id}, remote)

    def _sessions_near(self, db: Any, day: str) -> list[dict[str, Any]]:
        """Active sessions of the day before to the day after ``day``."""
        if self._activity_summaries is None:
            return []
        local = date.fromisoformat(day)
        found = self._activity_summaries(
            db, local - timedelta(days=1), local + timedelta(days=1)
        )
        return active_sessions(db, found)

    def _with_session(
        self,
        db: Any,
        existing: dict[str, Any] | None,
        entry: dict[str, Any],
        explicit: bool,
    ) -> dict[str, Any]:
        """Set ``session_id`` and its ``session_chosen`` mark by the attach rules (#3234).

        A session named or cleared by the athlete or Coach is kept as chosen. Else a
        new entry, a moved day or a changed slot runs the rule; an attached or
        deliberately cleared entry stays as it is.
        """
        chosen_before = bool(existing and existing.get("session_chosen"))
        if entry["meal_type"] not in SESSION_MEAL_TYPES:
            return {**entry, "session_id": None, "session_chosen": False}
        near = self._sessions_near(db, entry["meal_date"])
        if explicit:
            return {
                **entry,
                "session_id": self._validated_session(
                    db, near, entry.get("session_id")
                ),
                "session_chosen": True,
            }
        # A switch between the two session slots keeps the chosen session; a new
        # day or a move into a slot attaches again.
        moved = (
            existing is None
            or existing["meal_date"] != entry["meal_date"]
            or existing["meal_type"] not in SESSION_MEAL_TYPES
        )
        if not moved and (entry.get("session_id") or chosen_before):
            return {**entry, "session_chosen": chosen_before}
        found, _ask = attach(
            entry["meal_type"],
            entry["logged_at"],
            bool(entry.get("logged_time_known", True)),
            day_candidates(near, entry["meal_date"]),
        )
        return {**entry, "session_id": found, "session_chosen": False}

    def _validated_session(
        self, db: Any, near: list[dict[str, Any]], reference: Any
    ) -> str | None:
        """The session to store for a named one; an unknown or inactive one is refused."""
        if not reference:
            return None
        stored = str(self._references.resolve_reference(reference).activity_id)
        effective = canonical_store.effective_session_ids(db, [stored]).get(stored)
        if effective not in {session["id"] for session in near}:
            raise AppError(400, "Einheit nicht gefunden.", reason="session_not_found")
        return stored

    def session_info(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        """Where a slot entry belongs now: its session, or the candidates to ask about."""
        if entry["meal_type"] not in SESSION_MEAL_TYPES:
            return None
        with self._database_manager.reader() as db:
            return self._slot_info(
                db, entry, self._sessions_near(db, entry["meal_date"])
            )

    @staticmethod
    def _slot_info(
        db: Any, entry: dict[str, Any], near: list[dict[str, Any]]
    ) -> dict[str, Any]:
        stored = entry.get("session_id")
        effective = (
            canonical_store.effective_session_ids(db, [stored]).get(stored)
            if stored
            else None
        )
        attached = next((s for s in near if s["id"] == effective), None)
        candidates = (
            []
            if attached
            else [session_brief(s) for s in day_candidates(near, entry["meal_date"])]
        )
        info: dict[str, Any] = {
            "slot": entry["meal_type"],
            "session": attached and session_brief(attached),
            "candidates": candidates,
        }
        if candidates:
            info["question"] = SESSION_QUESTION
        return info

    def with_sessions(self, summary: dict[str, Any]) -> dict[str, Any]:
        """Add the day's sessions and each slot entry's session to a day summary."""
        day = summary["date"]
        with self._database_manager.reader() as db:
            near = self._sessions_near(db, day)
            summary["sessions"] = [session_brief(s) for s in day_candidates(near, day)]
            for entry in summary["entries"]:
                if entry["meal_type"] in SESSION_MEAL_TYPES:
                    entry["session"] = self._slot_info(db, entry, near)["session"]
        return summary

    def session_intake(self, session_id: str, day: str) -> dict[str, Any]:
        """The intake attached to one session starting on ``day`` (facts only)."""
        clean = str(session_id or "").strip()
        local = validate_iso_date(day)
        with self._database_manager.reader() as db:
            effective = canonical_store.effective_session_ids(db, [clean]).get(clean)
            near = self._sessions_near(db, local)
            session = next((s for s in near if s["id"] == effective), None)
            window = None if session is None else session_window(session)
            if session is None or window is None:
                raise AppError(
                    404, "Einheit nicht gefunden.", reason="session_not_found"
                )
            entries = self._nutrition_repository.list_by_range(
                db,
                (window[0].date() - timedelta(days=1)).isoformat(),
                (window[1].date() + timedelta(days=1)).isoformat(),
            )
            stored = [e["session_id"] for e in entries if e["session_id"]]
            mapped = canonical_store.effective_session_ids(db, stored)
            attached = [e for e in entries if mapped.get(e["session_id"]) == effective]
            # Every entry that no active session holds counts by its time (#4477);
            # a slot entry of a hidden or deleted session is held by none.
            active = {s["id"] for s in near}
            timed = [
                e
                for e in entries
                if e["meal_type"] not in SESSION_MEAL_TYPES
                or mapped.get(e["session_id"]) not in active
            ]
            others = [s for s in near if s["id"] != effective]
        return build_session_intake(session, attached, timed, others)

    def _create(self, db: Any, entry: dict[str, Any]) -> dict[str, Any]:
        entry = self._with_session(db, None, entry, bool(entry.get("session_id")))
        created = self._nutrition_repository.create(db, entry)
        change_history.record_change(
            db, ENTITY_TYPE, str(created["id"]), "create", None, created
        )
        return _with_remote(created, self._changed(db, str(created["id"])))

    def _changed(self, db: Any, entry_id: str, *, push: bool = True) -> str | None:
        """Tell the entry's change inside its transaction; the Garmin state of
        the save's receipt, None without a Garmin login (#4802)."""
        if self._on_change is None:
            return None
        return self._on_change(db, entry_id, push)

    def _update(
        self,
        db: Any,
        existing: dict[str, Any],
        entry: dict[str, Any],
        *,
        explicit_session: bool = False,
    ) -> dict[str, Any] | None:
        entry = self._with_session(db, existing, entry, explicit_session)
        updated = self._nutrition_repository.update(db, str(existing["id"]), entry)
        if updated:
            change_history.record_change(
                db, ENTITY_TYPE, str(existing["id"]), "update", existing, updated
            )
            return _with_remote(updated, self._changed(db, str(existing["id"])))
        return updated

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
        """Put one entry back as recorded; the day is marked for sync again, and
        Garmin follows the undo with its next refresh (#4802, as #3640)."""
        self._changed(db, entity_id, push=False)
        if target is None:
            self._nutrition_repository.delete(db, entity_id)
            return None
        # A change recorded before schema v32 has neither field: it restores them as empty.
        entry = {
            **(current or {}),
            "volume_ml": None,
            "session_id": None,
            **target,
            "id": entity_id,
            "sync_state": "local",
        }
        # An undo that changes the session is the athlete's choice: the restored
        # session (also an empty one) stands, so a refresh never fills it again
        # (#3234). Any other undo keeps the entry's mark, so an open entry
        # still attaches on the next refresh (Gitar on #3254).
        before = current or {}
        entry["session_chosen"] = entry.get("meal_type") in SESSION_MEAL_TYPES and (
            before.get("session_id") != entry.get("session_id")
            or bool(before.get("session_chosen"))
        )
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
