"""Build the training report, athlete data and activity read services."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from backend.activities.activity_reference import ActivityReferences
from backend.activities.feedback import ActivityFeedbackService
from backend.activities.hr_cap import rule_cap_bpm
from backend.activities.session_corrections import SessionCorrectionService
from backend.activities.zone_settings import (
    HR_ZONE_LIMITS,
    PACE_ZONE_LIMITS,
    POWER_ZONE_LIMITS,
    effective_zone_configuration,
)
from backend.app.context import AppContext
from backend.athlete.body_entry import (
    BODY_FAT_ENTRY,
    BodyEntryHistory,
    BodyEntryService,
)
from backend.athlete.checkins import CheckinService
from backend.athlete.equipment import EquipmentService
from backend.athlete.equipment_history import equipment_history_records
from backend.athlete.first_threshold_store import FirstThresholdStore
from backend.athlete.profile import ProfileService, SleepHook
from backend.athlete.skinfolds import SkinfoldService
from backend.athlete.threshold_change import ThresholdChange, threshold_span
from backend.athlete.zones import ZoneConfigurationService
from backend.canonical.activity_summary import ActivitySummary
from backend.canonical.validation import HEART_RATE_BOUNDS
from backend.canonical.vocabulary import ProviderId
from backend.db import canonical_store
from backend.db.manager import kept_until_change
from backend.db.repositories import CheckinRepository, ProfileRepository
from backend.performance import step_test
from backend.performance.activity_read_service import ActivityAnalysisReadService
from backend.performance.canonical_detail import DetailCompletenessReader
from backend.performance.canonical_inputs import CanonicalPerformanceSource
from backend.performance.first_threshold_service import FirstThresholdService
from backend.performance.mean_max_curve import SessionCurveReader
from backend.performance.report_service import (
    BlockReviewSource,
    TrainingDerivedReadService,
    TrainingProfileSelectionService,
    TrainingRecordsService,
    TrainingReportReadService,
    TrainingReportServices,
    TrainingSeasonReadService,
)
from backend.performance.second_threshold_service import SecondThresholdService
from backend.performance.threshold_estimates import ThresholdEstimates
from backend.performance.threshold_offers import threshold_values
from backend.weather.cache import invalidate_for_location_change

_PROVIDER_IDS = frozenset(provider.value for provider in ProviderId)


@dataclass(frozen=True)
class PerformanceServices:
    training_reports: Callable[[], TrainingReportServices]
    # The session curve records over the one reader, without the report bundle;
    # the last read is shared while its inputs are unchanged, as read-only records.
    curve_records: Callable[[int], Sequence[Mapping[str, Any]]]
    # The same records with only stored curves, none computed and none shared:
    # the plan checks' own LT1 output under the writer lock (#4526).
    stored_curve_records: Callable[[int], Sequence[Mapping[str, Any]]]
    # Every stored session with its curve, read in the background (#2694, #2693):
    # the records and whether they are current, None before the first read.
    all_time_records: Callable[[], tuple[tuple[Mapping[str, Any], ...], bool] | None]
    # That background build as a state word, count and last duration (#2852).
    curve_build_state: Callable[[], dict[str, Any]]
    # The highest max heart rate (bpm, ISO day) of a chest-strap recording since a day (#3920).
    chest_strap_max_hr: Callable[[date], tuple[float, str] | None]


def build_performance(
    ctx: AppContext,
    *,
    session_activities: Callable[..., Any],
    plan_state: Callable[[], Any],
    performance_state: Callable[[], Any],
    canonical_performance_source: Callable[[], Any],
    season_source: Callable[[], Any],
    block_review: Callable[..., dict[str, Any]],
    last_completed_test: Callable[..., str | None],
    strength_sides: Callable[..., Any],
    season_preparation: Callable[..., dict[str, Any]],
) -> PerformanceServices:
    """One session curve reader for the process; the report services fresh per call.

    The composition root passes the HTTP public-state projections and the
    planning functions the reports read, so this domain imports neither layer.
    """
    # One reader keeps the session curves across requests.
    power_curves = SessionCurveReader(session_activities)

    def local_today() -> Any:
        return ctx.clock.now().date()

    def checkins() -> Any:
        return ctx.athlete.checkin().list(365)

    def recovery() -> Any:
        state = performance_state().performance_state()
        return state["performance"].get("personal_recovery", {})

    def performance() -> Any:
        return performance_state().performance_state()["performance"]

    def timezone() -> str:
        return str(ctx.athlete.profile().get().get("timezone") or "UTC")

    def training_reports() -> TrainingReportServices:
        athlete = ctx.athlete
        canonical = canonical_performance_source()
        records = TrainingRecordsService(
            database_manager=ctx.database(),
            read_equipment=lambda: athlete.equipment().read(),
            read_record=lambda kind, record_id: (
                {
                    "record_type": kind,
                    "record": athlete.equipment().read(record_id)["items"][0],
                }
                if kind == "equipment"
                else {}
            ),
            canonical=canonical,
        )
        profiles = TrainingProfileSelectionService(
            local_today,
            canonical=canonical,
            curves=power_curves,
            planned_units=lambda start, end: ctx.planning.planned_unit().list_between(
                start, end
            ),
        )
        return TrainingReportServices(
            records=records,
            profiles=profiles,
            report=TrainingReportReadService(
                read_plan=lambda: plan_state().read(local_only=True),
                read_calendar=lambda: plan_state().read_calendar(),
                read_checkins=checkins,
                read_feedback=lambda keys: athlete.activity_feedback().for_activity_ids(
                    keys
                ),
                today=local_today,
                canonical=canonical,
                session_feedback=lambda keys: (
                    athlete.activity_feedback().for_activity_ids(
                        keys, sessions_only=True
                    )
                ),
                now=ctx.clock.now,
                curve_records=profiles.curve_records,
                block_review=BlockReviewSource(
                    review=block_review,
                    last_test=last_completed_test,
                    thresholds=lambda start, end: threshold_span(
                        ctx.athlete.first_thresholds().dated(),
                        lambda sport, day: (
                            None
                            if ctx.run_lthr is None
                            else ctx.run_lthr.zones_on(sport, day)
                        ),
                        start,
                        end,
                        ctx.athlete.zones().configurations(),
                    ),
                ),
                strength_sides=strength_sides,
                training_model=lambda: str(
                    athlete.profile().get().get("training_model") or ""
                ),
            ),
            derived=TrainingDerivedReadService(
                read_checkins=checkins,
                read_recovery=recovery,
                read_performance=performance,
                today=local_today,
                canonical=canonical,
            ),
            season=TrainingSeasonReadService(
                read_competitions=lambda: ctx.planning.competition().list(100),
                read_observations=records.observations,
                today=local_today,
                season_preparation=season_preparation,
                season_source=season_source(),
            ),
            timezone=timezone,
        )

    def profiles() -> TrainingProfileSelectionService:
        return TrainingProfileSelectionService(
            local_today, canonical=canonical_performance_source(), curves=power_curves
        )

    def curve_records(days: int) -> Sequence[Mapping[str, Any]]:
        return profiles().curve_records(days, shared=True)

    def chest_strap_max_hr(since: date) -> tuple[float, str] | None:
        with canonical_performance_source().database_manager().reader() as db:
            row = canonical_store.chest_strap_max_hr_row(
                db,
                since=since.isoformat(),
                low=HEART_RATE_BOUNDS[0],
                high=HEART_RATE_BOUNDS[1],
            )
        return None if row is None else (float(row["max_hr"]), str(row["local_date"]))

    return PerformanceServices(
        training_reports,
        curve_records,
        lambda days: profiles().curve_records(days, stored_only=True),
        lambda: profiles().all_time_records(),
        power_curves.background_state,
        chest_strap_max_hr,
    )


@dataclass(frozen=True)
class AthleteDataServices:
    activity_summaries: Callable[[], tuple[ActivitySummary, ...]]
    # The same, kept until a commit changes rows; shared, never changed (#3017).
    session_summaries: Callable[[], tuple[ActivitySummary, ...]]
    equipment: Callable[[], EquipmentService]
    equipment_history: Callable[[], dict[str, Any]]
    zones: Callable[[], ZoneConfigurationService]
    activity_feedback: Callable[[], ActivityFeedbackService]
    session_corrections: Callable[[], SessionCorrectionService]
    checkin: Callable[[], CheckinService]
    # Told each check-in day change in its transaction (db, ISO day, push); the
    # composition root adds the Garmin illness log (#4802).
    checkin_hooks: list[Callable[[Any, str, bool], None]]
    # Told each profile change in its transaction; the composition root adds
    # Garmin's sleep times (#4802).
    sleep_hooks: list[SleepHook]
    first_threshold: Callable[[], FirstThresholdService]
    # The local LT2 estimates read the session curves of the performance services.
    second_threshold: Callable[
        [Callable[[int], Sequence[Mapping[str, Any]]]], SecondThresholdService
    ]
    # The LT1/LT2 estimates of one window over the session curves, the step tests
    # of a day range and the LT1 values in effect (#4518).
    threshold_estimates: Callable[
        [
            Callable[[int], Sequence[Mapping[str, Any]]],
            Callable[[date, date], Sequence[Mapping[str, Any]]],
            Callable[[], Mapping[str, Mapping[str, Any]]],
        ],
        ThresholdEstimates,
    ]
    profile: Callable[[], ProfileService]
    # The LT1 per sport, dated (#4522).
    first_thresholds: Callable[[], FirstThresholdStore]
    # One change of LT1 and LT2 values per sport (#4524).
    threshold_change: Callable[[], ThresholdChange]
    # The athlete's 3-site skinfolds and the body fat they give (#3099).
    # The body services take an optional ``on_change(day)`` that mirrors a
    # changed day to Garmin Connect (#3403); the HTTP routes pass it.
    skinfolds: Callable[..., SkinfoldService]
    # Weights and body fats the athlete enters by hand, one per day (#3252, #3402).
    weight_entries: Callable[..., BodyEntryService]
    body_fat_entries: Callable[..., BodyEntryService]
    # Their change history and undo (#3640); ``on_restore(day)`` follows an undo.
    body_entry_history: Callable[..., BodyEntryHistory]
    # Binds the athlete clock to the existing shared manager cache owner.
    profile_for: Callable[[Any], ProfileService]


def build_athlete_data(
    *,
    database_manager: Callable[[], Any],
    key_values: Any,
    activity_feedback_repository: Any,
    profile_mutation_coordinator: Any,
    utc_now: Callable[[], Any],
    local_date: Callable[[], Any],
    event_buffer: Any,
    activity_rows: Callable[[], Any],
    table_reader: Callable[[], Any],
    run_lthr: Callable[[], Any],
    # Called when an input of the local session load (card M6) changes: a local
    # zone configuration, a session correction or a preferred threshold source.
    load_inputs_changed: Callable[[], None],
    # The Intervals.icu metric export: a local zone change can change the
    # exported thresholds (``request()``); ``consented(db)`` names the consented
    # fields, empty while the export is not configured (#4524).
    metric_export: Callable[[], Any],
    # The stale-threshold and Garmin SDK warning shown with the zones (#1768).
    threshold_warnings: Callable[[], dict[str, Any] | None],
) -> AthleteDataServices:
    """Fresh athlete and activity services per call over shared repositories.

    Built before the application context: the athlete clock reads the profile
    service and the context holds that clock, so nothing here reads the context.
    """
    profiles = ProfileRepository(key_values)
    checkins = CheckinRepository(utc_now)
    # Told each check-in day change in its transaction; the composition root adds
    # the Garmin illness log once the context exists (#4802).
    checkin_hooks: list[Callable[[Any, str, bool], None]] = []
    # Told each profile change in its transaction: Garmin's sleep times (#4802).
    sleep_hooks: list[SleepHook] = []

    def checkin_changed(db: Any, day: str, push: bool) -> None:
        for hook in checkin_hooks:
            hook(db, day, push)

    def activity_summaries() -> tuple[ActivitySummary, ...]:
        with database_manager().reader() as db:
            return activity_rows().activity_summaries(db)

    # Equipment usage and each activity detail need every session's summary;
    # they are kept until a commit changes rows (#3017).
    session_summaries = kept_until_change(database_manager, activity_summaries)

    def zones_changed() -> None:
        load_inputs_changed()
        metric_export().request()

    def profile_changed(
        previous: dict[str, Any], current: dict[str, Any], **kwargs: Any
    ) -> None:
        """Invalidate location caches; a new time zone or sex changes local loads.

        A new time zone moves the local day the stored loads are dated by (M6, M7);
        the sex chooses the M6 TRIMP constants.
        """
        invalidate_for_location_change(previous, current, **kwargs)
        if any(
            previous.get(field) != current.get(field) for field in ("timezone", "sex")
        ):
            load_inputs_changed()

    def profile_for(manager: Any) -> ProfileService:
        return ProfileService(
            manager,
            profiles,
            key_values,
            on_location_changed=profile_changed,
            mutation_coordinator=profile_mutation_coordinator,
            run_lthr_on=lambda day: run_lthr().on(day),
            first_thresholds=first_thresholds,
            threshold_change=threshold_change,
            sleep_hooks=sleep_hooks,
        )

    def threshold_change() -> ThresholdChange:
        return ThresholdChange(
            database_manager(),
            key_values,
            zones=zones,
            first_thresholds=first_thresholds,
            thresholds_on=lambda sport, day: run_lthr().zones_on(sport, day),
            today=local_date,
            easy_cap_bpm=lambda lthr, lt1, estimated: rule_cap_bpm(
                "easy", lthr, lt1, estimated
            ),
            stale_runs=lambda db: run_lthr().stale_runs(db),
            export_fields=consented,
            on_change=zones_changed,
        )

    def consented(db: Any) -> frozenset[str]:
        return frozenset(metric_export().consented(db))

    def profile() -> ProfileService:
        return profile_for(database_manager())

    def first_thresholds() -> FirstThresholdStore:
        # The LT1 moves the stored band times of the days it is valid on (#4522).
        return FirstThresholdStore(
            database_manager(),
            utc_now,
            local_date,
            legacy=lambda db: profile().legacy_first_threshold(db),
            zones_on=lambda sport, day: run_lthr().zones_on(sport, day),
            on_change=load_inputs_changed,
        )

    def first_threshold() -> FirstThresholdService:
        return FirstThresholdService(
            database_manager(),
            profile(),
            lambda: run_lthr().day_resolver(),
            local_date,
            threshold_change,
        )

    def lt2_values() -> dict[str, Any]:
        with database_manager().reader() as db:
            configurations = table_reader().zone_configurations(db)
            return threshold_values(activity_rows(), db, local_date(), configurations)

    def zones() -> ZoneConfigurationService:
        return ZoneConfigurationService(
            database_manager(),
            table_reader(),
            utc_now,
            today=local_date,
            effective_zone=effective_zone_configuration,
            on_change=zones_changed,
            threshold_warnings=threshold_warnings,
            default_limits={
                "power": POWER_ZONE_LIMITS,
                "heart_rate": HR_ZONE_LIMITS,
                "pace": PACE_ZONE_LIMITS,
            },
            first_threshold_check=lambda *args: first_thresholds().check_threshold(
                *args
            ),
            export_fields=consented,
            threshold_previews=lambda: threshold_change().pending_previews(),
        )

    def second_threshold(
        curve_records: Callable[[int], Sequence[Mapping[str, Any]]],
    ) -> SecondThresholdService:
        return SecondThresholdService(
            database_manager(),
            profile(),
            lambda: run_lthr().day_resolver(),
            curve_records,
            local_date,
            zones=zones,
            key_values=key_values,
            lt1_estimate=lambda: first_threshold().estimate(),
            threshold_values=lt2_values,
            threshold_change=threshold_change,
        )

    def threshold_estimates(
        curve_records: Callable[[int], Sequence[Mapping[str, Any]]],
        step_tests: Callable[[date, date], Sequence[Mapping[str, Any]]],
        lt1_values: Callable[[], Mapping[str, Mapping[str, Any]]],
    ) -> ThresholdEstimates:
        return ThresholdEstimates(
            first_threshold(),
            second_threshold(curve_records),
            curve_records,
            step_tests,
            first_thresholds().dated,
            lt1_values,
            local_date,
        )

    return AthleteDataServices(
        activity_summaries=activity_summaries,
        session_summaries=session_summaries,
        equipment=lambda: EquipmentService(
            database_manager(),
            session_summaries,
            local_date,
            utc_now,
            gear_reader=table_reader(),
        ),
        equipment_history=lambda: equipment_history_records(
            utc_now, activity_summaries
        ),
        zones=zones,
        activity_feedback=lambda: ActivityFeedbackService(
            database_manager(),
            activity_feedback_repository,
            references=ActivityReferences(database_manager()),
            on_change=load_inputs_changed,
        ),
        session_corrections=lambda: SessionCorrectionService(
            database_manager(), utc_now, event_buffer, on_change=load_inputs_changed
        ),
        checkin=lambda: CheckinService(
            database_manager(),
            checkins,
            local_date,
            # The Garmin lifestyle log follows the day's illness (#4802).
            on_change=checkin_changed,
        ),
        first_threshold=first_threshold,
        second_threshold=second_threshold,
        threshold_estimates=threshold_estimates,
        profile=profile,
        profile_for=profile_for,
        checkin_hooks=checkin_hooks,
        sleep_hooks=sleep_hooks,
        first_thresholds=first_thresholds,
        threshold_change=threshold_change,
        skinfolds=lambda on_change=None: SkinfoldService(
            database_manager(), profiles.get, utc_now, local_date, on_change
        ),
        weight_entries=lambda on_change=None: BodyEntryService(
            database_manager(), utc_now, local_date, on_change=on_change
        ),
        body_fat_entries=lambda on_change=None: BodyEntryService(
            database_manager(), utc_now, local_date, BODY_FAT_ENTRY, on_change
        ),
        body_entry_history=lambda on_restore=None: BodyEntryHistory(
            database_manager(), utc_now, on_restore
        ),
    )


@dataclass(frozen=True)
class ActivityReadServices:
    activity_read: Callable[[], ActivityAnalysisReadService]


def build_activity_reads(
    ctx: AppContext,
    *,
    session_activities: Callable[..., Any],
    refreshable_providers: Callable[[], Iterable[str]],
    planned_units: Callable[[], Any] | None = None,
    unit_thresholds: Callable[[], Any] | None = None,
    detail_completeness: Callable[[], DetailCompletenessReader] | None = None,
) -> ActivityReadServices:
    """Fresh activity read services over the canonical read state of the context.

    The canonical read reports its read state, so the detail's performance block
    is marked pending or carries the compact-only activity gap.
    ``refreshable_providers`` names the providers that can load details now;
    ``planned_units`` and ``unit_thresholds`` give the session details their
    planned unit's step adherence.
    """

    def refreshable() -> frozenset[ProviderId]:
        return frozenset(
            ProviderId(provider)
            for provider in refreshable_providers()
            if provider in _PROVIDER_IDS
        )

    def activity_read() -> ActivityAnalysisReadService:
        manager = ctx.database()
        athlete = ctx.athlete
        return ActivityAnalysisReadService(
            manager,
            ctx.canonical_read,
            athlete.activity_feedback(),
            read_equipment=lambda activity_id: athlete.equipment().read(
                activity_id=activity_id
            ),
            references=ActivityReferences(manager),
            canonical=CanonicalPerformanceSource(
                ctx.database,
                lambda: ctx.canonical_read,
                serving=lambda: ctx.canonical_read,
                activity_summaries=lambda: ctx.canonical_read,
                coverage=lambda: ctx.canonical_read,
            ),
            session_records=session_activities,
            session_summaries=athlete.session_summaries,
            refreshable=refreshable,
            planned_units=planned_units,
            unit_thresholds=unit_thresholds,
            step_test_templates=lambda: step_test.template_ids(
                ctx.planning.workout_library().list(1000, include_archived=True)
            ),
            detail_completeness=None
            if detail_completeness is None
            else detail_completeness(),
        )

    return ActivityReadServices(activity_read)


def threshold_estimates_reader(ctx: AppContext) -> Callable[[], ThresholdEstimates]:
    """Fresh LT1/LT2 estimates over one window (#4518); the GET route and the
    Coach and MCP read tool share it. The owners the context gets last are read
    on each call."""

    def lt1_in_effect() -> Mapping[str, Mapping[str, Any]]:
        # A pending or unavailable state has no thresholds yet: none.
        state = ctx.public_state.performance_state_service().performance_state()
        thresholds = state.get("performance", {}).get("thresholds") or {}
        return thresholds.get("first_thresholds") or {}

    def estimates() -> ThresholdEstimates:
        return ctx.athlete.threshold_estimates(
            ctx.performance.curve_records,
            lambda first, last: ctx.activity_reads.activity_read().step_tests_between(
                first, last, ctx.clock.now().date()
            ),
            lt1_in_effect,
        )

    return estimates
