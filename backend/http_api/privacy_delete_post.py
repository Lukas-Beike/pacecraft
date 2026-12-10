"""HTTP route for explicitly confirmed local privacy deletion."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.http_api.route_table import Access, Route, RouteRequest
from backend.privacy import PrivacyDeleteService


class PrivacyDeletePostRoutes:
    """Dispatch the privacy deletion POST to its domain service."""

    def __init__(
        self,
        privacy_delete_service: Callable[[], PrivacyDeleteService],
    ) -> None:
        self._privacy_delete_service = privacy_delete_service

    def routes(self) -> list[Route]:
        return [
            Route("POST", "/api/privacy/delete", Access.SESSION_CSRF, self._delete),
        ]

    def _delete(self, handler: Any, _request: RouteRequest) -> None:
        """Delete the local athlete data after the typed confirmation (`confirm`).

        Request: JSON body `{"confirm": "LOKALE DATEN LÖSCHEN"}`, required and
        compared exactly.

        Response: 200 with `status` (`"ok"`), `local_data_deleted` (`true`),
        `deleted_categories` (record count per category, as in the preview),
        `recovery_copies_failed`, `automatic_backups_failed` and `log_files_failed` (what could not be
        erased), `wahoo_revoke_attempted`, `wahoo_revoked` and
        `remote_untouched`. The deletion runs under the maintenance gate and also
        ends every session.

        Errors: 400 "Zum Löschen muss LOKALE DATEN LÖSCHEN bestätigt werden."; 409
        "Eine Datenbankwiederherstellung läuft bereits." while another restore or
        deletion runs; 409 `maintenance_drain_timeout` "Laufende Aufgaben, etwa
        eine Coach-Antwort, werden noch beendet. Es wurde nichts geändert. Bitte
        gleich erneut versuchen."
        """
        payload = handler.read_json()
        handler.send_json(
            200, self._privacy_delete_service().delete(payload.get("confirm"))
        )
