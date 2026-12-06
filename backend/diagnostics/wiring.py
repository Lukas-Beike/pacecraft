"""Build the local, privacy-safe diagnostics projections from the application context."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from backend.app.context import AppContext
from backend.coach.service import command_receipt
from backend.db import garmin_store
from backend.diagnostics.history import CoachDiagnosticHistoryService
from backend.diagnostics.logs import RecentLogEntriesService
from backend.diagnostics.report import (
    DiagnosticReportDependencies,
    DiagnosticReportService,
)
from backend.performance.pace_at_hr import LT1_DAYS, ride_band_coverage
from backend.providers.garmin_health_mapping import (
    MAPPER_VERSION as GARMIN_HEALTH_VERSION,
)
from backend.providers.garmin_health_mapping import weigh_in_days
from backend.runtime import clock as runtime_clock


@dataclass(frozen=True)
class DiagnosticsServices:
    recent_log_entries_service: Callable[[], RecentLogEntriesService]
    coach_history_service: Callable[[], CoachDiagnosticHistoryService]
    report_service: Callable[[], DiagnosticReportService]


def build_diagnostics(ctx: AppContext) -> DiagnosticsServices:
    """Fresh projections per call over the current database and domain owners."""
    utc_now = runtime_clock.utc_now

    def recent_log_entries_service() -> RecentLogEntriesService:
        return RecentLogEntriesService(ctx.log_path(), ctx.redactor, utc_now)

    def coach_history_service() -> CoachDiagnosticHistoryService:
        return CoachDiagnosticHistoryService(
            database=ctx.database().read_snapshot,
            redact=ctx.redactor.sanitize_diagnostic_value,
            receipt_parser=command_receipt,
            allowed_tools=tuple(tool["name"] for tool in ctx.coach_dialogue_tools),
        )

    def report_service() -> DiagnosticReportService:
        garmin = ctx.garmin
        return DiagnosticReportService(
            DiagnosticReportDependencies(
                database_manager=ctx.database(),
                key_values=ctx.key_values,
                config=ctx.config(),
                settings=ctx.settings,
                app_name=ctx.app_name,
                app_version=ctx.app_version,
                utc_now=utc_now,
                garmin_projection=garmin.projection_service(),
                garmin_client_factory=garmin.client_factory(),
                garmin_fixture_loader=garmin.fixture_loader(),
                provider_state=ctx.provider_state(),
                coach_history=coach_history_service(),
                redactor=ctx.redactor,
                provider_freshness=ctx.provider_sync.freshness_service(),
                profile=ctx.athlete.profile(),
                garmin_sync_state=garmin.sync_state_service(),
                external_calendar_sync=ctx.external_calendar.sync_service(),
                external_calendar_reader=ctx.external_calendar.reader(),
                morning_checkin=ctx.coach_local.morning_checkin_state_service(),
                workout_library_sync_state=ctx.workout_library_sync.sync_state_service(),
                canonical_coverage=ctx.canonical_read,
                recent_logs=recent_log_entries_service(),
                diagnostic_capture=ctx.diagnostic_capture,
                slowest_routes=ctx.route_timings.summary,
                session_reports=ctx.session_report_counts.summary,
                mcp_usage=ctx.mcp_usage.summary,
                offen_counts=ctx.briefing_counts.summary,
                mcp_budget_use=lambda db: ctx.coach_tool_rounds.mcp_writes().budget_use(
                    db
                ),
                heavy_read_gate=ctx.heavy_read_gate.summary,
                coach_performance_sizes=lambda: (
                    ctx.coach_context.structured_context_service().performance_section_sizes()
                ),
                # Garmin's weight rows by origin join the counts (#3718).
                energy_balance=lambda db: (
                    ctx.nutrition.energy_basis(db)
                    | {
                        "garmin_weight_origins": garmin_store.weight_origin_counts(
                            db,
                            GARMIN_HEALTH_VERSION,
                            weigh_in_days(
                                garmin_store.read_sections(db, ["weight"]),
                                ctx.clock.now(),
                            ),
                        )
                    }
                ),
                garmin_day_steps=ctx.nutrition.garmin_day_steps,
                expenditure_gaps=lambda db: (
                    ctx.nutrition.diary_service().sync_status.expenditure_gaps(db)
                ),
                canonical_backfill=ctx.canonical_backfill.status_reader,
                canonical_read=ctx.canonical_read,
                # The Garmin change check's status: counts and times only (#2372).
                garmin_change_check=lambda: garmin.change_check().status(),
                lt1_ride_coverage=lambda: ride_band_coverage(
                    ctx.performance.training_reports().profiles.curve_records(LT1_DAYS),
                    ctx.clock.now().date(),
                ),
                database_path=ctx.database_path,
                automatic_backups=lambda: (
                    ctx.backup.automatic_backups() if ctx.backup else None
                ),
                curve_build=lambda: ctx.performance.curve_build_state(),
            )
        )

    return DiagnosticsServices(
        recent_log_entries_service, coach_history_service, report_service
    )
