"""Build the public read projections and the HTTP API the routes serve."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from functools import partial
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from backend.athlete.body_records import read_current_body
from backend.backup.database import MAX_BACKUP_BYTES
from backend.calendar import local as calendar_local
from backend.canonical.records import Observation
from backend.canonical.vocabulary import ProviderId
from backend.coach import attachments as coach_attachments
from backend.coach import streams as coach_streams
from backend.coach.mcp_credentials import McpCredentialStore
from backend.coach.mcp_packs import McpContextPacks, read_briefing
from backend.coach.mcp_snapshots import McpSnapshotStore
from backend.coach.mcp_surface import McpCoachSurface
from backend.coach.turn_undo import CoachTurnUndoService
from backend.diagnostics.readiness_probe import ReadinessProbeService
from backend.errors import (
    COACH_OFF_ERROR,
    INTERNAL_SERVER_ERROR,
    AppError,
    coach_off_error,
)
from backend.http_api.activity_route_post import ActivityRoutePostRoutes
from backend.http_api.adaptive_replan_post import AdaptiveReplanPostRoutes
from backend.http_api.analysis import AnalysisRoutes
from backend.http_api.athlete_get import AthleteGetRoutes
from backend.http_api.athlete_put import AthletePutRoutes
from backend.http_api.auth_post import AuthPostRoutes
from backend.http_api.bootstrap_state import (
    PublicBootstrapDependencies,
    PublicBootstrapService,
)
from backend.http_api.calendar_decision_post import CalendarDecisionPostRoutes
from backend.http_api.chat_cancel_post import ChatCancelPostRoutes
from backend.http_api.chat_page import ChatHistoryPageService
from backend.http_api.chat_post import ChatPostRoutes
from backend.http_api.chat_stream import CoachChatStreamTransport
from backend.http_api.coach_actions_post import CoachActionsPostRoutes
from backend.http_api.coach_get import CoachGetRoutes
from backend.http_api.competition_conflict_post import CompetitionConflictPostRoutes
from backend.http_api.credentials_put import CredentialsPutRoutes
from backend.http_api.diagnostics_delete_post import DiagnosticsDeletePostRoutes
from backend.http_api.diagnostics_get import DiagnosticsGetRoutes
from backend.http_api.equipment_post import EquipmentPostRoutes
from backend.http_api.export_streams import ExportStreamTransport
from backend.http_api.feedback_post import FeedbackPostRoutes
from backend.http_api.first_threshold_post import FirstThresholdPostRoutes
from backend.http_api.garmin_post import GarminOwnWorkoutRoutes, GarminPostRoutes
from backend.http_api.handler import (
    HttpRequestHandlerDependencies,
    create_request_handler,
)
from backend.http_api.history_get import HistoryGetRoutes
from backend.http_api.history_undo_post import HistoryUndoPostRoutes
from backend.http_api.idempotency import IdempotencyStore
from backend.http_api.library_page import LibraryPageService
from backend.http_api.library_post import LibraryPostRoutes
from backend.http_api.mcp import McpRoutes, default_gateways
from backend.http_api.metric_export_post import MetricExportPostRoutes
from backend.http_api.nutrition import (
    NutritionGetRoutes,
    NutritionPostRoutes,
    NutritionPutRoutes,
)
from backend.http_api.planned_unit_focus_post import PlannedUnitFocusPostRoutes
from backend.http_api.planning_get import PlanningGetRoutes
from backend.http_api.privacy_delete_post import PrivacyDeletePostRoutes
from backend.http_api.privacy_get import PrivacyGetRoutes
from backend.http_api.privacy_restore_post import PrivacyRestorePostRoutes
from backend.http_api.provider_connections import (
    ProviderConnectionGetRoutes,
    ProviderConnectionPostRoutes,
)
from backend.http_api.public_get import PublicGetRoutes
from backend.http_api.public_performance import (
    PublicFeedbackStateService,
    PublicPerformanceStateService,
)
from backend.http_api.public_plan import PublicPlanDependencies, PublicPlanStateService
from backend.http_api.public_weather import PublicWeatherStateService
from backend.http_api.push import PushRoutes
from backend.http_api.readiness import ReadinessService
from backend.http_api.response_transport import HttpResponseTransport
from backend.http_api.route_table import RouteTable, guard_routes
from backend.http_api.second_threshold_post import SecondThresholdPostRoutes
from backend.http_api.settings_put import SettingsPutRoutes
from backend.http_api.state_events_get import StateEventsGetRoutes
from backend.http_api.state_events_transport import StateEventTransport
from backend.http_api.state_versions import StateVersionService
from backend.http_api.static_assets import StaticAssetService
from backend.http_api.sync_commands import (
    PROVIDER_NOT_CONFIGURED_MESSAGES,
    SyncCommandEndpoint,
)
from backend.http_api.sync_commands_post import SyncCommandPostRoute
from backend.http_api.sync_get import SyncGetRoutes
from backend.http_api.threshold_estimates_get import ThresholdEstimatesGetRoutes
from backend.http_api.training_plan_post import TrainingPlanPostRoutes
from backend.http_api.wahoo import WahooGetRoutes, WahooPostRoutes
from backend.nutrition.macro_context import body_weight, macro_context
from backend.performance import step_test
from backend.performance.briefing import BriefingSources
from backend.performance.canonical_current import read_zone_thresholds
from backend.performance.canonical_inputs import (
    CanonicalPerformanceSource,
    resolve_reader,
)
from backend.performance.infection_hint import infection_hint_reader
from backend.performance.season_inputs import SeasonSource
from backend.performance.wiring import threshold_estimates_reader
from backend.planning import season as planning_season
from backend.planning.adaptive_replan_action import AdaptiveReplanActionService
from backend.planning.changes import TRAINING_CHANGE_LIMIT
from backend.planning.compact_activities import ActivitySummarySource
from backend.planning.planned_unit_edit_service import PlannedUnitEditService
from backend.planning.race_plan import read_race_plan
from backend.planning.race_results import with_race_results
from backend.planning.training_plan_artifact_service import TrainingPlanArtifactService
from backend.runtime import clock as runtime_clock
from backend.runtime import events as runtime_events
from backend.runtime import maintenance as runtime_maintenance
from backend.sync import intervals_state
from backend.sync.adaptive import AdaptivePreviewFollowupService
from backend.sync.analysis_refresh import AnalysisRefreshService
from backend.sync.authority import competition_push_manifest
from backend.sync.library import workout_library_sync_running
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
from backend.sync.status import SyncPublicStateService
from backend.weather.recommendations import PLANNED_WORKOUT_LABEL


@dataclass(frozen=True)
class PublicStateServices:
    bootstrap_service: Callable[[], PublicBootstrapService]
    plan_state_service: Callable[[], PublicPlanStateService]
    weather_state_service: Callable[[], PublicWeatherStateService]
    performance_state_service: Callable[[], PublicPerformanceStateService]
    feedback_state_service: Callable[[], PublicFeedbackStateService]
    sync_public_state_service: Callable[[], SyncPublicStateService]
    canonical_performance_source: Callable[[], CanonicalPerformanceSource]
    season_source: Callable[[], SeasonSource]


def build_public_state(
    # The application context (backend.app.context.AppContext). This layer may
    # not import backend.app, so the parameter stays untyped here.
    ctx: Any,
    *,
    key_value_service: Callable[[], Any],
    provider_credentials: Callable[[], Any],
    provider_resync: Callable[[], Any],
    running_probes: Mapping[str, Callable[[], bool]],
    sync_period_defaults: Callable[[], Any],
    all_sync_days: int,
    external_calendar_window_days: Callable[[], int],
) -> PublicStateServices:
    """Public read projections, each service fresh per call over the context.

    Owners are read from the context when a service is built, so owners the
    context receives later (the canonical read, the performance reports) are found.
    """

    def canonical_performance_source() -> CanonicalPerformanceSource:
        return CanonicalPerformanceSource(
            ctx.database,
            lambda: ctx.canonical_read,
            serving=lambda: ctx.canonical_read,
            activity_summaries=lambda: ctx.canonical_read,
            coverage=lambda: ctx.canonical_read,
            current_body=lambda reader, db, day: read_current_body(
                reader, db, day, ctx.athlete.skinfolds().measurements_on
            ),
        )

    def plan_zone_thresholds(db: Any) -> tuple[Observation, ...]:
        """The plan-zone thresholds inside the plan's read."""
        return read_zone_thresholds(
            resolve_reader(ctx.canonical_read, db),
            db,
            as_of=ctx.clock.now().date(),
        )

    def state_version_service() -> StateVersionService:
        return StateVersionService(
            ctx.database(), key_value_service(), ctx.athlete.profile()
        )

    def body_push_state() -> dict[str, Any]:
        """The running and pending Garmin body and Wahoo weight pushes (#4267)."""
        from backend.sync.garmin_body_push import push_state as garmin_push_state
        from backend.sync.wahoo_weight_push import push_state as wahoo_push_state

        with ctx.database().reader() as db:
            return {
                ProviderId.GARMIN.value: garmin_push_state(db, ctx.clock.now().date()),
                ProviderId.WAHOO.value: wahoo_push_state(db),
            }

    def sync_public_state_service() -> SyncPublicStateService:
        return SyncPublicStateService(
            ctx.config(),
            ctx.database(),
            ctx.key_values,
            ctx.provider_sync.freshness_service(),
            ctx.athlete.profile(),
            ctx.garmin.sync_state_service(),
            ctx.maintenance,
            ctx.sync_job_queue.service(),
            state_version_service(),
            running_probes=running_probes,
            body_push=body_push_state,
        )

    def performance_state_service() -> PublicPerformanceStateService:
        garmin = ctx.garmin
        athlete = ctx.athlete
        return PublicPerformanceStateService(
            garmin.payload_service(),
            athlete.profile(),
            garmin.projection_service(),
            lambda: ctx.clock.now().date(),
            canonical_performance_source(),
            session_feedback=partial(
                athlete.activity_feedback().for_activity_ids, sessions_only=True
            ),
            now=ctx.clock.now,
            lt1_session_records=lambda days: ctx.performance.curve_records(days),
            chest_strap_max_hr=ctx.performance.chest_strap_max_hr,
            lt1_history_records=ctx.performance.all_time_records,
            first_thresholds=lambda: athlete.first_thresholds().dated(),
        )

    def bootstrap_service() -> PublicBootstrapService:
        planning = ctx.planning
        athlete = ctx.athlete
        calendar = ctx.external_calendar
        garmin = ctx.garmin
        return PublicBootstrapService(
            PublicBootstrapDependencies(
                database_manager=ctx.database,
                config=ctx.config(),
                app_name=ctx.app_name,
                app_version=ctx.app_version,
                key_values=key_value_service(),
                sync_state_repository=ctx.sync_persistence.state_repository,
                planned_unit_service=planning.planned_unit,
                competition_service=planning.competition,
                external_calendar_reader=calendar.reader,
                profile_service=athlete.profile,
                provider_freshness_service=ctx.provider_sync.freshness_service,
                garmin_sync_state_service=garmin.sync_state_service,
                garmin_sync_service=garmin.sync_service,
                sync_job_queue_service=ctx.sync_job_queue.service,
                state_version_service=state_version_service,
                coach_message_service=ctx.coach_conversation.message_service,
                local_calendar_events=calendar_local.local_calendar_events,
                planning_state=planning_season.planning_state,
                adaptive_replan_preview_service=ctx.planning_workflows.adaptive_replan_preview_service,
                external_calendar_sync_service=calendar.sync_service,
                external_calendar_window_days=external_calendar_window_days(),
                garmin_projection_service=garmin.projection_service,
                diagnostic_capture=ctx.diagnostic_capture,
                intervals_public_state=intervals_state.public_state,
                workout_library_sync_running=workout_library_sync_running,
                workout_library_sync_state_service=ctx.workout_library_sync.sync_state_service,
                full_provider_resync_service=provider_resync().full_resync_service,
                sync_public_state_service=sync_public_state_service,
                sync_period_defaults=sync_period_defaults(),
                all_sync_days=all_sync_days,
                settings=ctx.settings,
                local_date=lambda: ctx.clock.now().date(),
                morning_checkin_state_service=ctx.coach_local.morning_checkin_state_service,
                coach_quick_actions_service=ctx.coach_local.quick_actions_service,
                provider_state_service=ctx.provider_state,
                provider_credentials=provider_credentials,
                threshold_warnings=lambda: athlete.zones().threshold_warnings(),
            )
        )

    def plan_state_service() -> PublicPlanStateService:
        planning = ctx.planning
        athlete = ctx.athlete
        calendar = ctx.external_calendar
        workflows = ctx.planning_workflows
        return PublicPlanStateService(
            PublicPlanDependencies(
                planned_units=planning.planned_unit(),
                activity_feedback=athlete.activity_feedback(),
                weather=ctx.weather.service(),
                adaptive_followup=AdaptivePreviewFollowupService(
                    workflows.adaptive_replan_preview_service(), ctx.logger
                ),
                database_manager_factory=ctx.database,
                key_values=ctx.key_values,
                training_plans=planning.training_plan(),
                external_calendar=calendar.reader(),
                external_calendar_sync=calendar.sync_service(),
                daily_context=workflows.daily_planning_context_service(),
                checkins=athlete.checkin(),
                competitions=planning.competition(),
                adaptive_preview=workflows.adaptive_replan_preview_service(),
                coach_quick_actions=ctx.coach_local.quick_actions_service(),
                today=lambda: ctx.clock.now().date(),
                external_calendar_configured=bool(ctx.config().calendar_ical_url),
                external_calendar_window_days=external_calendar_window_days(),
                default_workout_name=PLANNED_WORKOUT_LABEL,
                activity_rows=ActivitySummarySource(
                    ctx.database, lambda: ctx.canonical_read
                ),
                zone_configurations=athlete.zones().configurations,
                sport_thresholds=plan_zone_thresholds,
                first_thresholds=lambda db: athlete.first_thresholds().dated(db),
                template_names=lambda: {
                    str(item["id"]): str(item.get("name") or "")
                    for item in planning.workout_library().list(
                        1000, include_archived=True
                    )
                },
                step_test_templates=lambda: step_test.template_ids(
                    planning.workout_library().list(1000, include_archived=True)
                ),
            )
        )

    return PublicStateServices(
        bootstrap_service=bootstrap_service,
        plan_state_service=plan_state_service,
        weather_state_service=lambda: PublicWeatherStateService(ctx.weather.service()),
        performance_state_service=performance_state_service,
        feedback_state_service=lambda: PublicFeedbackStateService(
            ctx.athlete.checkin(), ctx.athlete.activity_feedback()
        ),
        sync_public_state_service=sync_public_state_service,
        canonical_performance_source=canonical_performance_source,
        season_source=lambda: SeasonSource(
            ctx.database, lambda: ctx.canonical_read, lambda: ctx.canonical_read
        ),
    )


