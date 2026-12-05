"""Public performance and athlete-feedback state projections."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any

from backend.athlete.body_records import NO_BODY
from backend.athlete.first_threshold_store import DatedFirstThresholds
from backend.canonical.activity_summary import summary_local_date
from backend.canonical.vocabulary import ProviderId
from backend.errors import AppError, DatabaseBusyError
from backend.performance import context as performance_context
from backend.performance.canonical_inputs import (
    ACTIVITY_HISTORY_DAYS,
    EMPTY_PERFORMANCE_INPUTS,
    CanonicalPerformanceInputs,
    CanonicalPerformanceSource,
    read_once,
    read_performance_inputs,
    resolve_reader,
    with_read_status,
)
from backend.performance.chart_history import ANALYSIS_DAYS, analysis_history
from backend.performance.current_metrics import current_weight_metric
from backend.performance.fitness_fatigue import local_fitness_window
from backend.performance.freshness import NO_GARMIN_SYNC_STATUS, GarminSyncStatus
from backend.performance.garmin_canonical import GarminCanonicalMetrics
from backend.performance.load_coverage import load_coverage
from backend.performance.personal_recovery import personal_recovery
from backend.performance.session_rpe_load import (
    FeedbackLookup,
    feedback_by_session,
    session_rpe_load,
)
from backend.performance.smoothed_load import (
    complete_before,
    history_start,
    smoothed_session_load,
)
from backend.performance.training_focus import training_focus
from backend.runtime.ports import ObservationReader

# Analyse's longer periods: 3 Monate is the base read's own span; 6 and 12 Monate
# are read on demand.
TREND_DAYS = frozenset({91, 182, 365})


class PublicPerformanceStateService:
    """Project persisted performance and Garmin data into public API state."""

    def __init__(
        self,
        garmin_payload_service: Any,
        profile_service: Any,
        garmin_projection_service: Any,
        today: Callable[[], date],
        canonical: CanonicalPerformanceSource | None = None,
        *,
        session_feedback: FeedbackLookup | None = None,
        now: Callable[[], datetime] | None = None,
        lt1_session_records: Callable[[int], Sequence[Mapping[str, Any]]] | None = None,
        lt1_history_records: Callable[
            [], tuple[Sequence[Mapping[str, Any]], bool] | None
        ]
        | None = None,
        chest_strap_max_hr: Callable[[date], tuple[float, str] | None] | None = None,
        first_thresholds: Callable[[], DatedFirstThresholds] | None = None,
    ) -> None:
        self._garmin_payload_service = garmin_payload_service
        # The dated LT1 per sport (#4522); without it the profile's run LT1.
        self._first_thresholds = first_thresholds
        self._lt1_session_records = lt1_session_records
        self._chest_strap_max_hr = chest_strap_max_hr
        # The all-time session read built off the request path (#2694, #2693).
        self._lt1_history_records = lt1_history_records
        self._profile_service = profile_service
        self._garmin_projection_service = garmin_projection_service
        self._today = today
        self._canonical = canonical
        self._session_feedback = session_feedback
        self._now = now

    def performance_state(self, *, first_thresholds: bool = False) -> dict[str, Any]:
        """The performance state; ``first_thresholds`` adds the LT1 chart history (#2693)."""
        source = self._canonical
        if source is None:
            return self.from_inputs(None, first_thresholds=first_thresholds)
        today = self._today()
        # One read-only snapshot: the canonical reads, the Garmin sync status and
        # the profile/Garmin projection share one connection, so a concurrent sync
        # cannot mix revisions and the request never waits for the writer. The
        # chosen source serves both body and load reads.
        with source.database_manager().read_snapshot() as db:
            garmin = self._garmin_payload_service.sync_status_in(db)
            reader = read_once(resolve_reader(source.observation_reader(), db))
            canonical = with_read_status(
                source,
                db,
                read_performance_inputs(
                    reader,
                    db,
                    activity_reader=source.activity_summary_reader(),
                    as_of=today,
                    include_local_load=True,
                    body=source.current_body,
                ),
            )
            return self._project(
                garmin,
                canonical,
                today,
                observations=reader,
                first_thresholds=first_thresholds,
            )

    def current_weight(self) -> dict[str, Any]:
        """``performance_state()["performance"]["metrics"]["weight_kg"]`` without the rest.

        The nutrition day, the race plan and the session fuelling need the weight
        alone (#4459); the whole state reads a year of activities and observations.
        """
        source = self._canonical
        # The state reads nothing without the activity reader, nor the body without its reader.
        if (
            source is None
            or source.current_body is None
            or source.activity_summaries is None
        ):
            return current_weight_metric(NO_BODY)
        with source.database_manager().read_snapshot() as db:
            # Nothing is served before the first completed backfill, as in the state.
            if source.serving is not None and not source.serving().serves_tables(db):
                return current_weight_metric(NO_BODY)
            # Not the state's read-once wrapper: the body asks for its last 90 days, and the
            # wrapper would read every stored weight and body fat first.
            reader = resolve_reader(source.observation_reader(), db)
            body = source.current_body(reader, db, self._today())
        return current_weight_metric(body)

    def trend_history(self, days: Any) -> dict[str, Any]:
        """The history of a longer Analyse period: 3, 6 or 12 months (``TREND_DAYS``).

        Shaped like ``performance.history`` (with its own body window), plus the
        training focus and the personal recovery of that span, so the browser
        swaps the source. Read on demand only; the default view keeps its own read.
        """
        if days not in TREND_DAYS:
            raise AppError(400, "Ungültiger Analysezeitraum.")
        source = self._canonical
        if source is None:
            raise AppError(503, "Die Analyse ist nicht verfügbar.")
        today = self._today()
        timezone = str(self._profile_service.get().get("timezone") or "UTC")
        # The smoothed curves need the weeks before the span; their activities are read from there.
        first = history_start(today - timedelta(days=days - 1), today)
        with source.database_manager().read_snapshot() as db:
            garmin = self._garmin_payload_service.sync_status_in(db)
            reader = read_once(resolve_reader(source.observation_reader(), db))
            read = read_performance_inputs(
                reader,
                db,
                activity_reader=source.activity_summary_reader(),
                as_of=today,
                include_local_load=True,
                history_days=days,
                activity_days=max(ACTIVITY_HISTORY_DAYS, (today - first).days + 1),
            )
            inputs = with_read_status(source, db, read) or EMPTY_PERFORMANCE_INPUTS
        return {
            "start": (today - timedelta(days=days - 1)).isoformat(),
            "end": today.isoformat(),
            "days": days,
            "history": {
                **analysis_history(garmin, today, canonical=inputs, days=days),
                **(
                    {
                        "session_rpe_load": None,
                        "smoothed_session_load": None,
                        "local_fitness_fatigue": None,
                    }
                    if inputs.pending
                    else self._session_loads(inputs, today, timezone, days)
                ),
            },
            "training_focus": training_focus(
                garmin,
                today,
                timezone,
                activities=inputs.activities or (),
                days=days,
            ),
            "personal_recovery": personal_recovery(
                {}, today, canonical=inputs.recovery, history_days=days
            ),
        }

    def from_inputs(
        self,
        canonical: CanonicalPerformanceInputs | None,
        *,
        first_thresholds: bool = False,
    ) -> dict[str, Any]:
        """Project the inputs a larger state request read in its own transaction."""
        return self._project(
            self._garmin_payload_service.sync_status(),
            canonical,
            self._today(),
            first_thresholds=first_thresholds,
        )

    def _project(
        self,
        garmin: GarminSyncStatus,
        canonical: CanonicalPerformanceInputs | None,
        today: date,
        *,
        observations: ObservationReader | None = None,
        first_thresholds: bool = False,
    ) -> dict[str, Any]:
        """Project canonical values into the public performance state."""
        profile = self._profile_service.get()
        lt1 = None if self._first_thresholds is None else self._first_thresholds()
        inputs = canonical or EMPTY_PERFORMANCE_INPUTS
        if inputs.pending:
            # Nothing is served before the first completed backfill: no history,
            # focus or Garmin values, no power curve and no Garmin freshness,
            # source or pagination. Only the Garmin connection status stays.
            garmin = NO_GARMIN_SYNC_STATUS
        performance = performance_context.current_performance_context(
            garmin,
            profile,
            today,
            canonical=inputs,
            session_feedback=self._session_feedback,
            lt1_session_records=self._lt1_session_records,
            chest_strap_max_hr=self._chest_strap_max_hr,
            first_thresholds=lt1,
        )
        timezone = str(profile.get("timezone") or "UTC")
        performance = {
            **performance,
            "history": {
                **analysis_history(garmin, today, canonical=inputs),
                # Only the browser's analysis view draws it; the Coach and
                # nutrition reads of this state skip the all-time session read.
                **(
                    {
                        "first_thresholds": self._first_threshold_history(
                            performance, profile, inputs, today, lt1
                        )
                    }
                    if first_thresholds
                    else {}
                ),
                **(
                    {
                        "session_rpe_load": None,
                        "smoothed_session_load": None,
                        "local_fitness_fatigue": None,
                    }
                    if inputs.pending
                    else self._session_loads(inputs, today, timezone)
                ),
            },
            # UI-only: the load tab's period selection picks the matching window.
            "training_focus_periods": {
                period: training_focus(
                    garmin,
                    today,
                    timezone,
                    activities=inputs.activities or (),
                    days=days,
                )
                for period, days in (("28d", 28), ("91d", ANALYSIS_DAYS))
            },
        }
        return {
            "performance": performance,
            ProviderId.GARMIN.value: (
                self._garmin_projection_service.public_state(garmin)
                if observations is None
                else self._garmin_projection_service.public_state(
                    garmin, observations=observations
                )
            ),
        }

    def _first_threshold_history(
        self,
        performance: Mapping[str, Any],
        profile: Mapping[str, Any],
        inputs: CanonicalPerformanceInputs,
        today: date,
        lt1: DatedFirstThresholds | None = None,
    ) -> dict[str, Any]:
        """LT1 of the threshold charts (#2693); pending until its sessions are read.

        The sessions come from the background read of every stored session, so
        the state request never reads their curves cold; ``stale`` while a
        newer read runs.
        """
        if self._lt1_history_records is None or inputs.pending:
            return {"status": "unavailable"}
        try:
            read = self._lt1_history_records()
        except DatabaseBusyError, RuntimeError:
            return {"status": "failed"}
        if read is None:
            return {"status": "pending"}
        records, current = read
        thresholds = performance.get("thresholds") or {}
        return {
            "status": "ok" if current else "stale",
            **performance_context.first_threshold_history(
                thresholds.get("first_thresholds") or {},
                profile,
                today,
                garmin_history=(
                    inputs.garmin or GarminCanonicalMetrics()
                ).performance_history,
                records=records,
                first_thresholds=lt1,
            ),
        }

    def _session_loads(
        self,
        inputs: CanonicalPerformanceInputs,
        today: date,
        timezone: str,
        days: int = ANALYSIS_DAYS,
    ) -> dict[str, dict[str, Any]]:
        """Session-RPE load, its smoothed curves and the local fitness of ``days``."""
        start = today - timedelta(days=days - 1)
        # One feedback read for both: the smoothed curves need the earlier weeks.
        summaries = [
            summary
            for summary in inputs.activities or ()
            if history_start(start, today).isoformat()
            <= summary_local_date(summary, timezone)
        ]
        feedback = feedback_by_session(summaries, self._session_feedback)
        computed_at = (
            None if self._now is None else self._now().isoformat(timespec="seconds")
        )
        open_from = complete_before(today, inputs.activities_synced_at, timezone)
        # The 4 Wochen view reads the base window, so both windows are served.
        coverage = {
            f"{period}d": served
            for period in sorted({28, days})
            if (
                served := load_coverage(
                    summaries,
                    start=today - timedelta(days=period - 1),
                    end=today,
                    timezone=timezone,
                )
            )
        }
        return {
            **({"load_coverage": coverage} if coverage else {}),
            "session_rpe_load": session_rpe_load(
                summaries,
                feedback,
                start=start,
                end=today,
                timezone=timezone,
                computed_at=computed_at,
                session_limit=0,
            ),
            "smoothed_session_load": smoothed_session_load(
                summaries,
                feedback,
                start=start,
                end=today,
                today=today,
                complete_before=open_from,
                timezone=timezone,
                computed_at=computed_at,
            ),
            "local_fitness_fatigue": local_fitness_window(
                inputs.local_load_days,
                summaries,
                feedback,
                start=start,
                end=today,
                today=today,
                synced_at=inputs.activities_synced_at,
                timezone=timezone,
                computed_at=computed_at,
            ),
        }


class PublicFeedbackStateService:
    """Project local check-ins and activity feedback into public API state."""

    def __init__(self, checkin_service: Any, activity_feedback_service: Any) -> None:
        self._checkin_service = checkin_service
        self._activity_feedback_service = activity_feedback_service

    def feedback_state(
        self, checkins: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        return {
            "checkins": checkins
            if checkins is not None
            else self._checkin_service.list(30),
            "local_feedback": self._checkin_service.context(),
            "activity_feedback": self._activity_feedback_service.context(),
        }
