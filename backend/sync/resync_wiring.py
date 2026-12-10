"""Build the full Garmin resync (#2101).

Every service reads the live configuration, database and domain owners from the
application context when it is built. Garmin is the one provider Pacecraft
reads, so it is the one provider with a full resync (#4866).
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from backend.app.context import AppContext
from backend.canonical.vocabulary import GARMIN_ID
from backend.errors import AppError
from backend.runtime import clock as runtime_clock
from backend.sync.full_resync import (
    FULL_RESYNC_LABEL,
    FullProviderResyncService,
    FullResyncHandler,
    FullResyncOperationJournal,
    FullResyncRuns,
    FullResyncStateStore,
)
from backend.sync.garmin_service import GarminSyncService
from backend.sync.gates import ProviderResyncGate
from backend.sync.observation import SyncOperationObserver
from backend.sync.provider_table import GARMIN_NOT_CONFIGURED_MESSAGE


class GarminFullResync:
    """Full Garmin resync over the complete sync window.

    A contended run is a failed resync; a partial read is returned as such, so
    the state does not record it as complete.
    """

    def __init__(
        self, *, garmin_service: GarminSyncService, all_sync_days: int
    ) -> None:
        self._garmin_service = garmin_service
        self._all_sync_days = all_sync_days

    def configured(self) -> bool:
        return self._garmin_service.configured()

    def not_configured_error(self) -> AppError:
        return AppError(503, GARMIN_NOT_CONFIGURED_MESSAGE, reason="not_configured")

    def run(
        self, operation_id: str, _observer: SyncOperationObserver
    ) -> dict[str, Any]:
        result = self._garmin_service.sync(
            days=self._all_sync_days,
            operation_id=operation_id,
            reason=FULL_RESYNC_LABEL,
        )
        status = result.get("status")
        if status == "not_configured":
            raise self.not_configured_error()
        if status == "already_running":
            raise AppError(
                409,
                "Die Garmin-Synchronisierung läuft bereits. Bitte warten.",
                reason="already_running",
            )
        return result


def full_resync_handlers(
    *, garmin_service: GarminSyncService, all_sync_days: int
) -> dict[str, FullResyncHandler]:
    """Map each provider with a full resync to its handler."""
    return {
        GARMIN_ID: GarminFullResync(
            garmin_service=garmin_service, all_sync_days=all_sync_days
        ),
    }


@dataclass(frozen=True)
class ProviderResyncServices:
    full_resync_service: Callable[[], FullProviderResyncService]


def build_provider_resync(
    ctx: AppContext,
    *,
    garmin_resync_gate: ProviderResyncGate,
    all_sync_days: int,
) -> ProviderResyncServices:
    """The full provider resync over the live owners.

    The composition root passes the Garmin resync gate and the length of the
    full sync window. The run registry is shared, so every full resync service
    sees the runs in flight.
    """
    resync_runs = FullResyncRuns()

    def full_resync_service() -> FullProviderResyncService:
        """Full provider resynchronization over the current service owners."""
        observer = ctx.provider_sync.operation_observer()
        gates: dict[str, ProviderResyncGate] = {GARMIN_ID: garmin_resync_gate}
        handlers = full_resync_handlers(
            garmin_service=ctx.garmin.sync_service(), all_sync_days=all_sync_days
        )
        return FullProviderResyncService(
            handlers,
            FullResyncStateStore(ctx.database(), ctx.key_values),
            FullResyncOperationJournal(
                observer,
                ctx.logger,
                ctx.redactor.redact_text,
                runtime_clock.utc_now,
                time.perf_counter,
                lambda: uuid.uuid4().hex,
            ),
            gates=gates,
            runs=resync_runs,
        )

    return ProviderResyncServices(full_resync_service)
