"""Build the Coach local, context, read-tool and proposal services (#2102).

Every service reads the live configuration, database and domain owners from the
application context when it is built, so a configuration change or a restore
applies without a restart. A service that another Coach service needs later
(the dialogue tools) is read from the context at call time.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any

from backend import change_history
from backend.app.context import AppContext
from backend.athlete.body_records import read_current_body
from backend.canonical.vocabulary import GARMIN_ID
from backend.coach import context as coach_context
from backend.coach import limits as coach_limits
from backend.coach.activity_read_tools import CoachActivityReadToolService
from backend.coach.clarification import CoachClarificationService
from backend.coach.context import (
    CoachPerformanceContextReader,
    CoachPlanningContextReader,
    CoachStructuredContextService,
    CoachTrainingContextService,
)
from backend.coach.dialogue_action import CoachDialogueActionService
from backend.coach.dialogue_plan_scope import CoachDialoguePlanScopeService
from backend.coach.proposal_creation import CoachProposalCreationService
from backend.coach.read_tools import CoachReadToolService, DerivedReads
from backend.errors import AppError
from backend.history.wiring import HistoryServices
from backend.performance.canonical_inputs import CanonicalPerformanceSource
from backend.performance.wiring import threshold_estimates_reader
from backend.planning.compact_activities import ActivitySummarySource
from backend.planning.wiring import PlanGuardServices
from backend.runtime import clock as runtime_clock


@dataclass(frozen=True)
class CoachLocalServices:
    dialogue_action_service: Callable[[], CoachDialogueActionService]
    clarification_service: Callable[[], CoachClarificationService]


@dataclass(frozen=True)
class CoachContextServices:
    structured_context_service: Callable[[], CoachStructuredContextService]
    training_context_service: Callable[[], CoachTrainingContextService]


@dataclass(frozen=True)
class CoachReadToolServices:
    read_service: Callable[[], CoachReadToolService]
    activity_read_service: Callable[[], CoachActivityReadToolService]


@dataclass(frozen=True)
class CoachProposalServices:
    creation_service: Callable[[], CoachProposalCreationService]


def athlete_today(ctx: AppContext) -> Callable[[], date]:
    """The athlete's local day, read from the live clock on each call."""

    def today() -> date:
        return ctx.clock.now().date()

    return today


def build_coach_local(ctx: AppContext) -> CoachLocalServices:
    """Fresh Coach-local dialogue services over the live owners."""
    local_date = athlete_today(ctx)

    def dialogue_action_service() -> CoachDialogueActionService:
        manager = ctx.database()
        return CoachDialogueActionService(
            manager,
            ctx.sync_job_queue.service,
            CoachDialoguePlanScopeService(manager),
            local_date,
        )

    def clarification_service() -> CoachClarificationService:
        return CoachClarificationService(ctx.database(), ctx.key_values)

    return CoachLocalServices(dialogue_action_service, clarification_service)


def _context_limits() -> dict[str, Any]:
    return {
        "local_planned_limit": coach_context.COACH_LOCAL_PLANNED_LIMIT,
        "library_limit": coach_context.COACH_LIBRARY_LIMIT,
        "library_description_limit": coach_context.COACH_LIBRARY_DESCRIPTION_LIMIT,
        "section_limits": coach_context.COACH_CONTEXT_SECTION_LIMITS,
        "total_char_limit": coach_context.COACH_CONTEXT_TOTAL_CHAR_LIMIT,
        "activity_limit_per_sport": coach_context.COACH_RECENT_ACTIVITIES_PER_SPORT,
        "planned_event_limit": coach_context.COACH_PLANNED_EVENT_LIMIT,
    }


