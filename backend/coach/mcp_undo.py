"""A Schreibend MCP credential undoes its own changes (#4597).

Two forms of ``undo_training_change``, each a preview and then an apply that
names the preview's digest, so a client never applies blind:

* one change: the history row's source is this credential's (``mcp:<id>``), it
  is no creation (undoing one deletes the record, which stays in the app, D1
  2026-10-23), and it is still its record's latest state;
* one MCP turn: every write of the turn is this credential's and tracked
  (``change_summary.undoable``), as the app's whole-turn undo needs, and the
  turn created no record, which the undo would delete.

A preview creates no Coach proposal and writes nothing.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from backend.coach.authorization import MCP_TURN_PREFIX
from backend.coach.change_receipts import turn_changes
from backend.coach.mcp_snapshots import McpSnapshotStore, turn_snapshots
from backend.coach.service import command_receipt
from backend.coach.turn_undo import CoachTurnUndoService
from backend.db import coach_store
from backend.db.manager import DatabaseManager
from backend.errors import AppError
from backend.history.undo_service import HistoryUndoService

_FOREIGN = "Nur eigene MCP-Änderungen lassen sich über MCP zurücknehmen."
_CREATION = (
    "Das Zurücknehmen einer Neuanlage löscht den Datensatz und bleibt in der "
    "Pacecraft-App; zum Löschen gibt es die benannten Löschwerkzeuge."
)
_NOT_PREVIEWED = "Erst die Vorschau lesen, dann ihren Hash mit apply übergeben."
_TURN_ID = "Ungültiger MCP-Auftrag."


def _digest(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class McpUndoService:
    """Preview and apply the undo of a credential's own changes."""

    def __init__(
        self,
        database_manager: Callable[[], DatabaseManager],
        history_undo_service: Callable[[], HistoryUndoService],
        turn_undo_service: Callable[[], CoachTurnUndoService],
        snapshots: McpSnapshotStore,
    ) -> None:
        self._snapshots = snapshots
        self._database_manager = database_manager
        self._history_undo_service = history_undo_service
        self._turn_undo_service = turn_undo_service

    def undo(self, arguments: dict[str, Any], credential: str) -> dict[str, Any]:
        """``credential`` is ``mcp:<id>``, the source of its history rows."""
        if not credential.startswith(MCP_TURN_PREFIX):
            raise AppError(403, _FOREIGN, reason="mcp_undo_foreign")
        apply = arguments.get("apply") is True
        if arguments.get("turn_id"):
            return self._turn(
                str(arguments["turn_id"]).strip(), credential, apply, arguments
            )
        return self._change(
            str(arguments.get("change_id") or "").strip(), credential, apply, arguments
        )

    def _change(
        self, change_id: str, credential: str, apply: bool, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        service = self._history_undo_service()
        preview = service.preview(change_id)
        change = preview.get("change") or {}
        if change.get("source") != credential:
            raise AppError(403, _FOREIGN, reason="mcp_undo_foreign")
        if change.get("action") == "create":
            raise AppError(409, _CREATION, reason="mcp_undo_creation")
        expected = preview["proposal"]["payload"]["expected_current_hash"]
        # Binds the apply to the state this preview showed, including the
        # state the undo restores, which only a preview names.
        confirm = _digest(
            [credential, change_id, expected, preview.get("undo_target_hash")]
        )
        if not apply:
            return {
                "ok": True,
                "status": "preview",
                "change": change,
                "confirm": confirm,
            }
        if arguments.get("confirm") != confirm:
            raise AppError(409, _NOT_PREVIEWED, reason="mcp_undo_not_previewed")
        result = service.apply(
            {"change_id": change_id, "expected_current_hash": expected}
        )
        return {"ok": True, "change": change, **result}

    def _turn(
        self, turn_id: str, credential: str, apply: bool, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        steps, summary = self._own_turn(turn_id, credential)
        # A turn's undo would delete what it created, as undoing a creation
        # does: that stays in the app (D1, 2026-10-23).
        with self._database_manager().reader() as db:
            creates = self._snapshots.creates(db, turn_snapshots(steps))
        if creates or any(
            isinstance(change, dict) and change.get("action") == "create"
            for change in turn_changes(steps)
        ):
            raise AppError(409, _CREATION, reason="mcp_undo_creation")
        # What the undo restores: the previews of this very turn change no step
        # that writes.
        confirm = _digest(
            [summary.get("labels"), turn_changes(steps), turn_snapshots(steps)]
        )
        if not apply:
            return {
                "ok": True,
                "status": "preview",
                "turn_id": turn_id,
                "labels": summary.get("labels") or [],
                "confirm": confirm,
            }
        if arguments.get("confirm") != confirm:
            raise AppError(409, _NOT_PREVIEWED, reason="mcp_undo_not_previewed")
        return {"ok": True, **self._turn_undo_service().undo(turn_id)}

    def _own_turn(
        self, turn_id: str, credential: str
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """The steps and change summary of an own, tracked, not undone MCP turn."""
        if not turn_id.startswith(MCP_TURN_PREFIX) or len(turn_id) > 120:
            raise AppError(400, _TURN_ID, reason="mcp_undo_turn")
        with self._database_manager().reader() as db:
            row = coach_store.command_row(db, turn_id, "status, receipt")
        if row is None or row["status"] != "completed":
            raise AppError(404, "MCP-Auftrag nicht gefunden.", reason="mcp_undo_turn")
        receipt = command_receipt(row["receipt"])
        steps = [
            step
            for step in receipt.get("command_receipts") or []
            if isinstance(step, dict)
        ]
        if not steps or any(
            step.get("credential") != credential[len(MCP_TURN_PREFIX) :]
            for step in steps
        ):
            raise AppError(403, _FOREIGN, reason="mcp_undo_foreign")
        summary = receipt.get("change_summary")
        summary = summary if isinstance(summary, dict) else {}
        if summary.get("undone_at"):
            raise AppError(
                409,
                "Dieser MCP-Auftrag wurde bereits zurückgenommen.",
                reason="mcp_undo_done",
            )
        if summary.get("undoable") is not True:
            raise AppError(
                409,
                "Dieser MCP-Auftrag lässt sich nicht gesammelt zurücknehmen.",
                reason="mcp_undo_untracked",
            )
        return steps, summary
