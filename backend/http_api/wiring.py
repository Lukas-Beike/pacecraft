"""Build the public read projections and the HTTP API the routes serve."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from functools import partial
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from backend.athlete.profile import MEAL_DRAFTS_OFF_FACT, meal_drafts_on
from backend.backup.database import MAX_BACKUP_BYTES
from backend.canonical.vocabulary import ProviderId
from backend.coach.mcp_credentials import McpCredentialStore
from backend.coach.mcp_packs import McpContextPacks
from backend.coach.mcp_snapshots import McpSnapshotStore
from backend.coach.mcp_surface import McpCoachSurface
from backend.coach.turn_undo import CoachTurnUndoService
from backend.diagnostics.readiness_probe import ReadinessProbeService
from backend.errors import INTERNAL_SERVER_ERROR
from backend.http_api.athlete_get import AthleteGetRoutes
from backend.http_api.athlete_put import AthletePutRoutes
from backend.http_api.auth_post import AuthPostRoutes
from backend.http_api.bootstrap_state import (
    PublicBootstrapDependencies,
    PublicBootstrapService,
)
from backend.http_api.credentials_put import CredentialsPutRoutes
from backend.http_api.diagnostics_delete_post import DiagnosticsDeletePostRoutes
from backend.http_api.diagnostics_get import DiagnosticsGetRoutes
from backend.http_api.export_streams import ExportStreamTransport
from backend.http_api.garmin_post import GarminPostRoutes
from backend.http_api.handler import (
    HttpRequestHandlerDependencies,
    create_request_handler,
)
from backend.http_api.history_get import HistoryGetRoutes
from backend.http_api.history_undo_post import HistoryUndoPostRoutes
from backend.http_api.idempotency import IdempotencyStore
from backend.http_api.mcp import McpRoutes, default_gateways
from backend.http_api.nutrition import (
    NutritionGetRoutes,
    NutritionPostRoutes,
    NutritionPutRoutes,
)
from backend.http_api.nutrition_relog import NutritionRelogRoutes
from backend.http_api.privacy_delete_post import PrivacyDeletePostRoutes
from backend.http_api.privacy_get import PrivacyGetRoutes
from backend.http_api.privacy_restore_post import PrivacyRestorePostRoutes
from backend.http_api.provider_connections import (
    ProviderConnectionGetRoutes,
    ProviderConnectionPostRoutes,
)
from backend.http_api.public_get import PublicGetRoutes
from backend.http_api.push import PushRoutes
from backend.http_api.readiness import ReadinessService
from backend.http_api.response_transport import HttpResponseTransport
from backend.http_api.route_table import RouteTable
from backend.http_api.state_events_get import StateEventsGetRoutes
from backend.http_api.state_events_transport import StateEventTransport
from backend.http_api.state_versions import StateVersionService
from backend.http_api.static_assets import StaticAssetService
from backend.http_api.sync_commands import SyncCommandEndpoint
from backend.http_api.sync_commands_post import SyncCommandPostRoute
from backend.http_api.sync_get import SyncGetRoutes
from backend.http_api.wahoo import WahooGetRoutes, WahooPostRoutes
from backend.nutrition.nutrient_sources import read_nutrient_sources
from backend.nutrition.weekly_review import read_weekly_review
from backend.runtime import events as runtime_events
from backend.runtime import maintenance as runtime_maintenance
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
from backend.sync.status import SyncPublicStateService


@dataclass(frozen=True)
class PublicStateServices:
    bootstrap_service: Callable[[], PublicBootstrapService]
    sync_public_state_service: Callable[[], SyncPublicStateService]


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
) -> PublicStateServices:
    """Public read projections, each service fresh per call over the context.

    Owners are read from the context when a service is built, so owners the
    context receives later are found.
    """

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

    def bootstrap_service() -> PublicBootstrapService:
        garmin = ctx.garmin
        return PublicBootstrapService(
            PublicBootstrapDependencies(
                database_manager=ctx.database,
                config=ctx.config(),
                app_name=ctx.app_name,
                app_version=ctx.app_version,
                key_values=key_value_service(),
                sync_state_repository=ctx.sync_persistence.state_repository,
                profile_service=ctx.athlete.profile,
                provider_freshness_service=ctx.provider_sync.freshness_service,
                garmin_sync_state_service=garmin.sync_state_service,
                garmin_sync_service=garmin.sync_service,
                sync_job_queue_service=ctx.sync_job_queue.service,
                state_version_service=state_version_service,
                garmin_projection_service=garmin.projection_service,
                diagnostic_capture=ctx.diagnostic_capture,
                full_provider_resync_service=provider_resync().full_resync_service,
                sync_public_state_service=sync_public_state_service,
                sync_period_defaults=sync_period_defaults(),
                all_sync_days=all_sync_days,
                provider_credentials=provider_credentials,
            )
        )

    return PublicStateServices(
        bootstrap_service=bootstrap_service,
        sync_public_state_service=sync_public_state_service,
    )


@dataclass(frozen=True)
class HttpApi:
    """The route table, the shared response transport and the lazy services."""

    route_table: RouteTable
    response_transport: HttpResponseTransport
    public_get_routes: PublicGetRoutes
    history_undo_post_routes: HistoryUndoPostRoutes
    sync_command_post_route: SyncCommandPostRoute
    readiness_service: Callable[[], ReadinessService]
    export_stream_transport: Callable[[], ExportStreamTransport]
    sync_command_endpoint: Callable[[], SyncCommandEndpoint]
    request_handler_class: Callable[[], type[BaseHTTPRequestHandler]]


def _local_today(ctx: Any) -> Any:
    return ctx.clock.now().date()


def _context_packs(ctx: Any) -> McpContextPacks:
    """The context packs over the Coach's own local read tools."""
    nutrition = ctx.nutrition

    def drafts_off() -> dict[str, str]:
        # "Mahlzeitenvorschläge" off (#5085): the packs say so, without drafts.
        if meal_drafts_on(ctx.athlete_profile.get()):
            return {}
        return {"meal_drafts": MEAL_DRAFTS_OFF_FACT}

    return McpContextPacks(
        lambda: ctx.coach_read_tools.read_service(),
        lambda: _local_today(ctx),
        # The weekly review from Verlauf's, the energy view's and Körper's reads (#4914).
        partial(
            read_weekly_review,
            week_summary=lambda days: (
                nutrition.diary_service().sync_status.get_week_summary(days)
            ),
            energy_view=nutrition.energy_view,
            body_history=ctx.athlete.body_history,
            availability=nutrition.availability_weeks,
        ),
        # The top products per nutrient over the same closed days (#4924).
        lambda days: read_nutrient_sources(
            days,
            today=_local_today(ctx),
            entries=nutrition.diary_service().sync_status.list_entries,
        ),
        # The meal plan facts of today to today + 7 (#4932, #4994) and the meals
        # before long sessions marked good (#5001).
        plan=lambda: {
            **drafts_off(),
            **nutrition.meal_plan().facts(),
            "proven_before_long": nutrition.proven_meals(),
            # The cooked pots with something left (#5000).
            "pot_remainders": nutrition.pot_remainders(None),
            # The saved week templates, summarized (#5004).
            "week_templates": nutrition.week_templates().pack(),
        },
        shopping=lambda: {**drafts_off(), "shopping": nutrition.shopping_list().read()},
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
        provider_configured=lambda provider_id: (
            provider_id in provider_configured and provider_configured[provider_id]()
        ),
    )