def build_coach_context(
    ctx: AppContext,
    *,
    threshold_warnings: Callable[[], Any],
    plan_guard: PlanGuardServices,
) -> CoachContextServices:
    """Fresh bounded context services; limits read per call."""
    local_date = athlete_today(ctx)

    def canonical_reader() -> Any:
        return ctx.canonical_read

    canonical = CanonicalPerformanceSource(
        database_manager=ctx.database,
        observation_reader=canonical_reader,
        serving=canonical_reader,
        activity_summaries=canonical_reader,
        coverage=canonical_reader,
        current_body=lambda reader, db, day: read_current_body(
            reader, db, day, ctx.athlete.skinfolds().measurements_on
        ),
    )
    activity_rows = ActivitySummarySource(
        database_manager=ctx.database,
        reader=canonical_reader,
        coverage=canonical_reader,
    )

    def session_feedback(keys: list[str]) -> list[dict[str, Any]]:
        """The session-aware local feedback the load rollups' session-RPE load reads."""
        return ctx.athlete.activity_feedback().for_activity_ids(
            keys, sessions_only=True
        )

    def zone_configurations() -> Any:
        return ctx.athlete.zones().configurations()

    def lt1_session_records(days: int) -> Any:
        return ctx.performance.curve_records(days)

    def mcp_written() -> list[str]:
        with ctx.database().reader() as db:
            return change_history.mcp_written_records(db)

    def structured_context_service() -> CoachStructuredContextService:
        athlete, planning, garmin = ctx.athlete, ctx.planning, ctx.garmin
        return CoachStructuredContextService(
            athlete.checkin(),
            ctx.weather.service(),
            athlete.activity_feedback(),
            CoachPlanningContextReader(
                planning.planned_unit(),
                ctx.planning_workflows.daily_planning_context_service(),
                ctx.external_calendar.reader(),
                planning.competition(),
                planning.training_plan(),
                ctx.planning_workflows.adaptive_replan_preview_service(),
                local_date,
                cap_for=lambda: ctx.run_lthr.cap_resolver(),
            ),
            CoachPerformanceContextReader(
                athlete.profile(),
                garmin.payload_service(),
                garmin.projection_service(),
                local_date,
                canonical,
                activity_rows,
                session_feedback=session_feedback,
                lt1_session_records=lt1_session_records,
                chest_strap_max_hr=ctx.performance.chest_strap_max_hr,
                first_thresholds=lambda: athlete.first_thresholds().dated(),
            ),
            nutrition_meal_library=ctx.nutrition.meal_library_service,
            zone_configurations=zone_configurations,
            threshold_warnings=threshold_warnings,
            first_threshold_estimate=lambda: ctx.athlete.first_threshold().estimate(),
            lt2_estimates=lambda: ctx.athlete.second_threshold(
                ctx.performance.curve_records
            ).estimates(),
            threshold_offers=lambda estimates: ctx.athlete.second_threshold(
                ctx.performance.curve_records
            ).offers(estimates),
            planning_brief=lambda: plan_guard.plan_guard_service().brief(),
            today=local_date,
        )

    def training_context_service() -> CoachTrainingContextService:
        limits = _context_limits()
        return CoachTrainingContextService(
            structured_context_service(),
            ctx.planning.workout_library(),
            local_planned_limit=limits["local_planned_limit"],
            library_limit=limits["library_limit"],
            library_description_limit=limits["library_description_limit"],
            section_limits=limits["section_limits"],
            total_char_limit=limits["total_char_limit"],
            activity_limit_per_sport=limits["activity_limit_per_sport"],
            planned_event_limit=limits["planned_event_limit"],
            mcp_written=mcp_written,
        )

    return CoachContextServices(structured_context_service, training_context_service)


def build_coach_read_tools(
    ctx: AppContext,
    *,
    activity_read: Callable[[], Any],
    history: HistoryServices,
    plan_guard: PlanGuardServices,
    after_details: Callable[[Mapping[str, Any]], None] | None = None,
) -> CoachReadToolServices:
    """Fresh read-only tool services; the activity reads come from the HTTP layer.

    ``after_details`` is the hook that starts the derived passes once a read loaded
    a session's details (#4755)."""
    local_date = athlete_today(ctx)

    def fetch_details(provider: str, provider_activity_id: str) -> bool:
        """One bounded fetch of a Garmin activity's missing details for a read that may
        load them (#4755): none while a rate limit holds the reads, and a busy or failed
        fetch only leaves the details as they are. It uses no refresh budget."""
        garmin = ctx.garmin
        if provider != GARMIN_ID or garmin.sync_state_service().rate_limit_until():
            return False
        try:
            result = garmin.activity_detail_service().refresh(provider_activity_id)
        except AppError, ValueError:
            return False
        # Only a fetch that stored sets counts: inside the cooldown nothing was loaded.
        stored = result.get("status") in {"completed", "partial"}
        if stored and after_details is not None:
            # The derived passes (load, metrics, routes) read the new sets, as after a sync job.
            after_details({"provider": GARMIN_ID, "type": "activity_details"})
        return stored

    def activity_read_service() -> CoachActivityReadToolService:
        return CoachActivityReadToolService(
            activity_read(),
            ctx.garmin.payload_service(),
            ctx.athlete.profile(),
            local_date,
            ctx.performance.training_reports(),
            ctx.planning.planned_unit(),
            plan_guard.planned_unit_estimator(),
            ctx.athlete.session_corrections(),
            ctx.session_report_counts,
            ctx.planning.competition,
            ctx.nutrition.energy_before,
            ctx.clock.now,
            fetch_details,
        )

    def read_service() -> CoachReadToolService:
        return CoachReadToolService(
            ctx.athlete.profile,
            ctx.planning_workflows.structured_training_state_service,
            activity_read_service,
            ctx.planning.workout_library,
            ctx.planning.planned_unit,
            history.change_history_service,
            ctx.planning.competition,
            ctx.planning.training_plan,
            coach_limits.COACH_TRAINING_CHANGE_LIMIT,
            ctx.nutrition.diary_service,
            ctx.nutrition.meal_library_service,
            ctx.coach_context.structured_context_service,
            derived=DerivedReads(
                energy_view=ctx.nutrition.energy_view,
                threshold_estimates=threshold_estimates_reader(ctx),
            ),
        )

    return CoachReadToolServices(read_service, activity_read_service)


def build_coach_proposals(ctx: AppContext) -> CoachProposalServices:
    """Fresh proposal-creation services."""
    local_date = athlete_today(ctx)
    utc_now = runtime_clock.utc_now

    def now() -> float:
        return time.time()

    def creation_service() -> CoachProposalCreationService:
        return CoachProposalCreationService(
            ctx.database(),
            now=now,
            utc_now=utc_now,
            uuid_factory=uuid.uuid4,
            today=local_date,
        )

    return CoachProposalServices(creation_service)