@dataclass(frozen=True)
class HttpApi:
    """The route table, the shared response transport and the lazy services."""

    route_table: RouteTable
    response_transport: HttpResponseTransport
    public_get_routes: PublicGetRoutes
    planning_get_routes: PlanningGetRoutes
    analysis_routes: AnalysisRoutes
    history_undo_post_routes: HistoryUndoPostRoutes
    chat_stream_transport: CoachChatStreamTransport
    sync_command_post_route: SyncCommandPostRoute
    readiness_service: Callable[[], ReadinessService]
    export_stream_transport: Callable[[], ExportStreamTransport]
    library_page_service: Callable[[], LibraryPageService]
    chat_history_page_service: Callable[[], ChatHistoryPageService]
    sync_command_endpoint: Callable[[], SyncCommandEndpoint]
    request_handler_class: Callable[[], type[BaseHTTPRequestHandler]]


def _local_today(ctx: Any) -> Any:
    return ctx.clock.now().date()


def _race_plan_read(ctx: Any) -> Callable[[str], dict[str, Any] | None]:
    """The race plan of a competition, with its stored race-day weather."""
    return partial(
        read_race_plan,
        ctx.planning.competition,
        partial(body_weight, ctx.public_state.performance_state_service),
        lambda competition: ctx.weather.competition_weather().for_competition(
            competition
        ),
    )


