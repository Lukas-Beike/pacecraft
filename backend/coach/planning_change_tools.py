"""Authorize structured Coach planning mutation tools."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.coach.authorization import (
    TRAINING_PLAN_SCOPE_PREFIX,
    authorized_operations,
    scope_values,
)
from backend.errors import STRUCTURED_AUTHORIZATION_ERROR, AppError
from backend.planning.replacement_service import (
    StructuredTrainingPlanReplacementService,
)


class CoachPlanningChangeToolService:
    """Own Coach operation and object-scope checks for plan mutations."""

    def __init__(
        self,
        plan_replacement_service: Callable[
            [], StructuredTrainingPlanReplacementService
        ],
    ) -> None:
        self._plan_replacement_service = plan_replacement_service

    def execute(
        self, name: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any] | None:
        if name != "replace_training_plan":
            return None
        return self._replace_training_plan(arguments, intent)

    def _replace_training_plan(
        self, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        if "replace_training_plan" not in authorized_operations(intent):
            raise AppError(
                403, STRUCTURED_AUTHORIZATION_ERROR, reason="intent_scope_denied"
            )

        selected_plan_ids = self._selected_plan_ids(intent)
        if len(selected_plan_ids) > 1:
            raise AppError(
                400,
                "Ein Planersatz darf nur einen konkret benannten Trainingsplan auswählen.",
                reason="intent_scope_denied",
            )
        if not selected_plan_ids and "local_plan" not in scope_values(intent):
            raise AppError(
                403,
                "Die strukturierte Coach-Autorisierung umfasst diesen Plan nicht.",
                reason="intent_scope_denied",
            )

        return self._plan_replacement_service().replace(
            {
                **arguments,
                "period": intent.get("period"),
                "constraints": (intent.get("request") or {}).get("constraints", []),
            },
            selected_plan_id=selected_plan_ids[0] if selected_plan_ids else None,
        )

    def _selected_plan_ids(self, intent: dict[str, Any]) -> list[str]:
        scope_prefix = TRAINING_PLAN_SCOPE_PREFIX
        return sorted(
            token.split(":", 1)[1]
            for token in scope_values(intent)
            if token.startswith(scope_prefix) and token.split(":", 1)[1]
        )
