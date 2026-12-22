"""Build the persistent sync-job dispatcher and the configured checks (#2101).

The dispatcher has one owner per provider. The Garmin owner is built for each
job and every service reads the live configuration and owners from the
application context, so credentials saved or removed in the app apply to the
next job without a restart. Garmin is the one provider Pacecraft reads (#4866).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from backend.app.context import AppContext
from backend.canonical.vocabulary import GARMIN_ID
from backend.sync import executor as sync_executor
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
from backend.sync.wiring import SyncWindow


@dataclass(frozen=True)
class SyncJobExecutionServices:
    executor: Callable[[], sync_executor.SyncJobExecutor]


def build_sync_job_execution(
    ctx: AppContext, *, window: SyncWindow
) -> SyncJobExecutionServices:
    """The dispatcher over the live provider owners and the shared history window."""
    all_sync_days = window.all_sync_days

    def historical_owner() -> sync_executor.HistoricalSyncJobOwner:
        """The historical sync owner over the current state services."""
        return sync_executor.HistoricalSyncJobOwner(
            sync_state_repository=ctx.sync_persistence.state_repository(),
            queue_service=ctx.sync_job_queue.service(),
            local_now=ctx.clock.now,
            sync_period_defaults=window.sync_period_defaults,
            all_sync_days=all_sync_days,
            sync_chunk_days=window.sync_chunk_days,
            sync_earliest_date=window.sync_earliest_date,
        )

    def garmin() -> sync_executor.GarminJobAdapter:
        owner = historical_owner()
        return sync_executor.GarminJobAdapter(
            jobs=sync_executor.GarminSyncJobOwner(
                historical_sync=owner,
                garmin_sync_service=ctx.garmin.sync_service(),
                garmin_fixture_loader=ctx.garmin.fixture_loader(),
                all_sync_days=all_sync_days,
                wellness_history_service=ctx.garmin.wellness_history_service(),
            ),
            body_push=ctx.garmin.body_push_service(),
            weight_push=(
                None if ctx.wahoo is None else ctx.wahoo.weight_push_service()
            ),
            intervals_mirror=ctx.garmin.intervals_mirror(),
        )

    def executor() -> sync_executor.SyncJobExecutor:
        """Create one dispatcher with the shared historical sync policy."""
        job_owners: dict[str, sync_executor.ProviderJobOwner] = {
            GARMIN_ID: sync_executor.PerJobOwner(garmin),
        }
        return sync_executor.SyncJobExecutor(
            job_owners=job_owners,
            historical_sync=historical_owner(),
            outcome_service=ctx.sync_job_queue.outcome_service(),
            all_sync_days=all_sync_days,
        )

    return SyncJobExecutionServices(executor)


def provider_configured_checks(ctx: AppContext) -> dict[str, Callable[[], bool]]:
    """Return each read provider's live "has the settings it needs" check."""
    return {GARMIN_ID: lambda: bool(ctx.garmin.sync_service().configured())}


def configured_for_job(
    checks: Mapping[str, Callable[[], bool]], job_type: str
) -> tuple[str, ...]:
    """Return the configured providers that accept the job type, in table order."""
    registry = DEFAULT_PROVIDER_REGISTRY
    return tuple(
        provider_id
        for provider_id in registry.ids()
        if registry.supports_job(provider_id, job_type)
        and provider_id in checks
        and checks[provider_id]()
    )
