"""The local Coach writes of nutrition and Körper (#4866)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.athlete.body_entry import BodyEntryService
from backend.coach.authorization import (
    require_coach_scope,
    require_operation,
    structured_action_payload,
)
from backend.errors import AppError
from backend.nutrition.diary import NutritionDiaryService
from backend.nutrition.frequent_meals import MAX_COPY_DRAFTS
from backend.nutrition.meal_components import entry_components
from backend.nutrition.meal_library import NutritionMealLibraryService

_NUTRITION_UNAVAILABLE = "NutritionService ist nicht verfügbar."
# A saved meal's database component that a saved product names (#4465).
SAVED_PRODUCT_ALTERNATIVE_NOTICE = (
    "Ein Bestandteil stammt aus einer externen Datenbank, obwohl ein "
    "gespeichertes Produkt dieselben Wörter trägt (saved_products_available). "
    "Ist es dasselbe Lebensmittel, stelle den Eintrag mit update_nutrition_entry "
    "auf dessen product_id um oder frag den Athleten."
)
# Körper's weight and body fat, recorded as the dialogs record them (#3640).
_BODY_TOOLS = frozenset({"save_body_entry"})
# Körper's 3-site skinfolds, with the dialog's Garmin write (#3959).
_SKINFOLD_TOOLS = frozenset({"save_skinfolds"})
_BODY_KEYS = {"weight": "kg", "body_fat": "pct"}
# Produkte's card and list actions, through the routes' use cases (#3958).
_PRODUCT_TOOLS = frozenset({"manage_nutrition_products"})
_NUTRITION_TOOLS = frozenset(
    {
        "save_nutrition_template",
        "save_nutrition_product",
        "fill_nutrition_product_gaps",
        "delete_nutrition_template",
        "log_nutrition_template",
        "save_nutrition_entry",
        "update_nutrition_entry",
        "delete_nutrition_entry",
    }
)


_RACE_PLAN_TOOLS = frozenset({"save_race_fuelling_plan"})
_TOLERANCE_TOOLS = frozenset({"save_session_tolerance"})
_DAY_MARK_TOOLS = frozenset({"set_diary_day_mark"})
_POT_COOK_TOOLS = frozenset({"save_pot_cook"})
# Copying a day's meals and the week templates plan drafts (#5004).
_WEEK_PLAN_TOOLS = frozenset(
    {"copy_meals_as_drafts", "save_week_template", "apply_week_template"}
)


class CoachAthleteRecordToolService:
    """Own local Coach mutations of nutrition and the body values."""

    def __init__(
        self,
        nutrition_diary: NutritionDiaryService | None = None,
        nutrition_meal_library: NutritionMealLibraryService | None = None,
        *,
        body_entries: Callable[[str], BodyEntryService] | None = None,
        nutrition_services: Any = None,
    ) -> None:
        # Produkte's clean-up.
        self._product_cleanup = (
            None if nutrition_services is None else nutrition_services.product_cleanup
        )
        # The race fuelling plans (#4913).
        self._race_plan = (
            None if nutrition_services is None else nutrition_services.race_plan
        )
        # The gut tolerance of fuelled sessions (#4925).
        self._session_tolerance = (
            None if nutrition_services is None else nutrition_services.session_tolerance
        )
        # The athlete's marks of diary days (#4922).
        self._day_marks = (
            None if nutrition_services is None else nutrition_services.day_marks
        )
        # The cook of a saved pot (#5000).
        self._pot_cook = (
            None if nutrition_services is None else nutrition_services.pot_cook
        )
        # The copy of meals as drafts and the week templates (#5004).
        self._frequent_meals = (
            None if nutrition_services is None else nutrition_services.frequent_meals
        )
        self._week_templates = (
            None if nutrition_services is None else nutrition_services.week_templates
        )
        # The Körper entry service of "weight", "body_fat" or "skinfolds" (#3640).
        self._body_entries = body_entries
        self._nutrition_diary = nutrition_diary
        self._nutrition_meal_library = nutrition_meal_library

    def execute(
        self, name: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any] | None:
        # Each group of tools has its own handler.
        handler = next(
            (
                handler
                for tools, handler in (
                    (_BODY_TOOLS, self._execute_body),
                    (_SKINFOLD_TOOLS, self._execute_skinfolds),
                    (_PRODUCT_TOOLS, self._execute_products),
                    (_NUTRITION_TOOLS, self._execute_nutrition),
                    (_RACE_PLAN_TOOLS, self._execute_race_plan),
                    (_TOLERANCE_TOOLS, self._execute_tolerance),
                    (_DAY_MARK_TOOLS, self._execute_day_mark),
                    (_POT_COOK_TOOLS, self._execute_pot_cook),
                    (_WEEK_PLAN_TOOLS, self._execute_week_plan),
                )
                if name in tools
            ),
            None,
        )
        return None if handler is None else handler(name, arguments, intent)

    def _execute_race_plan(
        self, name: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        """Store the race fuelling plan of one race day (#4913)."""
        self._authorize(
            intent,
            name,
            "Die strukturierte Coach-Autorisierung erlaubt diesen Verpflegungsplan nicht.",
        )
        require_coach_scope(intent, "local_race_plan")
        if self._race_plan is None:
            raise AppError(500, _NUTRITION_UNAVAILABLE)
        payload = {k: v for k, v in arguments.items() if not k.startswith("_")}
        saved = self._race_plan().save(payload)
        # An identical plan writes nothing: no change for the turn's undo.
        status = {} if saved["changed"] else {"status": "unchanged"}
        return {"ok": True, "plan": saved["plan"], **status}

    def _execute_tolerance(
        self, name: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        """Store the gut tolerance of one session (#4925)."""
        self._authorize(
            intent,
            name,
            "Die strukturierte Coach-Autorisierung erlaubt diese Verträglichkeit nicht.",
        )
        require_coach_scope(intent, "local_nutrition")
        if self._session_tolerance is None:
            raise AppError(500, _NUTRITION_UNAVAILABLE)
        payload = {k: v for k, v in arguments.items() if not k.startswith("_")}
        saved = self._session_tolerance().save(payload)
        # An identical mark writes nothing: no change for the turn's undo.
        status = {} if saved["changed"] else {"status": "unchanged"}
        return {"ok": True, "tolerance": saved["tolerance"], **status}

    def _execute_week_plan(
        self, name: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        """Copy eaten meals as drafts, save the last 7 days as a week template or
        plan one as drafts (#5004); a template save is not in the change history."""
        self._authorize(
            intent,
            name,
            "Die strukturierte Coach-Autorisierung erlaubt diese Entwürfe nicht.",
        )
        require_coach_scope(intent, "local_nutrition")
        if self._frequent_meals is None or self._week_templates is None:
            raise AppError(500, _NUTRITION_UNAVAILABLE)
        payload = {k: v for k, v in arguments.items() if not k.startswith("_")}
        if name == "copy_meals_as_drafts":
            # Named one by one: a missing ``ids`` must reach the refusal, never
            # the copy of a day's meals as eaten entries.
            copied = self._frequent_meals().relog(
                {
                    "ids": payload.get("ids"),
                    "meal_date": payload.get("meal_date"),
                    "planned": True,
                },
                limit=MAX_COPY_DRAFTS,
            )
            return {"ok": True, "entries": copied["entries"]}
        if name == "save_week_template":
            return {"ok": True, **self._week_templates().save(payload)}
        # Over MCP at most 30 drafts per call (athlete, #5004); the app has no cap.
        applied = self._week_templates().apply(payload, limit=MAX_COPY_DRAFTS)
        # A call that planned no day writes nothing: no change for the turn's undo.
        status = {} if applied["entries"] else {"status": "unchanged"}
        return {"ok": True, **applied, **status}

    def _execute_day_mark(
        self, name: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        """Set or clear the mark of one diary day (#4922)."""
        self._authorize(
            intent,
            name,
            "Die strukturierte Coach-Autorisierung erlaubt diese Tageswertung nicht.",
        )
        require_coach_scope(intent, "local_nutrition")
        if self._day_marks is None:
            raise AppError(500, _NUTRITION_UNAVAILABLE)
        payload = {k: v for k, v in arguments.items() if not k.startswith("_")}
        saved = self._day_marks().save(payload)
        # An identical mark writes nothing: no change for the turn's undo.
        status = {} if saved["changed"] else {"status": "unchanged"}
        return {"ok": True, "date": saved["date"], "mark": saved["mark"], **status}

    def _execute_pot_cook(
        self, name: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        """Store that a saved pot was cooked today (#5000)."""
        self._authorize(
            intent,
            name,
            "Die strukturierte Coach-Autorisierung erlaubt diesen Kochtag nicht.",
        )
        require_coach_scope(intent, "local_nutrition")
        if self._pot_cook is None:
            raise AppError(500, _NUTRITION_UNAVAILABLE)
        payload = {k: v for k, v in arguments.items() if not k.startswith("_")}
        saved = self._pot_cook().save(payload)
        # The same cook again writes nothing: no change for the turn's undo.
        status = {} if saved["changed"] else {"status": "unchanged"}
        return {"ok": True, "pot_cook": saved["pot_cook"], **status}

    def _execute_nutrition(
        self, name: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        self._authorize_nutrition_operation(name, intent)
        require_coach_scope(intent, self._nutrition_scope(name, arguments))
        if not self._nutrition_diary or not self._nutrition_meal_library:
            raise AppError(500, _NUTRITION_UNAVAILABLE)
        if name == "save_nutrition_template":
            return self._save_nutrition_template(arguments, intent)
        if name == "save_nutrition_product":
            return self._save_nutrition_product(arguments, intent)
        if name == "fill_nutrition_product_gaps":
            return self._nutrition_meal_library.product_catalog.fill_product_gaps(
                arguments.get("products")
            )
        if name == "delete_nutrition_template":
            return {
                "ok": True,
                **self._nutrition_meal_library.delete_template(
                    str(arguments.get("id") or "")
                ),
            }
        if name == "log_nutrition_template":
            entry = self._nutrition_diary.log_template(
                str(arguments.get("id") or ""),
                arguments.get("portions"),
                cooked_g=arguments.get("cooked_g"),
                meal_date=arguments.get("meal_date"),
                meal_time=arguments.get("meal_time"),
                meal_type=arguments.get("meal_type"),
                volume_ml=arguments.get("volume_ml"),
                planned=arguments.get("planned"),
            )
            return {"ok": True, "entry": entry}
        if name in {"save_nutrition_entry", "update_nutrition_entry"}:
            return self._save_or_update_nutrition_entry(name, arguments)
        entry_id = str(arguments.get("id") or arguments.get("entry_id") or "").strip()
        return {"ok": True, **self._nutrition_diary.delete_meal(entry_id)}

    @staticmethod
    def _nutrition_scope(name: str, arguments: dict[str, Any]) -> str:
        if name == "save_nutrition_template":
            payload = arguments.get("payload")
            template_id = (
                str(payload.get("id") or "").strip()
                if isinstance(payload, dict)
                else ""
            )
            return (
                f"nutrition_template:{template_id}"
                if template_id
                else "local_nutrition"
            )
        if name == "fill_nutrition_product_gaps":
            return "local_nutrition_gaps"
        if name != "save_nutrition_product":
            return "local_nutrition"
        product_id = str(structured_action_payload(arguments).get("id") or "").strip()
        return (
            f"nutrition_product:{product_id}"
            if product_id
            else "local_nutrition_product"
        )

    def _authorize_nutrition_operation(self, name: str, intent: dict[str, Any]) -> None:
        message = (
            "Die strukturierte Coach-Autorisierung erlaubt diesen Ern\u00e4hrungseintrag nicht."
            if name in {"save_nutrition_entry", "update_nutrition_entry"}
            else "Die strukturierte Coach-Autorisierung erlaubt das L\u00f6schen dieses Eintrags nicht."
        )
        self._authorize(intent, name, message)

    def _save_nutrition_product(
        self, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        nutrition = self._nutrition_meal_library_service()
        payload = structured_action_payload(arguments)
        product_id = str(payload.get("id") or "").strip()
        if product_id:
            require_coach_scope(intent, f"nutrition_product:{product_id}")
        product = (
            nutrition.product_catalog.update_product(product_id, payload)
            if product_id
            else nutrition.product_catalog.save_product(payload)
        )
        return {"ok": True, "product": product}

    def _save_or_update_nutrition_entry(
        self, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        nutrition = self._nutrition_diary_service()
        entry_id = str(arguments.get("id") or "")
        if name == "save_nutrition_entry":
            entry = nutrition.log_meal(structured_action_payload(arguments))
        elif arguments.get("eaten") is True and not arguments.get("changes"):
            # A draft meal taken over as eaten, unchanged (#4932).
            entry = nutrition.confirm_draft(entry_id)
        else:
            changes = arguments.get("changes")
            if arguments.get("eaten") is True:
                # Refuse before anything is written, for the day the changes give.
                nutrition.check_confirmable(entry_id, changes)
            entry = nutrition.correct_meal(entry_id, changes)
            if arguments.get("eaten") is True:
                # A time the athlete named stays; else the time of this call.
                named = {"logged_at", "meal_time"} & set(changes or {})
                entry = nutrition.confirm_draft(entry_id, keep_time=bool(named))
        result: dict[str, Any] = {"ok": True, "entry": entry}
        # An advisory notice; the meal is saved, so a failure never fails the call.
        try:
            notice = self._saved_product_alternatives(result["entry"])
        except Exception:  # noqa: BLE001 - advisory only; the meal is already saved.
            notice = {}
        return {**result, **notice}

    def _saved_product_alternatives(self, entry: dict[str, Any]) -> dict[str, Any]:
        """A notice when a component came from a database although a saved
        product holds every word of its name (#4465), so the client can
        correct itself."""
        catalog = self._nutrition_meal_library_service().product_catalog
        found = []
        for component in entry_components(entry):
            if component.get("kind") != "database":
                continue
            name = str(component.get("name") or "")
            saved = [
                {"id": product["id"], "name": product["name"]}
                for product in catalog.ranked_products(name, limit=3)
                if product["local_match"] == "all"
            ]
            if saved:
                found.append({"component": name, "saved_products": saved})
        if not found:
            return {}
        return {
            "saved_products_available": found,
            "notice": SAVED_PRODUCT_ALTERNATIVE_NOTICE,
        }

    def _nutrition_diary_service(self) -> NutritionDiaryService:
        if self._nutrition_diary is None:
            raise AppError(500, _NUTRITION_UNAVAILABLE)
        return self._nutrition_diary

    def _nutrition_meal_library_service(self) -> NutritionMealLibraryService:
        if self._nutrition_meal_library is None:
            raise AppError(500, _NUTRITION_UNAVAILABLE)
        return self._nutrition_meal_library

    def _execute_skinfolds(
        self, name: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        """Save one day's 3-site skinfold measurement in Körper (#3959).

        As the dialog does, the day's Garmin body composition follows once the
        turn commits; an existing day changes only with ``replace``.
        """
        self._authorize(
            intent,
            name,
            "Die strukturierte Coach-Autorisierung erlaubt diese Körperwert-Änderung nicht.",
        )
        require_coach_scope(intent, "local_body")
        if self._body_entries is None:
            raise AppError(500, "Körperwerte sind nicht verfügbar.")
        service: Any = self._body_entries("skinfolds")
        day = str(arguments.get("date") or "")
        # Any day, not only the newest ones the read lists (Gitar on #4076).
        if arguments.get("replace") is not True and service.measured_on(day):
            raise AppError(
                409,
                "Für diesen Tag gibt es schon eine Messung; sie zu ändern braucht "
                "die ausdrückliche Bitte des Athleten.",
                reason="body_entry_exists",
            )
        read = service.save({"date": day, "folds_mm": arguments.get("folds_mm")})
        measurement = next(
            (item for item in read["measurements"] if item["date"] == day), None
        )
        return {"ok": True, "stored_locally": True, "date": day,
                "measurement": measurement, "remote": read.get("remote")}  # fmt: skip

    def _execute_body(
        self, name: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        """Save one day's weight or body fat in Körper (#3640).

        An existing day's value changes only with ``replace``, which the write
        gate treats as a removal: it needs the athlete's confirmed request.
        """
        self._authorize(
            intent,
            name,
            "Die strukturierte Coach-Autorisierung erlaubt diese Körperwert-Änderung nicht.",
        )
        require_coach_scope(intent, "local_body")
        kind = arguments.get("kind")
        if kind not in _BODY_KEYS:
            raise AppError(
                400,
                "Unbekannter Körperwert; erlaubt: weight oder body_fat.",
                reason="tool_arguments_invalid",
            )
        if self._body_entries is None:
            raise AppError(500, "Körperwerte sind nicht verfügbar.")
        service = self._body_entries(kind)
        day = str(arguments.get("date") or "")
        if arguments.get("replace") is not True and any(
            entry["date"] == day for entry in service.read()["entries"]
        ):
            raise AppError(
                409,
                "Für diesen Tag gibt es schon einen Wert; ihn zu ändern braucht "
                "die ausdrückliche Bitte des Athleten.",
                reason="body_entry_exists",
            )
        read = service.save({"date": day, _BODY_KEYS[kind]: arguments.get("value")})
        value = next(e[_BODY_KEYS[kind]] for e in read["entries"] if e["date"] == day)
        return {"ok": True, "stored_locally": True, "kind": kind, "date": day,
                "value": value, "remote": read.get("remote")}  # fmt: skip

    def _execute_products(
        self, name: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        """Favourite, archive, forget or clean up products (#3958).

        Archive, forget and clean-up are deletes for the write gate, the
        clean-up also bulk; its preview and an empty run change nothing.
        """
        self._authorize(
            intent,
            name,
            "Die strukturierte Coach-Autorisierung erlaubt diese Produktänderung nicht.",
        )
        require_coach_scope(intent, "local_nutrition")
        library = self._nutrition_meal_library_service()
        payload = structured_action_payload(arguments)
        product_id = str(payload.get("id") or "")
        action, catalog = payload.get("action"), library.product_catalog
        if action == "favorite":
            product = catalog.set_favorite(product_id, payload.get("favorite"))
            return {"ok": True, "product": product}
        if action == "archive":
            return {"ok": True, "product": catalog.archive_product(product_id)}
        if action == "forget":
            return library.forget_database_food(product_id)
        if action in {"cleanup_preview", "cleanup"} and self._product_cleanup:
            cleanup = self._product_cleanup()
            if action == "cleanup_preview":
                preview = cleanup.preview(payload.get("days"))
                return {"ok": True, "status": "unchanged", **preview}
            run = cleanup.run({"days": payload.get("days"), "confirmed": True})
            return run | ({"status": "unchanged"} if run["change"] is None else {})
        raise AppError(
            400, "Unbekannte Produktaktion.", reason="tool_arguments_invalid"
        )

    @staticmethod
    def _authorize(intent: dict[str, Any], operation: str, message: str) -> None:
        if not require_operation(intent, operation):
            raise AppError(403, message, reason="intent_scope_denied")

    def _save_nutrition_template(
        self, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        meal_library = self._nutrition_meal_library_service()
        template_payload = structured_action_payload(arguments)
        template_id = str(template_payload.get("id") or "")
        if template_id:
            require_coach_scope(intent, f"nutrition_template:{template_id}")
        else:
            template_payload.setdefault("source", "coach")
        return {
            "ok": True,
            "template": meal_library.save_template(
                template_payload,
                **(
                    {"expected_calculation": arguments["_food_calculation"]}
                    if "_food_calculation" in arguments
                    else {}
                ),
            ),
        }
