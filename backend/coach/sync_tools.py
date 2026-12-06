"""Authorize and execute the Coach's explicit synchronization tools."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from backend.canonical.vocabulary import ProviderId
from backend.coach.authorization import authorized_operations, require_coach_scope
from backend.errors import STRUCTURED_AUTHORIZATION_ERROR, AppError
from backend.sync.authority import PlanningAuthorityService
from backend.sync.commands import ProviderRefreshCommandService
from backend.sync.plan_commands import PlanPushCommandService
from backend.sync.plan_repair import PlanRepairManifestService
from backend.sync.plan_selection import StructuredPlanSyncService
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
from backend.sync.queue import SyncJobQueueService

# The providers Anbindungen offers a full resync for, as its routes do.
_FULL_RESYNC_PROVIDERS = frozenset(
    str(provider) for _path, provider in DEFAULT_PROVIDER_REGISTRY.full_resync_routes()
)


class CoachSyncToolService:
    """Own authorization and effects for the Coach sync commands."""

    def __init__(
        self,
        queue: SyncJobQueueService,
        authority: PlanningAuthorityService,
        plan_sync: StructuredPlanSyncService,
        plan_repair: PlanRepairManifestService,
        plan_push: PlanPushCommandService,
        provider_refresh: ProviderRefreshCommandService,
        *,
        full_resync: Any = None,
        operation_id: Callable[[], str] = lambda: "",
    ) -> None:
        # Anbindungen's full resync (#3960).
        self._full_resync = full_resync
        self._operation_id = operation_id
        self._queue = queue
        self._authority = authority
        self._plan_sync = plan_sync
        self._plan_repair = plan_repair
        self._plan_push = plan_push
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
        if name == "start_intervals_plan_sync":
            return self._start_plan_sync(arguments, intent, sync_job_ids)
        if name == "push_strength_to_garmin":
            return self._push_strength_to_garmin(arguments, intent, sync_job_ids)
        if name == "get_sync_job":
            job_id = str(arguments.get("job_id") or "").strip()
            if job_id not in sync_job_ids:
                require_coach_scope(intent, f"sync_job:{job_id}")
            return {"ok": True, "job": self._queue.state(job_id)}
        if name == "sync_competitions":
            return self._sync_competitions(arguments, intent, sync_job_ids)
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
                "Ein vollständiger Resync ist nur für Garmin und Wahoo möglich.",
                reason="invalid_job_request",
            )
        result = self._full_resync.start(provider, self._operation_id())
        return {"ok": True, **result}

    def _start_plan_sync(
        self, arguments: dict[str, Any], intent: dict[str, Any], sync_job_ids: list[str]
    ) -> dict[str, Any]:
        if (
            "start_intervals_plan_sync" not in authorized_operations(intent)
            or intent.get("target_system") != ProviderId.INTERVALS
        ):
            raise AppError(
                403, STRUCTURED_AUTHORIZATION_ERROR, reason="intent_scope_denied"
            )
        entries = arguments.get("entries")
        if "repair" in arguments and type(arguments["repair"]) is not bool:
            raise AppError(
                400, "repair muss ein Boolean sein.", reason="invalid_job_request"
            )
        if arguments.get("repair"):
            prepared = self._plan_repair.prepare(arguments, intent)
            for scope_group in prepared.required_scope_groups:
                require_coach_scope(intent, *scope_group)
            manifest = self._plan_repair.execute(prepared)
            return self._plan_sync.report_skips(
                self._plan_push.enqueue(
                    manifest,
                    sync_job_ids,
                    reason=str(arguments.get("reason") or "Coach-Reparatur"),
                    repair=True,
                ),
                manifest,
            )
        prepared = self._plan_sync.prepare(entries, intent)
        for scope_group in prepared.required_scope_groups:
            require_coach_scope(intent, *scope_group)
        return self._plan_sync.execute(
            prepared,
            sync_job_ids,
            reason=str(arguments.get("reason") or "Coach-Anfrage"),
        )

    def _push_strength_to_garmin(
        self, arguments: dict[str, Any], intent: dict[str, Any], sync_job_ids: list[str]
    ) -> dict[str, Any]:
        """Queue the approved Garmin push; entries come from the card."""
        if (
            "push_strength_to_garmin" not in authorized_operations(intent)
            or intent.get("target_system") != ProviderId.GARMIN
        ):
            raise AppError(
                403, STRUCTURED_AUTHORIZATION_ERROR, reason="intent_scope_denied"
            )
        require_coach_scope(intent, "garmin_sync")
        entries = arguments.get("entries")
        valid = isinstance(entries, list) and all(
            isinstance(entry, dict)
            and (
                entry.get("remove") is True
                or len(str(entry.get("expected_payload_hash") or "")) == 64
            )
            for entry in entries
        )
        if not valid or not entries:
            raise AppError(409, "Die freigegebene Garmin-Auswahl fehlt.")
        return self._plan_push.enqueue(
            entries,
            sync_job_ids,
            reason=str(arguments.get("reason") or "Coach-Anfrage"),
            provider=ProviderId.GARMIN.value,
        )

    def _sync_competitions(
        self, arguments: dict[str, Any], intent: dict[str, Any], sync_job_ids: list[str]
    ) -> dict[str, Any]:
        if (
            "sync_competitions" not in authorized_operations(intent)
            or intent.get("target_system") != ProviderId.INTERVALS
        ):
            raise AppError(
                403,
                "Die strukturierte Coach-Autorisierung erlaubt diesen Sync nicht.",
                reason="intent_scope_denied",
            )
        require_coach_scope(intent, "local_competitions")
        approval_manifest = arguments.get("_approval_manifest")
        if not isinstance(approval_manifest, list):
            raise AppError(409, "Für den Wettkampf-Sync fehlt die bestätigte Vorschau.")
        manifest = (
            self._authority.verify_competition_manifest(approval_manifest)
            if intent.get("mcp_full") is True
            else self._authority.mark_competitions_authoritative(approval_manifest)
        )
        if not isinstance(manifest, list):
            raise AppError(500, "Die bestätigte Wettkampf-Vorschau ist ungültig.")
        job = self._queue.enqueue(
            ProviderId.INTERVALS.value,
            "competition_push",
            {
                "reason": str(arguments.get("reason") or "Bestätigter Coach-Auftrag"),
                "approval_manifest": manifest,
            },
            requested_by="coach",
        )
        sync_job_ids.append(job["id"])
        return {"ok": True, "status": "queued", "sync_job_id": job["id"]}