def briefing_sources(ctx: Any) -> BriefingSources:
    """The owners' reads behind the briefing of what needs attention (#4585)."""

    def week_plan() -> dict[str, Any]:
        reports = ctx.performance.training_reports()
        return reports.report.week_review("current", reports.timezone())["plan"]

    return BriefingSources(
        unrated_sessions=lambda day: (
            ctx.activity_reads.activity_read().unrated_sessions(day)
        ),
        week_plan=week_plan,
        threshold_offers=lambda: ctx.athlete.second_threshold(
            ctx.performance.curve_records
        ).offers(),
        threshold_warnings=lambda: ctx.athlete.zones().threshold_warnings(),
        infection_hint=lambda: infection_hint_reader(
            ctx.database(),
            ctx.key_values,
            lambda: ctx.canonical_read,
            lambda: _local_today(ctx),
        )(),
        sync_jobs=lambda: ctx.sync_job_queue.service().list(),
        planned_units=lambda: ctx.planning.planned_unit().list(
            TRAINING_CHANGE_LIMIT, future_only=True, push_state=True
        ),
        equipment=lambda: ctx.athlete.equipment().read(),
        recorded=ctx.briefing_counts.record,
    )


def _race_results_read(
    ctx: Any,
) -> Callable[[list[dict[str, Any]]], list[dict[str, Any]]]:
    """Each past competition with the result of its linked session."""
    return lambda competitions: with_race_results(
        competitions,
        _local_today(ctx),
        ctx.activity_reads.activity_read().summaries_on_days,
    )