def _read_routes(
    ctx: Any,
    session_auth_service: Callable[[], Any],
    readiness_service: Callable[[], ReadinessService],
) -> tuple[Any, ...]:
    """Routes that only read: public state, athlete, sync, diagnostics."""
    public = ctx.public_state
    athlete = ctx.athlete
    return (
        PublicGetRoutes(
            ctx.maintenance,
            readiness_service,
            session_auth_service,
            public.bootstrap_service,
        ),
        SyncGetRoutes(
            ctx.sync_job_queue.service,
            public.sync_public_state_service,
            ctx.provider_resync.full_resync_service,
            dict(DEFAULT_PROVIDER_REGISTRY.full_resync_routes()),
        ),
        StateEventsGetRoutes(
            session_auth_service,
            StateEventTransport(runtime_events.STATE_EVENT_BUFFER),
        ),
        AthleteGetRoutes(
            athlete.profile,
            skinfold_service=athlete.skinfolds,
            energy_view=ctx.nutrition.energy_view,
            body_history=athlete.body_history,
        ),
        HistoryGetRoutes(ctx.history.change_history_service),
        DiagnosticsGetRoutes(
            ctx.diagnostics.recent_log_entries_service,
            ctx.diagnostics.report_service,
        ),
    )


def _athlete_write_routes(
    ctx: Any, session_auth_service: Callable[[], Any]
) -> tuple[Any, ...]:
    """Session and CSRF routes that change settings, the profile and records."""
    athlete = ctx.athlete
    history_undo = ctx.history.undo_service

    def body_changed(day: date) -> str:
        """Mirror an entered body day to Garmin Connect (#3403)."""
        return str(ctx.garmin.body_push_service().push(day))

    def weight_changed(day: date) -> dict[str, str]:
        """Also set the Wahoo profile weight, in the background (#3559); the
        receipt names both outcomes (#4267)."""
        wahoo = ctx.wahoo.weight_push_service().start()
        return {"remote": body_changed(day), "remote_wahoo": wahoo}

    return (
        AthletePutRoutes(
            athlete.profile,
            ctx.database,
            skinfold_service=lambda: athlete.skinfolds(body_changed),
            weight_service=lambda: athlete.weight_entries(weight_changed),
            body_fat_service=lambda: athlete.body_fat_entries(body_changed),
        ),
        AuthPostRoutes(session_auth_service, ctx.maintenance),
        HistoryUndoPostRoutes(
            history_undo,
            CoachTurnUndoService(
                ctx.database,
                history_undo,
                snapshots=McpSnapshotStore(
                    ctx.key_values,
                    lambda db, days: ctx.nutrition.intervals_push().changed(db, days),
                ),
            ),
        ),
        CredentialsPutRoutes(ctx.provider_credential_service, session_auth_service),
    )


