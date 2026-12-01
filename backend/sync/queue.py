"""Control-plane operations for persistent sync jobs."""

from __future__ import annotations

import builtins
import threading
import time
from typing import Any

from backend.errors import AppError
from backend.runtime.events import StateEventBuffer
from backend.runtime.maintenance import MaintenanceGate
from backend.sync.daily import DailySyncMarkerService
from backend.sync.jobs import (
    JOB_TYPES,
    SYNC_JOB_LIST_LIMIT,
    JobValidationError,
    SyncJobInvalidOperationError,
    SyncJobInvalidStateError,
    SyncJobNotFoundError,
    SyncJobStaleApprovalError,
    SyncJobStore,
    normalize_sync_job_request,
)
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY

PRUNE_INTERVAL_SECONDS = 3600.0


class SyncJobQueueService:
    """Expose durable sync-job queue state and explicit queue operations."""

    def __init__(
        self,
        store: SyncJobStore,
        publisher: StateEventBuffer,
        maintenance_gate: MaintenanceGate,
        wake_event: threading.Event,
        all_sync_days: int,
        daily_sync_markers: DailySyncMarkerService,
    ) -> None:
        self._store = store
        self._publisher = publisher
        self._maintenance_gate = maintenance_gate
        self._wake_event = wake_event
        self._all_sync_days = all_sync_days
        self._daily_sync_markers = daily_sync_markers
        self._last_prune: float | None = None

    def state(self, job_id: str) -> dict[str, Any]:
        """Return one job or the existing localized not-found error."""
        job = self._store.state(job_id)
        if not job:
            raise AppError(
                404,
                "Synchronisationsjob nicht gefunden.",
                reason="sync_job_not_found",
            )
        return job

    def list(self, limit: int = SYNC_JOB_LIST_LIMIT) -> list[dict[str, Any]]:
        return self._store.list(limit)

    def active(self, provider: str, job_type: str = "refresh") -> bool:
        return self._store.active(provider, job_type)

    def prune_finished(self) -> int:
        """Prune old completed jobs, at most once per ``PRUNE_INTERVAL_SECONDS``."""
        now = time.monotonic()
        last = self._last_prune
        if last is not None and now - last < PRUNE_INTERVAL_SECONDS:
            return 0
        self._last_prune = now
        with self._maintenance_gate.operation():
            return self._store.prune_finished()

    def backfill_continued(
        self,
        provider: str,
        end_date: str,
        created_since: str,
        job_type: str = "historical_backfill",
        exclude_job_id: str = "",
    ) -> bool:
        return self._store.has_backfill_continuation(
            provider, end_date, created_since, job_type, exclude_job_id
        )

    def enqueue(
        self,
        provider: str,
        job_type: str = "refresh",
        payload: Any = None,
        *,
        requested_by: str = "system",
        item_operations: builtins.list[dict[str, Any]] | None = None,
        available_at: str | None = None,
        coalesce: bool = False,
    ) -> dict[str, Any]:
        """Validate and persist a job while maintenance drains all side effects."""
        with self._maintenance_gate.operation():
            try:
                envelope = normalize_sync_job_request(
                    provider,
                    job_type,
                    payload,
                    all_sync_days=self._all_sync_days,
                    enforce_period_limit=True,
                )
            except JobValidationError as exc:
                raise AppError(400, str(exc), reason="invalid_job_request") from exc
            try:
                result, created = self._store.enqueue(
                    envelope,
                    requested_by,
                    item_operations,
                    available_at,
                    coalesce=coalesce,
                )
            except SyncJobInvalidOperationError as exc:
                raise AppError(400, str(exc), reason="invalid_job_request") from exc
            if created:
                self._wake_event.set()
                self._publish_created_sync_job(result["id"], result)
            requested = (
                str(requested_by or "system").strip().casefold()[:40] or "system"
            )
            if (
                requested in {"startup", "scheduler"}
                and envelope["type"] == "refresh"
                and envelope["provider"] in DEFAULT_PROVIDER_REGISTRY.daily_marker_ids()
            ):
                self._daily_sync_markers.mark_attempt(envelope["provider"])
            return result

    def resume_interrupted(self) -> int:
        """Make interrupted jobs eligible and wake the worker only when needed."""
        resumed = self._store.resume_interrupted()
        if resumed:
            self._wake_event.set()
        return resumed

    def cancel_queued(
        self, job_ids: builtins.list[str]
    ) -> tuple[int, builtins.list[str]]:
        """Fail the jobs a revoked MCP credential queued that have not started,
        and those still running once they return to the queue (#4402); the
        athlete may retry one explicitly. Returns the count and the running ids."""
        with self._maintenance_gate.operation():
            return self._store.cancel_queued(job_ids, "credential_revoked")

    def resolve(self, job_id: str, payload: Any) -> dict[str, Any]:
        """Explicitly requeue a failed or partial job for another attempt."""
        if (
            not isinstance(payload, dict)
            or str(payload.get("action") or "").strip().casefold() != "retry"
        ):
            raise AppError(
                400,
                "Ein Job kann nur ausdrücklich mit action=retry erneut gestartet werden.",
                reason="invalid_job_resolution",
            )
        # A job of a type that no longer exists (a nutrition export, #4031) is never run again.
        if self.state(job_id).get("type") not in JOB_TYPES:
            raise AppError(
                409,
                "Dieser Job-Typ wird nicht mehr unterstützt.",
                reason="job_type_retired",
            )
        try:
            result = self._store.resolve(job_id)
        except SyncJobNotFoundError as exc:
            raise AppError(
                404,
                "Synchronisationsjob nicht gefunden.",
                reason="sync_job_not_found",
            ) from exc
        except SyncJobStaleApprovalError as exc:
            raise AppError(
                409,
                # Competitions and nutrition share the class; the message names neither (#3891).
                "Die Freigabe ist veraltet. Bitte neu senden.",
                reason="approval_stale",
            ) from exc
        except SyncJobInvalidStateError as exc:
            raise AppError(
                409,
                "Nur fehlgeschlagene oder teilweise Jobs können erneut gestartet werden.",
                reason="invalid_job_resolution",
            ) from exc
        self._wake_event.set()
        return result

    def _publish_created_sync_job(self, job_id: str, result: dict[str, Any]) -> None:
        self._publisher.publish(
            "job",
            {
                "job_id": job_id,
                "provider": result["provider"],
                "type": result["type"],
                "status": result["status"],
                "progress": result["progress"],
            },
        )
