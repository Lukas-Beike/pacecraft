"""Build the Coach read-tool services (#2102).

Every service reads the live configuration, database and domain owners from the
application context when it is built, so a configuration change or a restore
applies without a restart.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from backend import change_history
from backend.app.context import AppContext
from backend.athlete.body_records import CurrentBody, read_current_body
from backend.coach.context import CoachContextService
from backend.coach.read_tools import CoachReadToolService
from backend.history.wiring import HistoryServices


@dataclass(frozen=True)
class CoachReadToolServices:
    read_service: Callable[[], CoachReadToolService]
    context_service: Callable[[], CoachContextService]


def athlete_today(ctx: AppContext) -> Callable[[], date]:
    """The athlete's local day, read from the live clock on each call."""

    def today() -> date:
        return ctx.clock.now().date()

    return today


def build_coach_read_tools(
    ctx: AppContext, *, history: HistoryServices
) -> CoachReadToolServices:
    """Fresh read-only tool services over the live owners."""
    local_date = athlete_today(ctx)

    def current_body() -> CurrentBody:
        skinfolds = ctx.athlete.skinfolds()
        with ctx.database().read_snapshot() as db:
            return read_current_body(
                ctx.canonical_read,
                db,
                local_date(),
                skinfolds.measurements_on,
                # The loading water around a race is no tissue (#4913).
                ctx.nutrition.water_days,
            )

    def mcp_written() -> list[str]:
        with ctx.database().reader() as db:
            return change_history.mcp_written_records(db)

    def context_service() -> CoachContextService:
        return CoachContextService(
            profile=lambda: ctx.athlete.profile().get(),
            current_body=current_body,
            products=lambda limit: (
                ctx.nutrition.meal_library_service().product_catalog.list_products(
                    limit=limit
                )
            ),
            mcp_written=mcp_written,
            today=local_date,
            skinfold_sum=lambda: ctx.athlete.skinfolds().read()["sum"],
        )

    def read_service() -> CoachReadToolService:
        return CoachReadToolService(
            ctx.athlete.profile,
            history.change_history_service,
            ctx.nutrition.diary_service,
            ctx.nutrition.meal_library_service,
            context_service,
            energy_view=ctx.nutrition.energy_view,
            session_fuelling=ctx.nutrition.session_fuelling,
            race_week=ctx.nutrition.race_week,
            meal_plan=ctx.nutrition.meal_plan,
        )

    return CoachReadToolServices(read_service, context_service)
