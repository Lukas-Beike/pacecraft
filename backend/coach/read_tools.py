"""Dispatch read-only Coach tools to their owning domain services."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import date
from typing import Any, Final

from backend.athlete.profile import ProfileService, coach_profile
from backend.coach.context import (
    CONTEXT_SECTIONS,
    CoachContextService,
    bounded_coach_context_sections_by_priority,
    coach_context_json_size,
)
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.nutrition.catalog import INCOMPLETE_PRODUCTS_NOTICE
from backend.nutrition.diary import NutritionDiaryService
from backend.nutrition.food_database import ambiguity
from backend.nutrition.meal_library import NutritionMealLibraryService
from backend.nutrition.meal_plan import MealPlanService
from backend.nutrition.models import validate_iso_date

# All ingredients of one meal fit one lookup, matching nutrition_components.
MAX_FOOD_LOOKUP_QUERIES = 20
# Products with gaps per page of list_incomplete_nutrition_products.
LIST_PAGE: Final = 50


FOOD_DATABASE_UNAVAILABLE = "Lebensmitteldatenbank ist nicht verfügbar."

# lookup_food is local first (#3080): a saved product named like the searched
# food answers, and a provider is asked on a miss or when the athlete's own
# request names it. The tool execution sets NAMED_FOOD_SOURCES from that
# request; a model argument of that name is replaced.
NAMED_FOOD_SOURCES: Final = "_named_food_sources"
LOCAL_HIT: Final = "local_hit"
EXTERNAL_AFTER_MISS: Final = "external_after_miss"
EXTERNAL_REQUESTED: Final = "external_requested"
# The diagnostics count these per step, in this order.
LOOKUP_OUTCOMES: Final = (LOCAL_HIT, EXTERNAL_AFTER_MISS, EXTERNAL_REQUESTED)
SAVED_PRODUCT_NOTICE: Final = (
    "Gespeicherte Produkte mit diesem Namen gefunden; nimm das, das dasselbe "
    "Lebensmittel ist, sonst frag nach. Externe Quellen werden nur gefragt, "
    "wenn der Athlet sie selbst nennt."
)
_FOOD_SOURCE_NAMES: Final = (
    ("yazio", re.compile(r"yazio", re.IGNORECASE)),
    ("open_food_facts", re.compile(r"open\s*food\s*facts|\boff\b", re.IGNORECASE)),
    ("bls", re.compile(r"\bbls\b|bundeslebensmittelschl", re.IGNORECASE)),
)
# The context a read returns at most, in characters.
CONTEXT_CHARACTER_LIMIT: Final = 40_000


def athlete_request_text(context: Mapping[str, Any]) -> str:
    """The athlete's own request of the turn: the current message and, while a
    clarification is open, the messages it answers (#3080)."""
    pending = context.get("pending_request")
    asked = pending.get("source_message_ids") if isinstance(pending, Mapping) else None
    ids = {context.get("current_user_message_id"), *(asked or ())}
    return "\n".join(
        str(item.get("content") or "")
        for item in context.get("messages") or ()
        if isinstance(item, Mapping)
        and item.get("role") == "user"
        and item.get("id") in ids
    )


def named_food_sources(text: str) -> list[str]:
    """The food sources the athlete's request names."""
    return [source for source, words in _FOOD_SOURCE_NAMES if words.search(text)]


class CoachReadToolService:
    """Own read-tool selection, bounds, and response projection."""

    def __init__(
        self,
        profile_service: Callable[[], ProfileService],
        change_history_service: Callable[[], ChangeHistoryService],
        nutrition_diary: Callable[[], NutritionDiaryService] | None = None,
        nutrition_meal_library: Callable[[], NutritionMealLibraryService] | None = None,
        context_service: Callable[[], CoachContextService] | None = None,
        energy_view: Callable[[str | None], dict[str, Any]] | None = None,
        session_fuelling: Callable[[], dict[str, Any]] | None = None,
        race_week: Callable[[], dict[str, Any]] | None = None,
        meal_plan: Callable[[], MealPlanService] | None = None,
    ) -> None:
        self._race_week = race_week
        # The check of a proposed day (#4932).
        self._meal_plan = meal_plan
        self._energy_view = energy_view
        self._session_fuelling = session_fuelling
        self._profile_service = profile_service
        self._change_history_service = change_history_service
        self._nutrition_diary = nutrition_diary
        self._nutrition_meal_library = nutrition_meal_library
        self._context_service = context_service

    def execute(self, name: str, arguments: dict[str, Any]) -> dict[str, Any] | None:
        if name == "read_coach_context":
            return self._read_coach_context(arguments)
        return self._execute_domain_read(name, arguments)

    def context_sections(self, sections: Any) -> tuple[list[str], dict[str, Any]]:
        """The requested context sections, validated and unbounded."""
        if (
            not isinstance(sections, list)
            or not 1 <= len(sections) <= len(CONTEXT_SECTIONS)
            or any(
                not isinstance(section, str) or section not in CONTEXT_SECTIONS
                for section in sections
            )
        ):
            raise AppError(
                400,
                "Ungültige Coach-Kontextabschnitte.",
                reason="invalid_context_sections",
            )
        if self._context_service is None:
            raise AppError(503, "Coach-Kontext ist nicht verfügbar.")
        requested = list(dict.fromkeys(sections))
        return requested, self._context_service().build(frozenset(requested))

    def _read_coach_context(self, arguments: dict[str, Any]) -> dict[str, Any]:
        requested, context = self.context_sections(arguments.get("sections"))
        bounded = bounded_coach_context_sections_by_priority(
            context, CONTEXT_CHARACTER_LIMIT
        )
        return {
            "ok": True,
            "context": bounded,
            "projection": {
                "requested_sections": requested,
                "characters": coach_context_json_size(bounded),
                "complete": coach_context_json_size(context) <= CONTEXT_CHARACTER_LIMIT,
                "omitted_sections": sorted(
                    section for section in requested if section not in bounded
                ),
            },
        }

    def _execute_domain_read(
        self, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any] | None:
        if name == "read_profile":
            return {"ok": True, "profile": coach_profile(self._profile_service().get())}
        if name == "list_change_history":
            limit = self._bounded_integer(
                arguments, "limit", 100, 500, "Historienlimit ist ungültig."
            )
            return {"ok": True, "changes": self._change_history_service().list(limit)}
        if name == "read_nutrition":
            return self._read_nutrition(arguments)
        if name in {"lookup_food", "calculate_food_nutrition"}:
            return self._food_database_read(name, arguments)
        if name == "list_incomplete_nutrition_products":
            return self._list_incomplete_products(
                arguments.get("audit") is True,
                arguments.get("saturated_fat") is True,
                arguments.get("after"),
            )
        if name == "check_meal_plan" and self._meal_plan is not None:
            return self._meal_plan().check(arguments)
        return None

    def _list_incomplete_products(
        self, audit: bool, saturated_fat: bool, after: Any
    ) -> dict[str, Any]:
        if self._nutrition_meal_library is None:
            raise AppError(503, FOOD_DATABASE_UNAVAILABLE)
        catalog = self._nutrition_meal_library().product_catalog
        if audit:
            products = catalog.list_audited_products()
            return {
                "ok": True,
                "products": products,
                "notice": INCOMPLETE_PRODUCTS_NOTICE,
            }
        # One row past the page tells whether a next page exists; the next page
        # starts behind the last product listed (#5099).
        products = catalog.list_incomplete_products(
            LIST_PAGE + 1,
            saturated_fat=saturated_fat,
            after=after if isinstance(after, str) and after else None,
        )
        page = products[:LIST_PAGE]
        return {
            "ok": True,
            "products": page,
            **(
                {"more": True, "next_after": page[-1]["id"]}
                if len(products) > LIST_PAGE
                else {}
            ),
            "notice": INCOMPLETE_PRODUCTS_NOTICE,
        }

    def _food_database_read(
        self, name: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if self._nutrition_meal_library is None:
            raise AppError(503, FOOD_DATABASE_UNAVAILABLE)
        nutrition = self._nutrition_meal_library()
        if name == "lookup_food":
            return self._lookup_food(nutrition, arguments)
        return self._calculate_food(nutrition, arguments)

    @classmethod
    def _lookup_food(
        cls, nutrition: NutritionMealLibraryService, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        # Set by the tool execution from the athlete's own message, never the model.
        named = frozenset(arguments.get(NAMED_FOOD_SOURCES) or ())
        arguments = {k: v for k, v in arguments.items() if k != NAMED_FOOD_SOURCES}
        queries = arguments.get("queries")
        if queries is None:
            return cls._lookup_one_food(nutrition, arguments, named)
        if arguments.get("barcode") or not isinstance(queries, list):
            raise AppError(
                400, "queries ist eine Liste von Suchbegriffen ohne barcode."
            )
        unique: dict[str, str] = {}
        for term in [arguments.get("query"), *queries]:
            if isinstance(term, str) and term.strip():
                unique.setdefault(term.strip().casefold(), term.strip())
        if not 1 <= len(unique) <= MAX_FOOD_LOOKUP_QUERIES:
            raise AppError(
                400,
                f"queries muss 1 bis {MAX_FOOD_LOOKUP_QUERIES} Suchbegriffe enthalten.",
            )
        source = arguments.get("source")
        results: list[dict[str, Any]] = []
        errors: list[AppError] = []
        # One call covers a whole meal; a failed term keeps the others usable.
        for term in unique.values():
            try:
                result = cls._lookup_one_food(
                    nutrition,
                    {"query": term, **({"source": source} if source else {})},
                    named,
                )
            except AppError as exc:
                errors.append(exc)
                result = {"ok": False, "error": exc.message, "reason": exc.reason}
            results.append({"query": term, **result})
        if len(errors) == len(results):
            raise errors[0]
        return {"ok": True, "results": results}

    @classmethod
    def _lookup_one_food(
        cls,
        nutrition: NutritionMealLibraryService,
        arguments: dict[str, Any],
        named: frozenset[str],
    ) -> dict[str, Any]:
        query = str(arguments.get("query") or arguments.get("q") or "").strip()
        # A source the athlete named stands when the model omits one.
        source = (
            str(arguments.get("source") or next(iter(sorted(named)), ""))
            .strip()
            .lower()
        )
        if (
            query
            and not arguments.get("barcode")
            and source in {"bls", "open_food_facts", "yazio"}
        ):
            return cls._lookup_food_source(
                nutrition, arguments, query, source, requested=source in named
            )
        if not (arguments.get("barcode") or arguments.get("query")):
            return nutrition.food_database.lookup(arguments)
        result = nutrition.product_catalog.lookup_product(arguments)
        local = result.get("local") is True
        return {
            **({} if local else ambiguity(result.get("foods"))),
            **result,
            "lookup_outcome": LOCAL_HIT if local else EXTERNAL_AFTER_MISS,
        }

    @staticmethod
    def _lookup_food_source(
        nutrition: NutritionMealLibraryService,
        arguments: dict[str, Any],
        query: str,
        source: str,
        *,
        requested: bool,
    ) -> dict[str, Any]:
        """One provider's lookup, unless a saved product fits and the athlete's
        own message does not name that provider (#3080)."""
        # Ranked by the words they hold, packaging words ignored (#4465).
        local_products = nutrition.product_catalog.ranked_products(query)
        fitting = [p for p in local_products if p["local_match"] == "all"]
        if fitting and not requested:
            return {
                "ok": True,
                "foods": [],
                "local_products": fitting,
                "lookup_outcome": LOCAL_HIT,
                "notice": SAVED_PRODUCT_NOTICE,
            }
        try:
            result = nutrition.food_database.lookup(
                {**arguments, "query": query, "source": source}
            )
        except AppError as exc:
            # Saved matches stay usable whenever the external lookup fails.
            if not local_products:
                raise
            result = {
                "ok": True,
                "foods": [],
                "notice": f"Externe Suche nicht möglich: {exc.message} Nur gespeicherte Produkte verfügbar.",
            }
        result = {
            **ambiguity(result.get("foods")),
            **result,
            "lookup_outcome": EXTERNAL_REQUESTED if requested else EXTERNAL_AFTER_MISS,
        }
        return (
            {"local_products": local_products, **result} if local_products else result
        )

    @staticmethod
    def _calculate_food(
        nutrition: NutritionMealLibraryService, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if "components" in arguments and (
            "ingredients" in arguments or "product_id" in arguments
        ):
            raise AppError(
                400,
                "Komponenten können nicht mit Legacy-Lebensmittelreferenzen kombiniert werden.",
            )
        if arguments.get("product_id"):
            return nutrition.product_catalog.calculate_product(
                str(arguments.get("product_id")),
                arguments.get("amount"),
                str(arguments.get("unit") or ""),
            )
        if "components" in arguments:
            return {
                "ok": True,
                **nutrition.product_catalog.calculate_components(
                    arguments["components"]
                ),
            }
        return {
            "ok": True,
            **nutrition.food_database.calculate(arguments.get("ingredients")),
        }

    def _read_nutrition(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if arguments.get("energy") is True and self._energy_view is not None:
            # The view of the asked day, as the diary reads it (#3755), for
            # tomorrow its expected part only (#4591); without a date, yesterday.
            return {"ok": True, "energy": self._energy_view(arguments.get("date"))}
        if arguments.get("sessions") is True and self._session_fuelling is not None:
            return {"ok": True, "session_fuelling": self._session_fuelling()}
        if arguments.get("race") is True and self._race_week is not None:
            return {"ok": True, "race_week": self._race_week()}
        if not self._nutrition_diary or not self._nutrition_meal_library:
            return {"ok": False, "error": "NutritionService ist nicht verfügbar."}
        service = self._nutrition_diary()
        meal_library = self._nutrition_meal_library()
        templates = meal_library.list_templates()
        products = meal_library.product_catalog.list_products()
        product_projection = (
            {"products": products} if isinstance(products, list) else {}
        )
        if arguments.get("date"):
            day = service.sync_status.get_day_summary(str(arguments["date"]))
            # The day's draft meals, outside every total (#4932).
            drafts = service.drafts(str(day["date"]))
            return {
                "ok": True,
                "templates": templates,
                **product_projection,
                **day,
                "drafts": drafts,
            }
        if arguments.get("start") and arguments.get("end"):
            start = validate_iso_date(arguments["start"])
            end = validate_iso_date(arguments["end"])
            if (date.fromisoformat(end) - date.fromisoformat(start)).days > 30:
                raise AppError(
                    400,
                    "Der Ernährungszeitraum darf höchstens 31 Tage umfassen.",
                    reason="range_too_large",
                )
            return {
                "ok": True,
                "templates": templates,
                **product_projection,
                "summaries": service.get_range_summary(start, end),
            }
        return {
            "ok": True,
            "templates": templates,
            **product_projection,
            **service.get_today_summary(),
        }

    @staticmethod
    def _bounded_integer(
        arguments: dict[str, Any], key: str, default: int, maximum: int, error: str
    ) -> int:
        try:
            return max(1, min(int(arguments.get(key, default)), maximum))
        except (TypeError, ValueError) as exc:
            raise AppError(400, error, reason="invalid_list_request") from exc
