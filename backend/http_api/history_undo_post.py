"""Authenticated local change-history undo POST routes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.coach.turn_undo import CoachTurnUndoService
from backend.history.undo_service import HistoryUndoService
from backend.http_api.route_table import Access, Route, RouteRequest


class HistoryUndoPostRoutes:
    """Dispatch undo applications through their owning services."""

    def __init__(
        self,
        history_undo_service: Callable[[], HistoryUndoService],
        coach_turn_undo_service: CoachTurnUndoService,
    ) -> None:
        self._history_undo_service = history_undo_service
        self._coach_turn_undo_service = coach_turn_undo_service

    def routes(self) -> list[Route]:
        return [
            Route("POST", "/api/change-history/undo", Access.SESSION_CSRF, self._undo),
            Route(
                "POST",
                "/api/change-history/undo-turn",
                Access.SESSION_CSRF,
                self._undo_turn,
            ),
            Route(
                "POST",
                "/api/change-history/undo-batch",
                Access.SESSION_CSRF,
                self._undo_batch,
            ),
        ]

    def _undo_batch(self, handler: Any, _request: RouteRequest) -> None:
        """Undo the changes of one write together, as a period replacement returns them.

        Request: JSON body `{"changes": [{"id": string, "after_hash": string}]}`, 1
        to 400 entries as the write's response listed them.

        Response: 200 `{"status": "undone", "count", "remote_untouched": true}`. All
        changes are restored in one transaction or none.

        Errors: 400 "Ungültige Änderungsliste."; the errors of the single undo for a
        change that is gone or was edited since (409, nothing is restored).
        """
        handler.send_json(
            200, self._history_undo_service().apply_batch(handler.read_json())
        )

    def _undo(self, handler: Any, _request: RouteRequest) -> None:
        """Apply an undo from the change history.

        Request: JSON body `{"change_id": string, "expected_current_hash":
        string}`. `change_id` is the change-history entry (36 characters, `0-9`,
        `a-f`, `-`); `expected_current_hash` is the hash from the undo preview
        and is required, a missing or different one answers 409.

        Response: 200 `{"status": "undone", "change_id": string, "entity_type":
        string, "entity_id": string, "remote_untouched": true}`.

        Errors: 400 "Ungültige Änderungshistorie-ID."; 404 "Änderung nicht
        gefunden."; 409 "Eine Undo-Aktion kann nicht erneut zurückgenommen
        werden."; 400 "Ein Export an einen Anbieter lässt sich nicht zurücknehmen.";
        400 "Diese Änderung lässt sich nicht mehr zurücknehmen."; 409 "Die lokale
        Änderung wurde inzwischen weiter geändert; Undo wurde abgebrochen."; 400
        "Unbekannte lokale Änderung.".
        """
        payload = handler.read_json()
        handler.send_json(200, self._history_undo_service().apply(payload))

    def _undo_turn(self, handler: Any, _request: RouteRequest) -> None:
        """Undo every tracked write of one Coach turn.

        Request: JSON body `{"client_turn_id": string}`, 1 to 120 characters.

        Response: 200 `{"status": "undone", "client_turn_id": string,
        "coach_changes": object, "remote_untouched": true}`; `coach_changes` is the
        turn's change summary with `undone_at` set. All changes are restored in one
        transaction or none.

        Errors: 400 "Ungültiger Coach-Auftrag."; 404 "Coach-Antwort nicht
        gefunden." for an unknown or unfinished turn; 409 "Diese Coach-Antwort hat
        nichts geändert."; 409 "Diese Coach-Änderungen wurden bereits
        zurückgenommen."; 409 "Diese Coach-Änderungen können nicht gesammelt
        zurückgenommen werden."; 409 "Die lokale Änderung wurde inzwischen weiter
        geändert; Undo wurde abgebrochen." when a record changed since the turn.
        """
        client_turn_id = handler.read_json().get("client_turn_id")
        handler.send_json(200, self._coach_turn_undo_service.undo(client_turn_id))