def _step_test(ctx: Any, activity_id: str) -> Any:
    """The run step test result of one session (#3833), for an adoption."""
    return ctx.activity_reads.activity_read().step_test_for(
        activity_id, _local_today(ctx)
    )


def _session_rpe_load(ctx: Any, activity_id: str) -> Any:
    return ctx.activity_reads.activity_read().session_rpe_load(
        activity_id, _local_today(ctx)
    )


def _readiness_service(ctx: Any) -> ReadinessService:
    return ReadinessService(
        ctx.database,
        ctx.data_dir(),
        runtime_maintenance.MAINTENANCE_GATE,
        ReadinessProbeService(),
    )


def _export_stream_transport(ctx: Any) -> ExportStreamTransport:
    return ExportStreamTransport(
        ctx.backup.backup_service, ctx.privacy.archive_export_service
    )


def _library_page_service(ctx: Any) -> LibraryPageService:
    wahoo = ctx.wahoo.library_state
    return LibraryPageService(
        ctx.database(),
        ctx.planning.workout_library(),
        wahoo_states=lambda rows: wahoo().states(rows),
    )


def _chat_history_page_service(ctx: Any, maximum: int) -> ChatHistoryPageService:
    return ChatHistoryPageService(
        ctx.coach_conversation.history_service(),
        ctx.coach_proposals.read_service(),
        maximum=maximum,
    )


