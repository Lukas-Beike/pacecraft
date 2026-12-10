"""Authorize the structured undo tool (undo_training_change)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.coach.authorization import (
    MCP_TURN_PREFIX,
    authorized_operations,
    require_coach_scope,
)
from backend.coach.mcp_undo import McpUndoService
from backend.errors import STRUCTURED_AUTHORIZATION_ERROR, AppError
from backend.history.undo_service import HistoryUndoService


class CoachUndoToolService:
    """Own the Coach authorization and the preview or apply of one undo."""

    def __init__(
        self,
        history_undo_service: Callable[[], HistoryUndoService],
        mcp_undo: Callable[[], McpUndoService] | None = None,
    ) -> None:
        self._mcp_undo = mcp_undo
        self._history_undo_service = history_undo_service

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        intent: dict[str, Any],
        session_csrf_hash: str,
    ) -> dict[str, Any] | None:
        if name != "undo_training_change":
            return None
        if name not in authorized_operations(intent):
            raise AppError(
                403, STRUCTURED_AUTHORIZATION_ERROR, reason="intent_scope_denied"
            )
        return self._undo_change(arguments, intent, session_csrf_hash)

    def _undo_change(
        self,
        arguments: dict[str, Any],
        intent: dict[str, Any],
        session_csrf_hash: str,
    ) -> dict[str, Any]:
        change_id = str(arguments.get("change_id") or "").strip()
        if session_csrf_hash.startswith(MCP_TURN_PREFIX) and self._mcp_undo:
            # A Schreibend MCP credential undoes its own changes (#4597).
            if not arguments.get("turn_id"):
                require_coach_scope(intent, f"change:{change_id}")
            return self._mcp_undo().undo(arguments, session_csrf_hash)
        require_coach_scope(intent, f"change:{change_id}")
        preview = self._history_undo_service().preview(change_id)
        # Undoing a creation deletes the record for good (an undo cannot be
        # undone), so only the athlete's confirmation of the card runs it.
        deletes_record = (preview.get("change") or {}).get("action") == "create"
        if arguments.get("apply") and not deletes_record:
            payload = {
                "change_id": change_id,
                "expected_current_hash": (
                    preview.get("proposal", {})
                    .get("payload", {})
                    .get("expected_current_hash")
                    or preview.get("undo_target_hash")
                    or ""
                ),
            }
            result = self._history_undo_service().apply(payload)
            # The service result carries the status ("undone").
            return {"ok": True, "change": preview.get("change"), **result}
        # No chat card is stored any more (#4404): the preview stays a preview.
        preview.pop("proposal", None)
        return {
            "ok": True,
            **preview,
            **({"confirmation_required": True} if deletes_record else {}),
        }
