"""Build the local planning services from the application context."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import partial
from typing import Any

from backend.app.context import AppContext
from backend.athlete.checkins import (
    CHECKIN_TEXT_LIMITS,
    RECURRING_WINDOW_DAYS,
    recurring_complaints,
)
from backend.db import coach_store, garmin_store
from backend.db.repositories import (
    CompetitionRepository,
    PlanAdjustmentRepository,
    PlanningStateRepository,
    TrainingPlanRepository,
)
from backend.nutrition.macro_context import body_weight
from backend.performance.infection_hint import infection_hint_reader
from backend.planning import adaptive as planning_adaptive
from backend.planning import changes as planning_changes
from backend.planning.adaptive_preview_service import (
    AdaptivePreviewLimits,
    AdaptiveReplanPreviewService,
)
from backend.planning.calendar_service import CalendarConflictService
from backend.planning.competition_service import CompetitionService
from backend.planning.daily_context_service import DailyPlanningContextService
from backend.planning.illness_return_signals import overnight_reader
from backend.planning.leg_strength import strength_expected
from backend.planning.library_plan_service import WorkoutLibraryPlanService
from backend.planning.library_service import WorkoutLibraryService
from backend.planning.local_plan_creation_service import (
    LocalTrainingPlanCreationService,
)
from backend.planning.plan_guard_service import (
    LAST_TEST_DAYS,
    BriefHistory,
    PlanGuardService,
    read_completed,
    read_lessons,
    read_load_thresholds,
    read_progress,
    recent_illness,
    reported_until,
)
from backend.planning.planned_unit_load import PlannedUnitEstimator
from backend.planning.planned_unit_service import PlannedUnitService
from backend.planning.race_caffeine import RaceCaffeineService
from backend.planning.replacement_service import (
    StructuredTrainingPlanReplacementService,
)
from backend.planning.run_hr_cap import profile_run_caps
from backend.planning.state_service import StructuredTrainingStateService
from backend.planning.training_plans import TrainingPlanService
from backend.providers import calendar as calendar_provider
from backend.providers.garmin_exercise_stats import SECTION
from backend.providers.garmin_exercise_stats import (
    exercise_stats as garmin_exercise_stats,
)
from backend.runtime import clock as runtime_clock
from backend.runtime import events as runtime_events


@dataclass(frozen=True)
class PlanningDataServices:
    competition: Callable[[], CompetitionService]
    training_plan: Callable[[], TrainingPlanService]
    planned_unit: Callable[[], PlannedUnitService]
    workout_library: Callable[[], WorkoutLibraryService]
    adaptive_apply: Callable[[], planning_adaptive.AdaptiveReplanApplyService]
    race_caffeine: Callable[[], RaceCaffeineService]


@dataclass(frozen=True)
class PlanningWorkflowServices:
    calendar_conflict_service: Callable[[], CalendarConflictService]
    workout_library_plan_service: Callable[[], WorkoutLibraryPlanService]
    local_plan_creation_service: Callable[[], LocalTrainingPlanCreationService]
    daily_planning_context_service: Callable[[], DailyPlanningContextService]
    structured_training_state_service: Callable[[], StructuredTrainingStateService]
    structured_training_change_validator: Callable[
        [], planning_changes.StructuredTrainingChangeValidator
    ]
    structured_training_change_service: Callable[
        [], planning_changes.StructuredTrainingChangeService
    ]
    structured_training_plan_replacement_service: Callable[
        [], StructuredTrainingPlanReplacementService
    ]
    adaptive_replan_preview_service: Callable[[], AdaptiveReplanPreviewService]


@dataclass(frozen=True)
class PlanGuardServices:
    plan_guard_service: Callable[[], PlanGuardService]
    planned_unit_estimator: Callable[[], PlannedUnitEstimator]
    # The illness the plan guard reads: until when, and the approved pause it
    # comes from (#4432).
    illness_reading: Callable[[], dict[str, Any]]


def _publish_changed(topic: str) -> None:
    runtime_events.STATE_EVENT_BUFFER.publish(topic, {"status": "changed"})


def build_planning_data(ctx: AppContext) -> PlanningDataServices:
    """Fresh services per call over the current database."""
    competitions = CompetitionRepository()
    training_plans = TrainingPlanRepository()
    plan_adjustments = PlanAdjustmentRepository()

    def local_date() -> Any:
        return ctx.clock.now().date()

    def competition() -> CompetitionService:
        return CompetitionService(
            ctx.database(),
            competitions,
            runtime_clock.utc_now,
            local_date,
        )

    def training_plan() -> TrainingPlanService:
        return TrainingPlanService(
            ctx.database(),
            training_plans,
            ctx.key_values,
            ctx.planning_revision,
            runtime_events.STATE_EVENT_BUFFER,
            runtime_clock.utc_now,
        )

    def planned_unit() -> PlannedUnitService:
        return PlannedUnitService(
            ctx.database(),
            ctx.planning_revision,
            runtime_clock.utc_now,
            local_date,
            uuid.uuid4,
            ctx.redactor.redact_text,
            ctx.planning_workflows.calendar_conflict_service(),
            partial(_publish_changed, "planning"),
            lambda db, payloads: ctx.run_lthr.resync(db, payloads),
            lambda db, plan_ids: training_plan().update_bounds(db, plan_ids),
            cap_origin=lambda: ctx.run_lthr.origin_resolver(),
            cap_for=lambda: ctx.run_lthr.cap_resolver(),
        )

    def workout_library() -> WorkoutLibraryService:
        return WorkoutLibraryService(
            ctx.database(),
            runtime_clock.utc_now,
            uuid.uuid4,
            partial(_publish_changed, "planning"),
        )

    def adaptive_apply() -> planning_adaptive.AdaptiveReplanApplyService:
        return planning_adaptive.AdaptiveReplanApplyService(
            ctx.database(),
            plan_adjustments,
            ctx.planning_revision,
            local_date,
            runtime_clock.utc_now,
            ctx.planning_workflows.calendar_conflict_service(),
            lambda db, plan_ids: training_plan().update_bounds(db, plan_ids),
            checkins=ctx.athlete.checkin(),
        )

    def race_caffeine() -> RaceCaffeineService:
        return RaceCaffeineService(
            ctx.database(),
            ctx.key_values,
            runtime_clock.utc_now,
            competition,
            partial(body_weight, ctx.public_state.performance_state_service),
        )

    return PlanningDataServices(
        competition,
        training_plan,
        planned_unit,
        workout_library,
        adaptive_apply,
        race_caffeine,
    )


def build_planning_workflows(ctx: AppContext) -> PlanningWorkflowServices:
    """Fresh planning reads, local mutations and adaptive previews per call."""
    plan_state = PlanningStateRepository()
    training_plans = TrainingPlanRepository()
    plan_adjustments = PlanAdjustmentRepository()
    calendar_window_days = calendar_provider.EXTERNAL_CALENDAR_WINDOW_DAYS
    checkin_text_limit = CHECKIN_TEXT_LIMITS["illness"]

    def local_date() -> Any:
        return ctx.clock.now().date()

    def observation_reader() -> Any:
        return ctx.canonical_read

    def calendar_conflict_service() -> CalendarConflictService:
        return CalendarConflictService(ctx.database(), ctx.external_calendar.reader())

    def workout_library_plan_service() -> WorkoutLibraryPlanService:
        return WorkoutLibraryPlanService(
            ctx.database(),
            ctx.planning.planned_unit(),
            calendar_conflict_service(),
            partial(_publish_changed, "planning"),
            ctx.planning.training_plan(),
        )

    def local_plan_creation_service() -> LocalTrainingPlanCreationService:
        return LocalTrainingPlanCreationService(
            ctx.database(),
            training_plans,
            ctx.planning.planned_unit(),
            ctx.planning.workout_library(),
            calendar_conflict_service(),
            ctx.planning_revision,
            local_date,
            runtime_clock.utc_now,
            uuid.uuid4,
            ctx.logger,
        )

    def daily_planning_context_service() -> DailyPlanningContextService:
        return DailyPlanningContextService(
            ctx.database(),
            ctx.key_values,
            ctx.athlete.checkin(),
            ctx.external_calendar.reader(),
            ctx.morning_body_battery_service(),
            ctx.athlete.activity_feedback(),
            local_date,
            calendar_window_days,
            observation_reader,
            timezone=lambda: str(ctx.athlete.profile().get().get("timezone") or "UTC"),
        )

    def artifact_refs() -> list[dict[str, Any]]:
        """The staged plan drafts, newest first, whoever staged them (MCP too)."""
        with ctx.database().reader() as db:
            return [dict(row) for row in coach_store.draft_artifact_refs(db)]

    def structured_training_state_service() -> StructuredTrainingStateService:
        return StructuredTrainingStateService(
            ctx.database(),
            plan_state,
            ctx.planning.competition(),
            ctx.planning.training_plan(),
            artifact_refs,
            ctx.sync_job_queue.service().list,
            local_date,
        )

    def structured_training_change_validator() -> (
        planning_changes.StructuredTrainingChangeValidator
    ):
        return planning_changes.StructuredTrainingChangeValidator(
            plan_state, calendar_conflict_service()
        )

    def structured_training_change_service() -> (
        planning_changes.StructuredTrainingChangeService
    ):
        return planning_changes.StructuredTrainingChangeService(
            ctx.database(),
            structured_training_change_validator(),
            planning_changes.StructuredTrainingPlanResolver(training_plans),
            ctx.planning.planned_unit(),
            ctx.planning_revision,
            ctx.planning.training_plan(),
            local_date,
            planning_changes.TRAINING_CHANGE_LIMIT,
            partial(_publish_changed, "planning"),
        )

    def structured_training_plan_replacement_service() -> (
        StructuredTrainingPlanReplacementService
    ):
        return StructuredTrainingPlanReplacementService(
            ctx.database(),
            plan_state,
            ctx.planning_revision,
            training_plans,
            ctx.key_values,
            calendar_conflict_service(),
            ctx.planning.planned_unit(),
            local_date,
            runtime_clock.utc_now,
            uuid.uuid4,
        )

    def adaptive_replan_preview_service() -> AdaptiveReplanPreviewService:
        return AdaptiveReplanPreviewService(
            ctx.database(),
            plan_adjustments,
            ctx.athlete.checkin(),
            ctx.planning.planned_unit(),
            ctx.external_calendar.reader(),
            ctx.weather.service(),
            local_date,
            runtime_clock.utc_now,
            uuid.uuid4,
            AdaptivePreviewLimits(
                calendar_window_days,
                checkin_text_limit,
                planning_adaptive.DEFAULT_ILLNESS_PAUSE_DAYS,
                planning_adaptive.WEATHER_ADAPTIVE_MAX_MINUTES,
            ),
            lambda: profile_run_caps(
                ctx.athlete.profile().get(),
                ctx.athlete.profile().first_threshold_percent(),
            ),
            overnight_reader(ctx.database(), observation_reader, local_date),
        )

    return PlanningWorkflowServices(
        calendar_conflict_service,
        workout_library_plan_service,
        local_plan_creation_service,
        daily_planning_context_service,
        structured_training_state_service,
        structured_training_change_validator,
        structured_training_change_service,
        structured_training_plan_replacement_service,
        adaptive_replan_preview_service,
    )


def build_plan_guard(ctx: AppContext) -> PlanGuardServices:
    """Plan checks and planning brief over the current local state, fresh per call."""

    def local_date() -> Any:
        return ctx.clock.now().date()

    def thresholds() -> Any:
        return read_load_thresholds(
            ctx.database(),
            ctx.canonical_read,
            local_date(),
            ctx.athlete.zones().configurations(),
            sex=str(ctx.athlete.profile().get().get("sex") or "") or None,
        )

    def planned_unit_estimator(own_output: bool = False) -> PlannedUnitEstimator:
        """The estimator; ``own_output`` only for the plan guard (#4526)."""
        return PlannedUnitEstimator(
            database_manager=ctx.database,
            observation_reader=lambda: ctx.canonical_read,
            zone_configurations=lambda: ctx.athlete.zones().configurations(),
            today=local_date,
            first_thresholds=lambda: ctx.athlete.first_thresholds().dated(),
            heart_rate_references=thresholds,
            session_records=(
                ctx.performance.stored_curve_records if own_output else None
            ),
        )

    def block_lessons() -> list[dict[str, object]]:
        """Lessons of the last 4 whole weeks for the planning brief."""
        reports = ctx.performance.training_reports()
        return reports.report.block_review(
            {}, reports.timezone(), with_curves=False
        ).get("lessons", [])

    def latest_pause() -> dict[str, Any] | None:
        return (
            ctx.planning_workflows.adaptive_replan_preview_service().latest_illness_pause()
            or (None, None)
        )[1]

    def illness_reading() -> dict[str, Any]:
        pause = latest_pause()
        until = reported_until(ctx.athlete.checkin().list(10), local_date(), pause)
        return {
            "until": until.isoformat() if until else None,
            "pause": pause,
            "synced": ctx.planning_workflows.adaptive_replan_preview_service().pause_synced(
                pause
            ),
        }

    def exercise_stats() -> dict[str, Any] | None:
        """Garmin's strength totals per exercise of the stored section (#4801)."""
        with ctx.database().reader() as db:
            rows = garmin_store.read_sections(db, [SECTION]).get(SECTION)
        return garmin_exercise_stats(rows, local_date())

    def plan_guard_service() -> PlanGuardService:
        # One estimator: the distribution and the load checks split the power
        # and pace bands at the same own LT1 (#4526).
        estimator = planned_unit_estimator(own_output=True)
        guard = PlanGuardService(
            estimate_unit=estimator,
            planned_units=lambda: ctx.planning.planned_unit().list(
                1000, future_only=True
            ),
            completed_activities=lambda: read_completed(
                ctx.database(), ctx.canonical_read, local_date()
            ),
            competitions=lambda: ctx.planning.competition().list(),
            illness=lambda: recent_illness(
                ctx.athlete.checkin().list(10), local_date(), latest_pause()
            ),
            progress=lambda: read_progress(ctx.performance.training_reports()),
            training_model=lambda: str(
                ctx.athlete.profile().get().get("training_model") or ""
            ),
            profile=lambda: ctx.athlete.profile().get(),
            today=local_date,
            thresholds=lambda: replace(
                thresholds(),
                output_share=estimator.output_share,
                lt1_share=estimator.lt1_share,
            ),
            expects_strength=lambda: strength_expected(
                str(
                    ctx.athlete.profile().get().get("training_preferences_strength")
                    or ""
                ),
                ctx.planning.competition().list(),
                local_date(),
            ),
            calendar_events=lambda: (
                ctx.external_calendar.reader().list_events_in_window(56)
            ),
            history=BriefHistory(
                lessons=lambda: read_lessons(block_lessons),
                recent_units=lambda: ctx.planning.planned_unit().list(
                    1000,
                    future_only=True,
                    since=local_date() - timedelta(days=LAST_TEST_DAYS),
                ),
                recent_completed=lambda: read_completed(
                    ctx.database(),
                    ctx.canonical_read,
                    local_date(),
                    days=LAST_TEST_DAYS,
                ),
            ),
        ).with_return_stage(
            lambda: (
                ctx.planning_workflows.adaptive_replan_preview_service().enforced_return_stage()
            )
        )
        guard.with_first_threshold_percent(
            lambda: ctx.athlete.profile().first_threshold_percent()
        )
        # Recurring or worsening complaints become non-blocking notes (#3766).
        guard.with_complaints(
            lambda: recurring_complaints(
                ctx.athlete.checkin().list(RECURRING_WINDOW_DAYS), local_date()
            )
        )
        # Units come only from the athlete's library templates (#2379).
        return (
            guard.with_templates(
                lambda: {
                    str(item["id"]): item
                    for item in ctx.planning.workout_library().list(1000)
                    if not item.get("date")
                }
            )
            .with_infection_hint(
                infection_hint_reader(
                    ctx.database(),
                    ctx.key_values,
                    lambda: ctx.canonical_read,
                    local_date,
                )
            )
            .with_garmin_exercise_stats(exercise_stats)
        )

    return PlanGuardServices(
        plan_guard_service, planned_unit_estimator, illness_reading
    )