def _sync_command_endpoint(
    ctx: Any,
    provider_configured: Mapping[str, Callable[[], bool]],
    period_defaults: Any,
    all_sync_days: int,
) -> SyncCommandEndpoint:
    return SyncCommandEndpoint(
        ctx.sync_job_queue.service(),
        ctx.sync_persistence.state_repository(),
        ctx.provider_resync.full_resync_service(),
        ctx.ids,
        period_defaults,
        all_sync_days,
        provider_configured=lambda provider_id: provider_configured[provider_id](),
        competition_manifest=lambda: _competition_manifest(ctx),
    )


def _garmin_refresh(ctx: Any) -> dict[str, Any]:
    """Queue the Garmin refresh that runs the own-workout check or clean-up."""
    garmin = ProviderId.GARMIN.value
    if not ctx.garmin.sync_service().configured():
        raise AppError(
            409, PROVIDER_NOT_CONFIGURED_MESSAGES[garmin], reason="not_configured"
        )
    return ctx.sync_job_queue.service().enqueue(
        garmin, "refresh", {"reason": "manual"}, requested_by="user"
    )


def _competition_manifest(ctx: Any) -> list[dict[str, str]]:
    with ctx.database().reader() as db:
        return competition_push_manifest(db)


def _coach_routes(
    ctx: Any,
    chat_history_page_service: Callable[[], ChatHistoryPageService],
    response_timeout_seconds: int,
) -> tuple[Any, ...]:
    """Coach chat and proposal routes."""
    receipts = ctx.coach_turns.command_receipt_service
    submissions = ctx.coach_background_jobs.job_submission_service
    max_request_bytes = coach_attachments.MAX_REQUEST_BYTES
    return (
        CoachGetRoutes(chat_history_page_service, receipts, submissions),
        ChatPostRoutes(
            lambda: ctx.coach_conversation.reset_service(), max_request_bytes
        ),
        CoachChatStreamTransport(
            coach_streams.CHAT_STREAM_REGISTRY,
            submissions,
            receipts,
            ctx.redactor.redact_text,
            ctx.logger,
            max_request_bytes=max_request_bytes,
            response_timeout_seconds=response_timeout_seconds,
            maintenance_pending=lambda: bool(ctx.maintenance.state()["active"]),
        ),
        CoachActionsPostRoutes(
            ctx.coach_proposals.confirmation_service,
            ctx.coach_proposals.execution_service,
        ),
        ChatCancelPostRoutes(ctx.coach_background_jobs.cancellation_service),
    )


def _read_routes(
    ctx: Any,
    session_auth_service: Callable[[], Any],
    readiness_service: Callable[[], ReadinessService],
    library_page_service: Callable[[], LibraryPageService],
    all_sync_days: int,
) -> tuple[Any, ...]:
    """Routes that only read: public state, planning, athlete, sync, diagnostics."""
    public = ctx.public_state
    athlete = ctx.athlete
    activity_read = ctx.activity_reads.activity_read
    return (
        PublicGetRoutes(
            ctx.maintenance,
            readiness_service,
            session_auth_service,
            public.bootstrap_service,
        ),
        PlanningGetRoutes(
            public.plan_state_service,
            public.weather_state_service,
            library_page_service,
            ctx.planning.planned_unit,
            ctx.planning_workflows.workout_library_plan_service,
            ctx.plan_guard.plan_guard_service,
            lambda: read_briefing(
                ctx.coach_read_tools.read_service(),
                briefing_sources(ctx),
                _local_today(ctx),
            ),
        ),
        SyncGetRoutes(
            ctx.sync_job_queue.service,
            public.sync_public_state_service,
            activity_read,
            lambda: _local_today(ctx),
            all_sync_days,
            athlete.session_corrections,
            ctx.provider_resync.full_resync_service,
            dict(DEFAULT_PROVIDER_REGISTRY.full_resync_routes()),
            lambda: ctx.coach_read_tools.activity_read_service(),
        ),
        StateEventsGetRoutes(
            session_auth_service,
            StateEventTransport(runtime_events.STATE_EVENT_BUFFER),
        ),
        AthleteGetRoutes(
            public.performance_state_service,
            athlete.profile,
            ctx.planning.competition,
            public.feedback_state_service,
            ctx.coach_context.preview_service,
            ctx.settings,
            athlete.zones,
            race_results=_race_results_read(ctx),
            first_threshold_service=athlete.first_threshold,
            second_threshold_service=lambda: athlete.second_threshold(
                ctx.performance.curve_records
            ),
            skinfold_service=athlete.skinfolds,
            energy_view=ctx.nutrition.energy_view,
            race_plan=_race_plan_read(ctx),
        ),
        ThresholdEstimatesGetRoutes(threshold_estimates_reader(ctx)),
        HistoryGetRoutes(ctx.history.change_history_service),
        DiagnosticsGetRoutes(
            ctx.diagnostics.recent_log_entries_service,
            ctx.diagnostics.report_service,
        ),
        AnalysisRoutes(
            ctx.performance.training_reports,
            lambda: AnalysisRefreshService(
                ctx.garmin.targeted_refresh_service,
                lambda: _local_today(ctx),
                ctx.wahoo.sync_service,
            ),
            lambda days: public.performance_state_service().trend_history(days),
        ),
    )


