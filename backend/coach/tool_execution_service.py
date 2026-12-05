"""Execute the specialized branches of structured Coach tool calls."""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import nullcontext
from typing import Any

from backend.activities.hr_cap import without_cap_origins
from backend.coach.activity_read_tools import NAMED_ACTIVITY_ID, named_activity_id
from backend.coach.adaptive_apply import (
    MCP_ILLNESS_ACTION,
    CoachAdaptiveApplyService,
)
from backend.coach.clarification import CoachClarificationService
from backend.coach.proposal_creation import CoachProposalCreationService
from backend.coach.read_tools import (
    NAMED_FOOD_SOURCES,
    athlete_request_text,
    named_food_sources,
)
from backend.coach.tool_dispatch import CoachToolDispatchService
from backend.coach.tool_specs import (
    EXTERNAL_FOOD_LOOKUP_TOOLS,
    PLAN_CHECKED_TOOLS,
    PROFILE_MUTATING_TOOLS,
    SELF_GUARDED_TOOLS,
)
from backend.coach.training_patch import CoachTrainingPatchService
from backend.db.manager import DatabaseManager
from backend.db.repositories import KeyValueRepository
from backend.planning.plan_guard_service import (
    PLAN_FINDINGS_ARGUMENT,
    PlanGuardService,
)


class CoachStructuredToolExecutionService:
    """Own tool-specific execution while reusing existing durable state owners."""

    def __init__(
        self,
        database_manager: DatabaseManager,
        key_values: KeyValueRepository,
        clarification: CoachClarificationService,
        training_patch: CoachTrainingPatchService,
        proposal_creation: CoachProposalCreationService,
        tool_dispatch: CoachToolDispatchService,
        profile_mutation_coordinator: Any,
        plan_guard: Callable[[], PlanGuardService] | None = None,
        adaptive_apply: Callable[[], CoachAdaptiveApplyService] | None = None,
    ) -> None:
        self._adaptive_apply = adaptive_apply
        self._plan_guard = plan_guard
        self._profile_mutation_coordinator = profile_mutation_coordinator
        self._database_manager = database_manager
        self._key_values = key_values
        self._clarification = clarification
        self._training_patch = training_patch
        self._proposal_creation = proposal_creation
        self._tool_dispatch = tool_dispatch

    def execute(self, metadata: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        """Run one tool; plan writes are checked, blocked on illness, else noted."""
        name = metadata["name"]
        if (
            name not in PLAN_CHECKED_TOOLS
            or name in SELF_GUARDED_TOOLS
            or self._plan_guard is None
        ):
            return self._execute_tool(metadata, **kwargs)
        guard = self._plan_guard()
        arguments = dict(metadata["arguments"])
        accepted = arguments.pop(PLAN_FINDINGS_ARGUMENT, None)
        accepted = accepted if isinstance(accepted, list) else []
        with self._database_manager.unit_of_work():
            before = guard.findings()
            result = self._execute_tool({**metadata, "arguments": arguments}, **kwargs)
            notes = guard.verify(before, accepted)
        return {**result, "plan_check_notes": notes} if notes else result

    def check_mcp_sync(
        self, name: str, arguments: dict[str, Any], action: dict[str, Any]
    ) -> None:
        """Refuse a full MCP credential's sync past its bounds before its cap is
        spent; its run binds the stored state and checks them again (#4402)."""
        # Nothing is kept from this check: the run binds its own turn.
        self._proposal_creation.prepare_remote_write(
            name,
            arguments,
            action,
            conversation_id="mcp",
            client_turn_id="mcp",
            session_csrf_hash="mcp",
            card=False,
        )

    def check_mcp_illness(
        self, arguments: dict[str, Any], action: dict[str, Any]
    ) -> None:
        """Refuse a full MCP replan apply whose illness decision does not match
        the latest preview before its caps are spent; its run checks again (#4432)."""
        if self._adaptive_apply is not None:
            self._adaptive_apply().check_mcp_illness(
                arguments, action.get(MCP_ILLNESS_ACTION)
            )

    def _execute_tool(
        self,
        metadata: dict[str, Any],
        *,
        action: dict[str, Any],
        context: dict[str, Any],
        conversation_id: str,
        client_turn_id: str,
        session_csrf_hash: str,
        sync_job_ids: list[str],
        cancel_event: threading.Event | None,
    ) -> dict[str, Any]:
        name = metadata["name"]
        # The server derives a cap's origin; a Coach or MCP claim is dropped (#4523).
        arguments = without_cap_origins(metadata["arguments"])
        # What the athlete's own request names decides, never a model argument
        # (#3080): a food provider asked for, the session to analyse.
        if name == "lookup_food":
            named = named_food_sources(athlete_request_text(context))
            arguments = {**arguments, NAMED_FOOD_SOURCES: named}
        if name == "get_activity_details":
            session = named_activity_id(athlete_request_text(context))
            arguments = {**arguments, NAMED_ACTIVITY_ID: session}
        local_transaction = name not in {
            "start_provider_refresh",
            "apply_adaptive_replan",
            # A connection check may wait 45 s for the provider (#3960).
            "check_provider_connection",
            *EXTERNAL_FOOD_LOOKUP_TOOLS,
        }
        transaction = (
            self._database_manager.unit_of_work()
            if local_transaction
            else nullcontext()
        )
        coordinator = (
            self._profile_mutation_coordinator
            if name in PROFILE_MUTATING_TOOLS
            else nullcontext()
        )
        with coordinator, transaction as db:
            if name == "clarify_coach_request":
                return self._clarification.save_question(arguments, context)
            if name == "cancel_coach_request":
                self._key_values.set(db, "coach_pending_request", "null")
                return {"ok": True, "status": "cancelled"}
            if name == "apply_training_patch":
                return self._training_patch.apply(arguments, action)
            extras: dict[str, Any] = {}
            if (
                action.get("intent") == "remote_sync"
                and (action.get("request") or {}).get("remote_write") is True
            ):
                binding = {
                    "conversation_id": conversation_id,
                    "client_turn_id": client_turn_id,
                    "session_csrf_hash": session_csrf_hash,
                }
                # The athlete's named sync is the approval (#2342); only an
                # explicit Garmin removal, or a retry of one, still asks on a card.
                if self._proposal_creation.removes_garmin_workouts(
                    name, arguments, action
                ):
                    proposal = self._proposal_creation.create_remote_write(
                        name, arguments, action, **binding
                    )
                    return {**proposal, "ok": True, "status": "approval_required"}
                prepared = self._proposal_creation.prepare_remote_write(
                    name, arguments, action, **binding, card=False
                )
                accepted = arguments.get(PLAN_FINDINGS_ARGUMENT)
                arguments = prepared["payload"]["arguments"]
                if accepted is not None:
                    arguments = {**arguments, PLAN_FINDINGS_ARGUMENT: accepted}
                action = prepared["payload"]["intent"]
                extras = prepared["receipt"]
            result = self._tool_dispatch.execute(
                name,
                arguments,
                intent=action,
                conversation_id=conversation_id,
                client_turn_id=client_turn_id,
                session_csrf_hash=session_csrf_hash,
                sync_job_ids=sync_job_ids,
                cancel_event=cancel_event,
            )
            return {**result, **extras} if extras else result
