"""Build the change-history and undo services from the application context."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any

from backend.app.context import AppContext
from backend.canonical.vocabulary import MetricKind
from backend.db.repositories import ProfileRepository
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService


@dataclass(frozen=True)
class HistoryServices:
    change_history_service: Callable[[], ChangeHistoryService]
    undo_service: Callable[[], HistoryUndoService]


def build_history(ctx: AppContext) -> HistoryServices:
    """Fresh services per call over the current database and domain owners."""
    profiles = ProfileRepository(ctx.key_values)

    def restored(kind: MetricKind, day: date) -> None:
        ctx.garmin.body_push_service().mark_restored(day)
        if kind is MetricKind.WEIGHT:
            ctx.wahoo.weight_push_service().mark_restored()

    def record_services() -> dict[str, Any]:
        athlete, nutrition = ctx.athlete, ctx.nutrition
        return {
            "nutrition_entry": nutrition.diary_service(),
            "nutrition_template": nutrition.meal_library_service(),
            "nutrition_product": nutrition.product_catalog_service(),
            "nutrition_product_cleanup": nutrition.product_cleanup(),
            "nutrition_product_reprice": nutrition.product_reprice(),
            # The Coach's food gap fill is recorded and undone there.
            "food_database_entry": nutrition.food_mirror(),
            # An undone body entry reaches Garmin and, for a weight, Wahoo with
            # their next refresh (#3640).
            "body_entry": athlete.body_entry_history(restored),
            # The race fuelling plans written over MCP (#4913).
            "race_fuelling_plan": nutrition.race_plan(),
            # The gut tolerance marks of fuelled sessions (#4925).
            "session_tolerance": nutrition.session_tolerance(),
            # The athlete's marks of diary days (#4922).
            "diary_day_mark": nutrition.day_marks(),
            # The cook of a saved pot (#5000).
            "pot_cook": nutrition.pot_cook(),
        }

    def change_history_service() -> ChangeHistoryService:
        return ChangeHistoryService(
            ctx.database(), profiles, record_services=record_services()
        )

    def undo_service() -> HistoryUndoService:
        profile = ctx.athlete.profile()
        return HistoryUndoService(
            ctx.database(),
            change_history_service(),
            profile,
            record_services=record_services(),
            profile_mutation_coordinator=profile.mutation_coordinator,
        )

    return HistoryServices(change_history_service, undo_service)