def _unit_edit_service(ctx: Any) -> Callable[[], PlannedUnitEditService]:
    """The athlete's unit edits, library scheduling and plan replacement over the Coach's use cases and plan checks."""
    return lambda: PlannedUnitEditService(
        ctx.database(),
        ctx.planning_workflows.structured_training_change_service,
        ctx.planning.workout_library,
        ctx.plan_guard.plan_guard_service,
        ctx.planning_workflows.workout_library_plan_service,
        ctx.planning_workflows.structured_training_plan_replacement_service,
        ctx.planning.training_plan,
    )


def _athlete_write_routes(
    ctx: Any, session_auth_service: Callable[[], Any]
) -> tuple[Any, ...]:
    """Session and CSRF routes that change settings, the profile and records."""
    athlete = ctx.athlete
    history_undo = ctx.history.undo_service
    rpe_load = partial(_session_rpe_load, ctx)

    def body_changed(day: date) -> str:
        """Mirror an entered body day to Garmin Connect (#3403)."""
        return str(ctx.garmin.body_push_service().push(day))

    def weight_changed(day: date) -> dict[str, str]:
        """Also set the Wahoo profile weight, in the background (#3559); the
        receipt names both outcomes (#4267)."""
        wahoo = ctx.wahoo.weight_push_service().start()
        return {"remote": body_changed(day), "remote_wahoo": wahoo}

    return (
        SettingsPutRoutes(ctx.settings),
        AthletePutRoutes(
            athlete.profile,
            ctx.database,
            athlete.zones,
            skinfold_service=lambda: athlete.skinfolds(body_changed),
            weight_service=lambda: athlete.weight_entries(weight_changed),
            body_fat_service=lambda: athlete.body_fat_entries(body_changed),
            competition_service=ctx.planning.competition,
            threshold_change=athlete.threshold_change,
        ),
        AuthPostRoutes(session_auth_service, ctx.maintenance),
        FeedbackPostRoutes(
            athlete.activity_feedback,
            rpe_load,
            athlete.session_corrections,
            athlete.checkin,
        ),
        HistoryUndoPostRoutes(
            history_undo,
            CoachTurnUndoService(
                ctx.database, history_undo, snapshots=McpSnapshotStore(ctx.key_values)
            ),
            rpe_load,
        ),
        PlannedUnitFocusPostRoutes(
            ctx.planning.planned_unit,
            ctx.database,
            ctx.planning_workflows.structured_training_change_service,
            _unit_edit_service(ctx),
        ),
        LibraryPostRoutes(ctx.planning.workout_library, _unit_edit_service(ctx)),
        TrainingPlanPostRoutes(
            ctx.planning.training_plan,
            _unit_edit_service(ctx),
            lambda: TrainingPlanArtifactService(
                ctx.database(),
                ctx.planning_workflows.local_plan_creation_service(),
                lambda: _local_today(ctx),
                runtime_clock.utc_now,
                uuid.uuid4,
                ctx.plan_guard.plan_guard_service,
            ),
        ),
        CompetitionConflictPostRoutes(lambda: ctx.sync_commands.conflicts()),
        AdaptiveReplanPostRoutes(
            lambda: AdaptiveReplanActionService(
                ctx.database(),
                ctx.planning_workflows.adaptive_replan_preview_service,
                ctx.sync_commands.illness_pause,
                ctx.plan_guard.plan_guard_service,
            ),
            ctx.planning_workflows.adaptive_replan_preview_service,
        ),
        CredentialsPutRoutes(
            ctx.provider_credential_service,
            session_auth_service,
            model_credentials=lambda: ctx.config().in_app_coach,
        ),
        EquipmentPostRoutes(athlete.equipment),
        FirstThresholdPostRoutes(
            athlete.first_threshold,
            step_test=lambda activity_id: _step_test(ctx, activity_id),
        ),
        SecondThresholdPostRoutes(
            lambda: athlete.second_threshold(ctx.performance.curve_records),
            step_test=lambda activity_id: _step_test(ctx, activity_id),
        ),
        ActivityRoutePostRoutes(lambda: ctx.activity_routes),
        CalendarDecisionPostRoutes(lambda: ctx.external_calendar.decisions()),
    )


