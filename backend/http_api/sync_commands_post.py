"""HTTP transport for explicit synchronization commands."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.http_api.route_table import Access, Route, RouteRequest
from backend.http_api.sync_commands import SYNC_ROUTE_SURFACE, SyncCommandEndpoint


class SyncCommandPostRoute:
    """Read the request body and write the result for a sync command."""

    def __init__(self, endpoint: Callable[[], SyncCommandEndpoint]) -> None:
        self._endpoint = endpoint

    def routes(self) -> list[Route]:
        routes = []
        for path in sorted(SYNC_ROUTE_SURFACE.paths()):
            route = SYNC_ROUTE_SURFACE.route(path)
            if route is not None and route.full_resync_provider is not None:
                handle = self._full_resync
            elif route is not None and route.manual is not None:
                handle = self._manual_sync
            else:
                handle = self._execute
            routes.append(Route("POST", path, Access.SESSION_CSRF, handle))
        return routes

    def _full_resync(self, handler: Any, request: RouteRequest) -> None:
        """Start the confirmed full resync in the background (`202` with `operation_id`; `200` `already_running` while one runs).

        Request: JSON body `{"confirm": "FULL_RESYNC"}`, required. Registered for
        `/api/garmin/full-resync`; the path names the provider.

        Response: 202 with `status` (`"started"`), `source` (the provider id) and
        `operation_id`; or 200 with `status` `"already_running"`, `source` and the
        `operation_id` of the run in progress. Progress is read with the GET
        route of the same path.

        Errors: 400 "Zum vollständigen Resync muss FULL_RESYNC bestätigt werden."
        when `confirm` is not `FULL_RESYNC`; 503 `not_configured` when Garmin is
        not set up: "Garmin ist nicht eingerichtet. Unter Mehr → Anbindungen bei
        Garmin anmelden oder einen Schlüssel der Garmin Personal API
        hinterlegen."
        """
        self._execute(handler, request)

    def _manual_sync(self, handler: Any, request: RouteRequest) -> None:
        """Queue a Garmin synchronization.

        Request: registered for `/api/garmin/sync`, with a JSON object body
        (required, `{}` suffices): optional `days` (integer, `-1` for all
        history or 1 to 90; default the stored Garmin sync period), which is
        also stored as the new period.

        Response: 202 with the queued job (as `GET /api/sync/jobs/{id}`: `id`,
        `provider`, `type`, `status`, `progress`, `items`, ...), a `refresh` job
        requested by `user`. Its payload holds `reason` `manual` and the applied
        `days`.

        Errors: 400 "Der Synchronisationszeitraum muss eine ganze Zahl sein." when
        `days` is not an integer, or "Der Zeitraum für garmin muss -1 oder
        zwischen 1 und 90 Tagen liegen." when it is out of range; 409
        `not_configured` ("Garmin ist nicht eingerichtet. Unter Mehr →
        Anbindungen bei Garmin anmelden oder einen Schlüssel der Garmin Personal
        API hinterlegen.") when Garmin is not set up.
        """
        self._execute(handler, request)

    def _execute(self, handler: Any, request: RouteRequest) -> None:
        """Queue a sync job.

        Request: `POST /api/sync/jobs` with JSON body `{"provider": string,
        "type": string, "payload": object}`. `provider` is a registered provider
        id (case-insensitive, `garmin`); `type` is optional (default `refresh`)
        and one of `refresh`, `historical_backfill` or `wellness_backfill`.
        Without `payload`, the top-level `days` and `reason` fields are
        used as the payload. The payload fields are validated per provider and
        job type; a refresh takes `days` (`-1` or 1 up to 90), `reason` and
        `end_date`.

        Response: 202 with the queued job (as `GET /api/sync/jobs/{id}`),
        requested by `user`.

        Errors: 400 `invalid_job_request` with the validation text, for example
        "Unsupported provider.", "Unsupported job type.", "Job payload must be an
        object." or "Der Job enthält nicht unterstützte Felder."; 409
        `not_configured` with Garmin's setup message.
        """
        payload = (
            handler.read_json()
            if SyncCommandEndpoint.needs_body(request.path)
            else None
        )
        status, result = self._endpoint().execute(request.path, payload)
        handler.send_json(status, result)
