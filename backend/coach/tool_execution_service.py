"""Execute the specialized branches of structured Coach tool calls."""

from __future__ import annotations

import threading
from contextlib import nullcontext
from typing import Any

from backend.coach.read_tools import (
    NAMED_FOOD_SOURCES,
    athlete_request_text,
    named_food_sources,
)
from backend.coach.tool_dispatch import CoachToolDispatchService
from backend.coach.tool_specs import (
    EXTERNAL_FOOD_LOOKUP_TOOLS,
    PROFILE_MUTATING_TOOLS,
)
from backend.db.manager import DatabaseManager


class CoachStructuredToolExecutionService:
    """Own tool-specific execution while reusing existing durable state owners."""

    def __init__(
        self,
        database_manager: DatabaseManager,
        tool_dispatch: CoachToolDispatchService,
        profile_mutation_coordinator: Any,
    ) -> None:
        self._profile_mutation_coordinator = profile_mutation_coordinator
        self._database_manager = database_manager
        self._tool_dispatch = tool_dispatch

    def execute(
        self,
        metadata: dict[str, Any],
        *,
        action: dict[str, Any],
        context: dict[str, Any],
        session_csrf_hash: str,
        sync_job_ids: list[str],
        cancel_event: threading.Event | None,
    ) -> dict[str, Any]:
        """Run one tool inside its local transaction."""
        name = metadata["name"]
        arguments = dict(metadata["arguments"])
        # What the athlete's own request names decides, never a model argument
        # (#3080): a food provider asked for.
        if name == "lookup_food":
            named = named_food_sources(athlete_request_text(context))
            arguments = {**arguments, NAMED_FOOD_SOURCES: named}
        local_transaction = name not in {
            "start_provider_refresh",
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
        with coordinator, transaction:
            return self._tool_dispatch.execute(
                name,
                arguments,
                intent=action,
                session_csrf_hash=session_csrf_hash,
                sync_job_ids=sync_job_ids,
                cancel_event=cancel_event,
            )