def _domain_routes(
    ctx: Any,
    session_auth_service: Callable[[], Any],
    export_stream_transport: Callable[[], ExportStreamTransport],
    sync_command_endpoint: Callable[[], SyncCommandEndpoint],
) -> tuple[Any, ...]:
    """Privacy, nutrition, sync command and provider connection routes."""
    nutrition = ctx.nutrition
    public = ctx.public_state
    privacy_delete = ctx.privacy.delete_service
    wahoo_connection = ctx.wahoo_connection.service
    return (
        PrivacyGetRoutes(export_stream_transport, privacy_delete),
        NutritionGetRoutes(
            nutrition.diary_service,
            nutrition.meal_library_service,
            ctx.clock.now,
            partial(
                macro_context,
                public.performance_state_service,
                public.plan_state_service,
            ),
            nutrition.session_fuelling,
            lambda: ctx.athlete_profile.get().get("energy_goal", ""),
        ),
        NutritionPutRoutes(nutrition.meal_library_service),
        PrivacyRestorePostRoutes(
            session_auth_service, ctx.backup.restore_service, MAX_BACKUP_BYTES
        ),
        NutritionPostRoutes(
            nutrition.diary_service,
            nutrition.meal_library_service,
            ctx.garmin.targeted_refresh_service,
            ctx.clock.now,
            nutrition.product_refresh,
            nutrition.product_cleanup,
        ),
        SyncCommandPostRoute(sync_command_endpoint),
        PrivacyDeletePostRoutes(privacy_delete),
        DiagnosticsDeletePostRoutes(
            ctx.diagnostics.recent_log_entries_service,
            ctx.diagnostics.report_service,
        ),
        WahooGetRoutes(wahoo_connection, ctx.maintenance),
        WahooPostRoutes(wahoo_connection),
        ProviderConnectionGetRoutes(lambda: ctx.provider_connection_checks),
        ProviderConnectionPostRoutes(lambda: ctx.provider_connection_checks),
        MetricExportPostRoutes(lambda: ctx.metric_export),
        GarminPostRoutes(lambda: ctx.garmin_login),
        GarminOwnWorkoutRoutes(
            lambda: ctx.garmin.own_cleanup(),
            lambda: _garmin_refresh(ctx),
            lambda: bool(ctx.garmin.sync_service().configured()),
        ),
        PushRoutes(lambda: ctx.push),
    )


def _mcp_routes(ctx: Any, session_auth_service: Callable[[], Any]) -> McpRoutes:
    """The MCP endpoint over the Coach's own read tools (#4389)."""
    credentials = McpCredentialStore(
        ctx.database, ctx.key_values, lambda: ctx.config().app_password
    )
    surface = McpCoachSurface(
        lambda: ctx.coach_dialogue_tools,
        lambda: ctx.coach_read_tools.read_service(),
        lambda: ctx.coach_tool_rounds.mcp_writes(),
        lambda: McpContextPacks(
            lambda: ctx.coach_read_tools.read_service(),
            lambda: _local_today(ctx),
            _race_plan_read(ctx),
            _race_results_read(ctx),
            briefing_sources(ctx),
        ),
    )
    return McpRoutes(
        ctx.config,
        session_auth_service,
        credentials,
        surface,
        runtime_maintenance.MAINTENANCE_GATE,
        ctx.logger,
        ctx.app_version,
        default_gateways(),
        ctx.heavy_read_gate.held,
        ctx.coach_tool_rounds.mcp_writes,
        ctx.mcp_usage,
        push=lambda: ctx.push,
    )


# The routes of the in-app Coach and its model settings: 409 while it is off (#4404).
COACH_ONLY_PATHS = frozenset(
    {
        "/api/chat/history",
        "/api/chat/receipt",
        "/api/chat/status",
        "/api/chat/reset",
        "/api/chat/cancel",
        "/api/chat/stream",
        "/api/coach/actions/confirm",
        "/api/coach/actions/cancel",
        "/api/coach/actions/execute",
        "/api/context-preview",
        "/api/settings/model",
        "/api/settings/service-tier",
        "/api/settings/thinking-level",
        "/api/settings/automatic-turns",
    }
)


def _require_in_app_coach(ctx: Any) -> None:
    if not ctx.config().in_app_coach:
        raise coach_off_error()


