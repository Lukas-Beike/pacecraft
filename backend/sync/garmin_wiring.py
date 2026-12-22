"""Build the Garmin synchronization, read and write services (#2101).

Every service reads the live configuration, database and domain owners from the
application context when it is built, so credentials saved in the app apply to
the next call without a restart. Each call returns a fresh service except the
process-wide change check, whose cadence state and 24-hour Personal API token
must outlive each loop pass. Pacecraft reads what the energy and body model
needs and writes only the weights and body fats (#4866); it mirrors recovery
values into its own Intervals.icu fields (#5132).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from backend.app.context import AppContext
from backend.canonical.vocabulary import GARMIN_ID
from backend.errors import AppError
from backend.providers import garmin as garmin_provider
from backend.providers.garmin_personal import GarminPersonalClient
from backend.runtime import clock as runtime_clock
from backend.runtime import events as runtime_events
from backend.sync import garmin, garmin_service
from backend.sync.garmin_body_push import GarminBodyPushService, GarminSdkWriteSession
from backend.sync.garmin_call_counts import GarminCallCounts
from backend.sync.garmin_change_check import GarminChangeCheck
from backend.sync.garmin_intervals_mirror import GarminIntervalsMirror
from backend.sync.garmin_personal_status import sdk_write_ready
from backend.sync.garmin_projection_service import GarminProjectionService
from backend.sync.garmin_service import (
    GarminRemoteReader,
    GarminSyncCoordination,
    GarminSyncLifecycleState,
    GarminSyncService,
    GarminSyncSource,
    GarminTargetedRefreshService,
    shared_garmin_sync_lock,
)
from backend.sync.garmin_snapshot_writer import GarminSnapshotWriter
from backend.sync.garmin_wellness_history import GarminWellnessHistoryService
from backend.sync.gates import RESYNC_RUNNING_REASON
from backend.sync.state import SyncStateRepository
from backend.sync.status import SyncOperationStateWriter


@dataclass(frozen=True)
class GarminServices:
    fixture_loader: Callable[[], garmin.GarminFixtureLoader]
    client_factory: Callable[[], garmin_provider.GarminClientFactory]
    payload_service: Callable[[], garmin.GarminPayloadService]
    sync_state_service: Callable[[], garmin.GarminSyncStateService]
    sdk_write_ready: Callable[[], bool]
    # Mirrors the athlete's entered body days to Garmin Connect (#3403).
    body_push_service: Callable[[], GarminBodyPushService]
    remote_reader: Callable[[], GarminRemoteReader]
    check_stored_login: Callable[[], None]
    change_check: Callable[[], GarminChangeCheck]
    change_personal_client: Callable[[], GarminPersonalClient | None]
    sync_service: Callable[[], GarminSyncService]
    targeted_refresh_service: Callable[[], GarminTargetedRefreshService]
    wellness_history_service: Callable[[], GarminWellnessHistoryService]
    projection_service: Callable[[], GarminProjectionService]
    # Counts one Garmin call (transport, method) for the diagnostics (#4765).
    record_call: Callable[[str, str], None]
    # Mirrors recovery values into Pacecraft's own Intervals.icu fields (#5132).
    intervals_mirror: Callable[[], GarminIntervalsMirror]


@contextmanager
def _non_blocking_garmin_guard(coordination: GarminSyncCoordination) -> Iterator[None]:
    """Hold the resync gate and Garmin's shared lock without waiting for either."""
    with coordination.operation():
        if not coordination.acquire():
            raise AppError(
                503,
                "Die aktuelle Garmin-Synchronisierung ist noch nicht abgeschlossen.",
                reason="provider_busy",
            )
        try:
            yield
        finally:
            coordination.release()


def _datetime_now() -> datetime:
    return datetime.now(UTC)


def _resumable(
    tokens: Any, fixture: Any, factory: Any, write_ready: Callable[[], bool]
) -> bool:
    """The mirror's SDK core (#5132): stored SDK tokens, never a fixture."""
    return (
        tokens is not None
        and tokens.connected()
        and fixture.path() is None
        and factory.available()
        and write_ready()
    )


def _intervals_configured(config: Any) -> bool:
    return bool(config.intervals_api_key and config.intervals_athlete_id)


