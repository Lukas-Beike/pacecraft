"""Route structured Coach tools to their concrete use-case owners."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from backend.coach.athlete_record_tools import CoachAthleteRecordToolService
from backend.coach.profile_update import CoachProfileUpdateService
from backend.coach.read_tools import CoachReadToolService
from backend.coach.sync_tools import CoachSyncToolService
from backend.coach.tool_specs import SYNC_TOOL_NAMES
from backend.coach.undo_tools import CoachUndoToolService
from backend.errors import AppError


class CoachToolDispatchService:
    """Own routing and unknown-tool projection; domain services own effects."""

    def __init__(
        self,
        read_tools: Callable[[], CoachReadToolService],
        profile_update: Callable[[], CoachProfileUpdateService],
        athlete_records: Callable[[], CoachAthleteRecordToolService],
        sync_tools: Callable[[], CoachSyncToolService],
        undo_tools: CoachUndoToolService,
    ) -> None:
        self._read_tools = read_tools
        self._profile_update = profile_update
        self._athlete_records = athlete_records
        self._sync_tools = sync_tools
        self._undo_tools = undo_tools

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        intent: dict[str, Any],
        session_csrf_hash: str,
        sync_job_ids: list[str],
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        read_result = self._read_tools().execute(name, arguments)
        if read_result is not None:
            return read_result
        if name == "update_profile":
            return self._profile_update().apply(arguments, intent)
        athlete_result = self._athlete_records().execute(name, arguments, intent)
        if athlete_result is not None:
            return athlete_result
        if name in SYNC_TOOL_NAMES:
            sync_result = self._sync_tools().execute(
                name,
                arguments,
                intent=intent,
                sync_job_ids=sync_job_ids,
                cancel_event=cancel_event,
            )
            if sync_result is not None:
                return sync_result
        undo_result = self._undo_tools.execute(
            name, arguments, intent, session_csrf_hash
        )
        if undo_result is not None:
            return undo_result
        raise AppError(400, "Unbekanntes Coach-Werkzeug.", reason="unknown_coach_tool")
