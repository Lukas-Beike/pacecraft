"""Prepare structured Coach tool arguments and action scopes for execution."""

from __future__ import annotations

from typing import Any

from backend.coach.dialogue_action import CoachDialogueActionService
from backend.coach.outcomes import unresolved_coach_steps
from backend.errors import AppError
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY


class CoachStructuredToolPreparationService:
    """Bind structured tool actions to authorization and current local state."""

    def __init__(
        self,
        dialogue_action: CoachDialogueActionService,
        read_only_tools: frozenset[str],
    ) -> None:
        self._dialogue_action = dialogue_action
        self._read_only_tools = read_only_tools

    def prepare(
        self,
        metadata: dict[str, Any],
        command_receipts: list[dict[str, Any]],
        *,
        question: str,
        cancelled: bool,
        context: dict[str, Any],
        allow_mutations: bool,
        paused: bool = False,
    ) -> dict[str, Any]:
        name = metadata["name"]
        arguments = metadata["arguments"]
        action = metadata["action"]
        if self._request_is_paused(name, question, cancelled, paused):
            raise AppError(
                409,
                "Der Auftrag wartet auf deine Antwort oder wurde abgebrochen.",
                reason="request_paused",
            )
        if name not in self._read_only_tools:
            action = self._dialogue_action.classify(
                name, arguments, context, allow_mutations=allow_mutations
            )
        if self._has_unresolved_steps_before_remote_write(
            name, action, command_receipts
        ):
            raise AppError(
                409,
                "Vor der Synchronisierung muss der fehlgeschlagene lokale Schritt abgeschlossen werden.",
                reason="request_dependency",
            )
        target = action.get("target_system")
        if name == "start_provider_refresh" and self._waits_for_completion(target):
            arguments["_wait_for_completion"] = True
        if name == "get_sync_job":
            action["authorization_scope"] = [
                "sync_job:" + str(arguments.get("job_id") or "")
            ]
        if name in {"delete_nutrition_template", "log_nutrition_template"}:
            action["authorization_scope"].append(
                "nutrition_template:" + str(arguments.get("id") or "")
            )
            action["request"]["scope"].append(
                "nutrition_template:" + str(arguments.get("id") or "")
            )
        return action

    def _waits_for_completion(self, target: Any) -> bool:
        """Return whether the target's descriptor makes a Coach refresh wait."""
        return (
            target in DEFAULT_PROVIDER_REGISTRY.coach_refresh_targets()
            and DEFAULT_PROVIDER_REGISTRY.get(target).coach_waits_for_completion
        )

    def _request_is_paused(
        self, name: str, question: str, cancelled: bool, paused: bool
    ) -> bool:
        pause_requested = question or cancelled or paused
        return bool(pause_requested and name not in self._read_only_tools)

    def _has_unresolved_steps_before_remote_write(
        self,
        name: str,
        action: dict[str, Any],
        command_receipts: list[dict[str, Any]],
    ) -> bool:
        if not (action.get("request") or {}).get("remote_write"):
            return False
        return any(
            entry["tool"] != name and entry["tool"] not in self._read_only_tools
            for entry in unresolved_coach_steps(command_receipts)
        )