def build_garmin(
    ctx: AppContext,
    *,
    root: Path,
    earliest_date: date,
    sync_chunk_days: int,
    all_sync_days: int,
    sync_state_repository: Callable[[], SyncStateRepository],
    daily_sync_markers: Callable[[], Any],
    resync_gate: Any,
    lock_wait_seconds: int,
    tokens: Any,
) -> GarminServices:
    """Garmin services over the live context.

    The composition root passes the data root, the history bounds, the sync state
    and daily marker lookups, the Garmin resync gate, the lock wait and the
    token store.
    """
    utc_now = runtime_clock.utc_now
    # One change check and one reader per configuration, so the cadence
    # state and the 24-hour Personal API token outlive each loop pass.
    change_lock = threading.Lock()
    change_check_instance: GarminChangeCheck | None = None
    change_reader: tuple[tuple[Any, Any], GarminRemoteReader] | None = None

    def local_today() -> date:
        return ctx.clock.now().date()

    def snapshot_writer() -> GarminSnapshotWriter:
        return GarminSnapshotWriter(ctx.key_values, lambda: ctx.clock.now().tzinfo)

    def sync_coordination() -> GarminSyncCoordination:
        return GarminSyncCoordination(
            shared_garmin_sync_lock(), resync_gate, wait_seconds=lock_wait_seconds
        )

    def remote_configured(reader: Any) -> Callable[[], bool]:
        """Report a remote reader as configured only while no fixture is active."""
        loader = fixture_loader()
        return lambda: loader.path() is None and reader.configured()

    def fixture_loader() -> garmin.GarminFixtureLoader:
        return garmin.GarminFixtureLoader(
            ctx.config(), root, ctx.clock.now, utc_now, earliest_date, all_sync_days
        )

    def client_factory() -> garmin_provider.GarminClientFactory:
        """The lazy optional Garmin SDK boundary."""
        return garmin_provider.GarminClientFactory()

    def payload_service() -> garmin.GarminPayloadService:
        return garmin.GarminPayloadService(
            ctx.database(), ctx.key_values, sync_state_repository(), local_today
        )

    def sync_state_service() -> garmin.GarminSyncStateService:
        return garmin.GarminSyncStateService(
            ctx.database(),
            ctx.key_values,
            sync_state_repository(),
            daily_sync_markers(),
            ctx.redactor,
            utc_now,
            _datetime_now,
            snapshot_writer=snapshot_writer(),
        )

    def sdk_write_ready_now() -> bool:
        """Whether Garmin can be written: an SDK login, not skipped."""
        with ctx.database().reader() as db:
            return sdk_write_ready(
                ctx.config(), lambda key: ctx.key_values.get(db, key)
            )

    def write_session() -> GarminSdkWriteSession:
        return GarminSdkWriteSession(remote_reader(), fixture_loader(), tokens)

    def body_push_service() -> GarminBodyPushService:
        """The entered body days' Garmin mirror; it opens no connection yet."""
        skinfolds = ctx.athlete.skinfolds()
        return GarminBodyPushService(
            ctx.database(),
            write_session(),
            sync_state_service(),
            skinfolds.body_fat_on,
            sdk_write_ready_now,
            _datetime_now,
        )

    def intervals_mirror() -> GarminIntervalsMirror:
        """The Garmin values' Intervals.icu mirror; it opens no connection yet."""
        return GarminIntervalsMirror(
            ctx.database,
            ctx.provider_transport.intervals_client,
            lambda: _intervals_configured(ctx.config()),
            change_personal_client,
            GarminSdkWriteSession(
                remote_reader(), fixture_loader(), tokens, resume_only=True
            ),
            lambda: _resumable(
                tokens, fixture_loader(), client_factory(), sdk_write_ready_now
            ),
            sync_state_service(),
            ctx.clock.now,
        )

    # One counter for the process: it adds in memory and writes once a minute.
    call_counts = GarminCallCounts(ctx.database, ctx.key_values, _datetime_now)
    record_call = call_counts.record

    def remote_reader() -> GarminRemoteReader:
        """Authenticated Garmin SDK reads, without contacting Garmin."""
        reader = GarminRemoteReader(
            ctx.config(),
            client_factory(),
            sync_state_service(),
            ctx.diagnostic_capture,
            ctx.redactor.redact_text,
            ctx.logger,
            utc_now,
            local_today,
            earliest_date,
            sync_chunk_days,
            all_sync_days,
            garmin_tokens=tokens,
        )
        reader.counting(record_call)
        return reader

    def check_stored_login() -> None:
        """Verify the stored tokens while holding Garmin's sync guard.

        A running sync makes the check report busy. Holding the guard keeps a
        sync from refreshing the same token blob during the login, because a
        lost write-back could force a reconnect.
        """
        if fixture_loader().path() is not None:
            # Fixture mode never reaches the real Garmin SDK, as in the other entry points.
            raise AppError(
                503, "Die Garmin-Testdatei ist aktiv.", reason="check_unsupported"
            )
        try:
            with _non_blocking_garmin_guard(sync_coordination()):
                remote_reader().check_stored_login()
        except AppError as error:
            if error.reason == RESYNC_RUNNING_REASON:
                # A full resync holds the gate; report it like a running sync.
                raise AppError(
                    503,
                    "Eine Garmin-Synchronisierung läuft.",
                    reason="provider_busy",
                ) from error
            raise

    def change_personal_client() -> GarminPersonalClient | None:
        """The Personal API client of the current configuration and database.

        None in fixture mode, which never reaches the real Garmin.
        """
        nonlocal change_reader
        key = (ctx.config(), ctx.database())
        if fixture_loader().path() is not None:
            return None
        with change_lock:
            cached = change_reader
            if cached is None or any(a is not b for a, b in zip(cached[0], key)):
                cached = (key, remote_reader())
                change_reader = cached
        return cached[1].personal_client()

    def change_check() -> GarminChangeCheck:
        """The process-wide light Garmin change check (#2303)."""
        nonlocal change_check_instance
        with change_lock:
            if change_check_instance is None:
                change_check_instance = GarminChangeCheck(
                    personal=change_personal_client,
                    known_activity_ids=lambda days: (
                        payload_service().known_activity_ids(days)
                    ),
                    last_refresh=lambda: daily_sync_markers().last_success(GARMIN_ID),
                    local_now=ctx.clock.now,
                    logger=ctx.logger,
                    store_daytime=lambda day, values: (
                        targeted_refresh_service().store_daytime(day, values)
                    ),
                )
            return change_check_instance

    def sync_service() -> GarminSyncService:
        return garmin_service.GarminSyncService(
            GarminSyncSource(
                fixture_loader(), remote_reader(), earliest_date, local_today
            ),
            payload_service(),
            sync_state_service(),
            SyncOperationStateWriter(
                ctx.database(),
                ctx.key_values,
                runtime_events.STATE_EVENT_BUFFER,
                ctx.redactor.redact_text,
            ),
            ctx.provider_sync.operation_observer(),
            sync_coordination(),
            GarminSyncLifecycleState(
                ctx.database(), ctx.key_values, utc_now, ctx.logger
            ),
            last_success=lambda: daily_sync_markers().last_success(GARMIN_ID),
            now=ctx.clock.now,
        )

    def targeted_refresh_service() -> GarminTargetedRefreshService:
        """Bounded Garmin reads for nutrition, without a full sync."""
        reader = remote_reader()
        return GarminTargetedRefreshService(
            reader=reader,
            database_manager=ctx.database(),
            snapshot_writer=snapshot_writer(),
            payload_service=payload_service(),
            coordination=sync_coordination(),
            utc_now=utc_now,
            configured=remote_configured(reader),
        )

    def wellness_history_service() -> GarminWellnessHistoryService:
        """The one-off, insert-only Garmin wellness history backfill."""
        reader = remote_reader()
        return GarminWellnessHistoryService(
            reader=reader,
            database_manager=ctx.database(),
            snapshot_writer=snapshot_writer(),
            sync_state_repository=sync_state_repository(),
            coordination=sync_coordination(),
            utc_now=utc_now,
            configured=remote_configured(reader),
        )

    def projection_service() -> GarminProjectionService:
        """The public projection over current Garmin state."""
        return GarminProjectionService(
            ctx.config(),
            payload_service(),
            sync_service(),
            sync_state_service(),
            client_factory(),
            ctx.database(),
            ctx.key_values,
            ctx.redactor,
            ctx.clock.now,
        )

    return GarminServices(
        fixture_loader,
        client_factory,
        payload_service,
        sync_state_service,
        sdk_write_ready_now,
        body_push_service,
        remote_reader,
        check_stored_login,
        change_check,
        change_personal_client,
        sync_service,
        targeted_refresh_service,
        wellness_history_service,
        projection_service,
        record_call,
        intervals_mirror,
    )