def _domain_routes(
    ctx: Any,
    session_auth_service: Callable[[], Any],
    export_stream_transport: Callable[[], ExportStreamTransport],
    sync_command_endpoint: Callable[[], SyncCommandEndpoint],
) -> tuple[Any, ...]:
    """Privacy, nutrition, sync command and provider connection routes."""
    nutrition = ctx.nutrition
    privacy_delete = ctx.privacy.delete_service
    wahoo_connection = ctx.wahoo_connection.service
    return (
        PrivacyGetRoutes(export_stream_transport, privacy_delete),
        NutritionGetRoutes(
            nutrition.diary_service,
            nutrition.meal_library_service,
            ctx.clock.now,
            nutrition.macro_context,
            lambda: ctx.athlete_profile.get().get("energy_goal", ""),
            nutrition.session_fuelling,
            nutrition.race_week,
            nutrition.meal_plan,
            nutrition.shopping_list,
            nutrition.pot_remainders,
        ),
        NutritionPutRoutes(
            nutrition.meal_library_service,
            nutrition.day_marks,
            nutrition.shopping_list,
        ),
        NutritionRelogRoutes(nutrition.frequent_meals, nutrition.week_templates),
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
            nutrition.race_plan,
            nutrition.product_reprice,
            nutrition.session_tolerance,
            nutrition.pot_cook,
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
        GarminPostRoutes(lambda: ctx.garmin_login),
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
        lambda: _context_packs(ctx),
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


def build_http_api(
    # The application context (backend.app.context.AppContext). This layer may
    # not import backend.app, so the parameter stays untyped here.
    ctx: Any,
    *,
    session_auth_service: Callable[[], Any],
    max_body_bytes: int,
    public_dir: Path,
    sync_period_defaults: Any,
    all_sync_days: int,
    provider_configured: Mapping[str, Callable[[], bool]],
) -> HttpApi:
    """The HTTP routes and the request handler class over the context.

    The routes take most owners from the context while they are built, so every
    owner they use must be on the context before this call; the export,
    readiness and sync services read theirs on each use. The handler class is
    built fresh on every call from the live version, logger and maintenance gate.
    """
    readiness_service = partial(_readiness_service, ctx)
    export_stream_transport = partial(_export_stream_transport, ctx)
    sync_command_endpoint = partial(
        _sync_command_endpoint,
        ctx,
        provider_configured,
        sync_period_defaults,
        all_sync_days,
    )
    read_routes = _read_routes(ctx, session_auth_service, readiness_service)
    write_routes = _athlete_write_routes(ctx, session_auth_service)
    domain_routes = _domain_routes(
        ctx, session_auth_service, export_stream_transport, sync_command_endpoint
    )
    mcp_routes = _mcp_routes(ctx, session_auth_service)
    route_table = RouteTable(
        [
            route
            for owner in (mcp_routes, *read_routes, *write_routes, *domain_routes)
            for route in owner.routes()
        ]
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

    public_get = next(
        route for route in read_routes if isinstance(route, PublicGetRoutes)
    )
    history_undo_post = next(
        route for route in write_routes if isinstance(route, HistoryUndoPostRoutes)
    )
    sync_command_post = next(
        route for route in domain_routes if isinstance(route, SyncCommandPostRoute)
    )
    return HttpApi(
        route_table=route_table,
        response_transport=response_transport,
        public_get_routes=public_get,
        history_undo_post_routes=history_undo_post,
        sync_command_post_route=sync_command_post,
        readiness_service=readiness_service,
        export_stream_transport=export_stream_transport,
        sync_command_endpoint=sync_command_endpoint,
        request_handler_class=request_handler_class,
    )
