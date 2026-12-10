"""Undo every local record change of one finished Coach turn at once."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.coach.change_receipts import has_untracked_changes, turn_changes
from backend.coach.mcp_snapshots import McpSnapshotStore, turn_snapshots
from backend.coach.service import command_receipt
from backend.db import coach_store
from backend.db.manager import DatabaseManager
from backend.errors import AppError
from backend.history.undo_service import HistoryUndoService
from backend.runtime.clock import utc_now


class CoachTurnUndoService:
    """Restore a turn's changes in one transaction, or none of them.

    A bulk call of a full MCP credential, or a named delete, is restored from
    its undo snapshot, authoritatively and newest first (#4402); every other
    change through change history.
    """

    def __init__(
        self,
        database_manager: Callable[[], DatabaseManager],
        history_undo_service: Callable[[], HistoryUndoService],
        *,
        now: Callable[[], str] = utc_now,
        snapshots: McpSnapshotStore | None = None,
    ) -> None:
        self._database_manager = database_manager
        self._history_undo_service = history_undo_service
        self._now = now
        self._snapshots = snapshots

    def undo(self, client_turn_id: Any) -> dict[str, Any]:
        turn_id = str(client_turn_id or "").strip()
        if not turn_id or len(turn_id) > 120:
            raise AppError(400, "Ungültiger Coach-Auftrag.")
        history_undo = self._history_undo_service()
        with (
            history_undo.profile_mutation_coordinator,
            self._database_manager().unit_of_work() as db,
        ):
            row = coach_store.command_row(db, turn_id, "status, receipt")
            if row is None or row["status"] != "completed":
                raise AppError(404, "Coach-Antwort nicht gefunden.")
            receipt = command_receipt(row["receipt"])
            summary = receipt.get("change_summary")
            if not isinstance(summary, dict):
                raise AppError(409, "Diese Coach-Antwort hat nichts geändert.")
            if summary.get("undone_at"):
                raise AppError(
                    409, "Diese Coach-Änderungen wurden bereits zurückgenommen."
                )
            steps = receipt.get("command_receipts") or []
            changes = turn_changes(steps)
            snapshots = turn_snapshots(steps)
            if (
                summary.get("undoable") is not True
                or not (changes or snapshots)
                or has_untracked_changes(steps)
            ):
                raise AppError(
                    409,
                    "Diese Coach-Änderungen können nicht gesammelt zurückgenommen werden.",
                )
            now = self._now()
            self._restore_snapshots(db, turn_id, snapshots)
            undone = history_undo.apply_many(db, changes)
            summary = {**summary, "undone_at": now}
            coach_store.merge_command_receipt(
                db, turn_id, {"change_summary": summary}, now, only=(), repair=False
            )
        return {
            "status": "undone",
            "client_turn_id": turn_id,
            "coach_changes": summary,
            "remote_untouched": all(item["remote_untouched"] for item in undone),
        }

    def _restore_snapshots(self, db: Any, turn_id: str, references: list[Any]) -> None:
        """Restore the snapshotted calls newest first; the turn's removals leave
        the evening digest."""
        if not references:
            return
        if self._snapshots is None:
            raise AppError(503, "Die MCP-Sicherung ist nicht verfügbar.")
        for reference in reversed(references):
            self._snapshots.restore(db, reference)
        self._snapshots.forget_removed(db, turn_id)
