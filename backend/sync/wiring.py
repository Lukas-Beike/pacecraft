"""Build the sync persistence, status, queue, worker and command services (#2101).

Every service reads the live configuration, database and domain owners from the
application context when it is used, so a configuration change or a restore
applies without a restart.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from backend.app.context import AppContext
from backend.canonical.vocabulary import GARMIN_ID
from backend.runtime import clock as runtime_clock
from backend.runtime import events as runtime_events
from backend.sync import freshness, job_outcomes, jobs, observation, queue, refresh
from backend.sync import worker as sync_worker
from backend.sync.commands import (
    GarminSynchronousRefresh,
    ProviderRefreshCommandService,
    SynchronousRefresh,
)
from backend.sync.daily import DailySyncMarkerService
from backend.sync.gates import resetting_providers
from backend.sync.state import SyncStateRepository

PROVIDER_REFRESH_RETRY_BASE_SECONDS = 15 * 60
PROVIDER_REFRESH_RETRY_MAX_SECONDS = 6 * 60 * 60
SYNC_JOB_RETRY_BASE_SECONDS = 15 * 60
SYNC_JOB_RETRY_MAX_SECONDS = 6 * 60 * 60
SYNC_JOB_POLL_SECONDS = 1.0


@dataclass(frozen=True)
class SyncWindow:
    """The history bounds the executor, the schedulers and the Coach refreshes share."""

    sync_period_defaults: Mapping[str, int]
    all_sync_days: int
    sync_chunk_days: int
    sync_earliest_date: date


@dataclass(frozen=True)
class SyncPersistenceServices:
    state_repository: Callable[[], SyncStateRepository]
    daily_markers: Callable[[], DailySyncMarkerService]


@dataclass(frozen=True)
class ProviderSyncServices:
    refresh_tracker: Callable[[], refresh.ProviderRefreshTracker]
    operation_observer: Callable[[], observation.SyncOperationObserver]
    freshness_service: Callable[[], freshness.ProviderFreshnessService]


@dataclass(frozen=True)
class SyncJobQueueServices:
    store: Callable[[], jobs.SyncJobStore]
    service: Callable[[], queue.SyncJobQueueService]
    outcome_service: Callable[[], job_outcomes.SyncJobOutcomeService]


@dataclass(frozen=True)
class SyncWorkerServices:
    create: Callable[[], sync_worker.SyncJobWorker]


@dataclass(frozen=True)
class SyncCommandServices:
    provider_refresh: Callable[[], ProviderRefreshCommandService]


def _utc_datetime() -> datetime:
    return datetime.now(UTC)


def build_sync_persistence(ctx: AppContext) -> SyncPersistenceServices:
    """Fresh persistence services bound to the current manager and athlete clock."""
    utc_now = runtime_clock.utc_now

    def state_repository() -> SyncStateRepository:
        return SyncStateRepository(ctx.database(), ctx.key_values, utc_now)

    def daily_markers() -> DailySyncMarkerService:
        return DailySyncMarkerService(ctx.database(), ctx.key_values, ctx.clock.now)

    return SyncPersistenceServices(state_repository, daily_markers)


def build_provider_sync(ctx: AppContext) -> ProviderSyncServices:
    """The shared refresh tracker, its observer and the freshness projection."""
    event_buffer = runtime_events.STATE_EVENT_BUFFER

    def refresh_tracker() -> refresh.ProviderRefreshTracker:
        return refresh.PROVIDER_REFRESH_TRACKER_CACHE.get(
            ctx.database(),
            event_buffer,
            _utc_datetime,
            ctx.ids,
            retention_days=freshness.PROVIDER_REFRESH_RETENTION_DAYS,
            max_rows=freshness.PROVIDER_REFRESH_MAX_ROWS,
            retry_base_seconds=PROVIDER_REFRESH_RETRY_BASE_SECONDS,
            retry_max_seconds=PROVIDER_REFRESH_RETRY_MAX_SECONDS,
        )

    def operation_observer() -> observation.SyncOperationObserver:
        return observation.SyncOperationObserver(
            refresh_tracker(), ctx.maintenance, ctx.logger
        )

    def freshness_service() -> freshness.ProviderFreshnessService:
        return freshness.ProviderFreshnessService(
            ctx.config(), ctx.database(), ctx.key_values, _utc_datetime
        )

    return ProviderSyncServices(refresh_tracker, operation_observer, freshness_service)


def build_sync_job_queue(
    ctx: AppContext,
    *,
    all_sync_days: int,
    daily_sync_markers: Callable[[], DailySyncMarkerService],
) -> SyncJobQueueServices:
    """Fresh job store and queue projections over the shared event and wake owners."""
    event_buffer = runtime_events.STATE_EVENT_BUFFER
    utc_now = runtime_clock.utc_now
    wake_event = sync_worker.shared_sync_job_wake_event

    def store() -> jobs.SyncJobStore:
        return jobs.SyncJobStore(
            ctx.database(),
            utc_now,
            ctx.ids,
            held_providers=resetting_providers,
        )

    def service() -> queue.SyncJobQueueService:
        return queue.SyncJobQueueService(
            store(),
            event_buffer,
            ctx.maintenance,
            wake_event(),
            all_sync_days,
            daily_sync_markers(),
        )

    def outcome_service() -> job_outcomes.SyncJobOutcomeService:
        return job_outcomes.SyncJobOutcomeService(
            store(),
            event_buffer,
            wake_event(),
            ctx.redactor.redact_text,
            ctx.logger,
            _utc_datetime,
            SYNC_JOB_RETRY_BASE_SECONDS,
            SYNC_JOB_RETRY_MAX_SECONDS,
        )

    return SyncJobQueueServices(store, service, outcome_service)


def build_sync_worker(
    ctx: AppContext, *, executor: Callable[[], Any]
) -> SyncWorkerServices:
    """The unstarted worker over the queue store, the executor and the wake event."""

    def create() -> sync_worker.SyncJobWorker:
        store = ctx.sync_job_queue.store()
        return sync_worker.SyncJobWorker(
            store,
            executor(),
            ctx.maintenance,
            SYNC_JOB_POLL_SECONDS,
            wake_event=sync_worker.shared_sync_job_wake_event(),
            requeue_unowned=store.requeue_unowned_running,
        )

    return SyncWorkerServices(create)


def build_sync_commands(
    ctx: AppContext,
    *,
    synchronous_refreshes: Callable[[], Mapping[str, SynchronousRefresh]],
) -> SyncCommandServices:
    """Fresh command services over the shared sync owners.

    The composition root passes the inline refreshes, so this domain imports
    neither the executor wiring nor Coach.
    """

    def provider_refresh() -> ProviderRefreshCommandService:
        return ProviderRefreshCommandService(
            ctx.sync_job_queue.service(), synchronous_refreshes(), lambda _job: None
        )

    return SyncCommandServices(provider_refresh)


def coach_synchronous_refreshes(
    ctx: AppContext, window: SyncWindow
) -> dict[str, SynchronousRefresh]:
    """Return the inline refresh a waiting MCP request runs (Garmin only)."""
    return {
        GARMIN_ID: GarminSynchronousRefresh(
            ctx.garmin.sync_service(), window.all_sync_days
        ),
    }
