"""Authorize and execute the Coach's explicit synchronization tools."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from backend.coach.authorization import authorized_operations, require_coach_scope
from backend.errors import STRUCTURED_AUTHORIZATION_ERROR, AppError
from backend.sync.commands import ProviderRefreshCommandService
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
from backend.sync.queue import SyncJobQueueService

# The providers Anbindungen offers a full resync for, as its routes do.
_FULL_RESYNC_PROVIDERS = frozenset(
    str(provider) for _path, provider in DEFAULT_PROVIDER_REGISTRY.full_resync_routes()
)


class CoachSyncToolService:
    """Own authorization and effects for the Coach sync commands: the Garmin
    refresh and the state of a job it queued (#4866)."""

    def __init__(
        self,
        queue: SyncJobQueueService,
        provider_refresh: ProviderRefreshCommandService,
        *,
        full_resync: Any = None,
        operation_id: Callable[[], str] = lambda: "",
    ) -> None:
        # Anbindungen's full resync (#3960).
        self._full_resync = full_resync
        self._operation_id = operation_id
        self._queue = queue
        self._provider_refresh = provider_refresh

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        intent: dict[str, Any],
        sync_job_ids: list[str],
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any] | None:
        if name == "get_sync_job":
            job_id = str(arguments.get("job_id") or "").strip()
            if job_id not in sync_job_ids:
                require_coach_scope(intent, f"sync_job:{job_id}")
            return {"ok": True, "job": self._queue.state(job_id)}
        if name == "start_provider_refresh":
            return self._start_provider_refresh(
                arguments, intent, sync_job_ids, cancel_event
            )
        return None

    def _start_provider_refresh(
        self,
        arguments: dict[str, Any],
        intent: dict[str, Any],
        sync_job_ids: list[str],
        cancel_event: threading.Event | None,
    ) -> dict[str, Any]:
        if "start_provider_refresh" not in authorized_operations(intent):
            raise AppError(
                403, STRUCTURED_AUTHORIZATION_ERROR, reason="intent_scope_denied"
            )
        provider = str(intent.get("target_system") or "")
        require_coach_scope(intent, f"{provider}_refresh")
        if arguments.get("full_resync") is True:
            return self._start_full_resync(provider)
        result = self._provider_refresh.start(
            provider, arguments, cancel_event=cancel_event
        )
        if result.get("status") == "queued":
            sync_job_ids.append(result["sync_job_id"])
        return result

    def _start_full_resync(self, provider: str) -> dict[str, Any]:
        """The confirmed full resync of Anbindungen, in the background (#3960).

        It reads only and keeps the existing data; a run in progress is
        returned instead of a second one, as the route does.
        """
        if provider not in _FULL_RESYNC_PROVIDERS or self._full_resync is None:
            raise AppError(
                400,
                "Ein vollständiger Resync ist nur für Garmin möglich.",
                reason="invalid_job_request",
            )
        result = self._full_resync.start(provider, self._operation_id())
        return {"ok": True, **result}