def build_http_api(
    # The application context (backend.app.context.AppContext). This layer may
    # not import backend.app, so the parameter stays untyped here.
    ctx: Any,
    *,
    session_auth_service: Callable[[], Any],
    max_body_bytes: int,
    public_dir: Path,
    chat_page_max: int,
    response_timeout_seconds: int,
    sync_period_defaults: Any,
    all_sync_days: int,
    provider_configured: Mapping[str, Callable[[], bool]],
) -> HttpApi:
    """The HTTP routes and the request handler class over the context.

    The routes take most owners from the context while they are built, so every
    owner they use must be on the context before this call; the page, export,
    readiness and sync services read theirs on each use. The handler class is
    built fresh on every call from the live version, logger and maintenance gate.
    """
    readiness_service = partial(_readiness_service, ctx)
    export_stream_transport = partial(_export_stream_transport, ctx)
    library_page_service = partial(_library_page_service, ctx)
    chat_history_page_service = partial(_chat_history_page_service, ctx, chat_page_max)
    sync_command_endpoint = partial(
        _sync_command_endpoint,
        ctx,
        provider_configured,
        sync_period_defaults,
        all_sync_days,
    )
    (
        coach_get,
        chat_post,
        chat_stream_transport,
        coach_actions_post,
        chat_cancel_post,
    ) = _coach_routes(ctx, chat_history_page_service, response_timeout_seconds)
    (
        public_get,
        planning_get,
        sync_get,
        state_events_get,
        athlete_get,
        threshold_estimates_get,
        history_get,
        diagnostics_get,
        analysis,
    ) = _read_routes(
        ctx,
        session_auth_service,
        readiness_service,
        library_page_service,
        all_sync_days,
    )
    (
        settings_put,
        athlete_put,
        auth_post,
        feedback_post,
        history_undo_post,
        planned_unit_focus_post,
        library_post,
        training_plan_post,
        adaptive_replan_post,
        competition_conflict_post,
        credentials_put,
        equipment_post,
        first_threshold_post,
        second_threshold_post,
        activity_route_post,
        calendar_decision_post,
    ) = _athlete_write_routes(ctx, session_auth_service)
    (
        privacy_get,
        nutrition_get,
        nutrition_put,
        privacy_restore_post,
        nutrition_post,
        sync_command_post,
        privacy_delete_post,
        diagnostics_delete_post,
        wahoo_get,
        wahoo_post,
        provider_connection_get,
        provider_connection_post,
        metric_export_post,
        garmin_post,
        garmin_own_workouts,
        push_routes,
    ) = _domain_routes(
        ctx, session_auth_service, export_stream_transport, sync_command_endpoint
    )
    mcp_routes = _mcp_routes(ctx, session_auth_service)
    route_table = RouteTable(
        guard_routes(
            (
                route
                for owner in (
                    mcp_routes,
                    public_get,
                    planning_get,
                    sync_get,
                    state_events_get,
                    coach_get,
                    athlete_get,
                    threshold_estimates_get,
                    history_get,
                    diagnostics_get,
                    privacy_get,
                    nutrition_get,
                    analysis,
                    settings_put,
                    athlete_put,
                    nutrition_put,
                    auth_post,
                    privacy_restore_post,
                    chat_cancel_post,
                    coach_actions_post,
                    chat_post,
                    feedback_post,
                    chat_stream_transport,
                    sync_command_post,
                    history_undo_post,
                    privacy_delete_post,
                    diagnostics_delete_post,
                    nutrition_post,
                    planned_unit_focus_post,
                    library_post,
                    training_plan_post,
                    adaptive_replan_post,
                    competition_conflict_post,
                    credentials_put,
                    wahoo_get,
                    wahoo_post,
                    provider_connection_get,
                    provider_connection_post,
                    equipment_post,
                    metric_export_post,
                    garmin_post,
                    garmin_own_workouts,
                    push_routes,
                    first_threshold_post,
                    second_threshold_post,
                    activity_route_post,
                    calendar_decision_post,
                )
                for route in owner.routes()
            ),
            COACH_ONLY_PATHS,
            partial(_require_in_app_coach, ctx),
            f'409 "{COACH_OFF_ERROR}" (`coach_off`) while `IN_APP_COACH` is not on.',
        )
    )
    response_transport = HttpResponseTransport()
    idempotency = IdempotencyStore(ctx.database, ctx.key_values)

    def request_handler_class() -> type[BaseHTTPRequestHandler]:
        return create_request_handler(
            HttpRequestHandlerDependencies(
                app_version=ctx.app_version,
                logger=ctx.logger,
                session_auth_service=session_auth_service,
                route_table=route_table,
                response_transport=response_transport,
                maintenance_gate=runtime_maintenance.MAINTENANCE_GATE,
                redact_text=ctx.redactor.redact_text,
                internal_server_error=INTERNAL_SERVER_ERROR,
                max_body_bytes=max_body_bytes,
                static_asset_service=StaticAssetService(public_dir),
                route_timings=ctx.route_timings,
                heavy_read_gate=ctx.heavy_read_gate,
                idempotency=idempotency,
            )
        )

    return HttpApi(
        route_table=route_table,
        response_transport=response_transport,
        public_get_routes=public_get,
        planning_get_routes=planning_get,
        analysis_routes=analysis,
        history_undo_post_routes=history_undo_post,
        chat_stream_transport=chat_stream_transport,
        sync_command_post_route=sync_command_post,
        readiness_service=readiness_service,
        export_stream_transport=export_stream_transport,
        library_page_service=library_page_service,
        chat_history_page_service=chat_history_page_service,
        sync_command_endpoint=sync_command_endpoint,
        request_handler_class=request_handler_class,
    )
