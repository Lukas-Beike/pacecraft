"""Authenticated synchronization GET routes."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from backend.http_api.route_table import Access, Route, RouteRequest
from backend.sync.queue import SyncJobQueueService
from backend.sync.status import SyncPublicStateService


class SyncGetRoutes:
    """Dispatch authenticated sync reads through state owners."""

    def __init__(
        self,
        sync_job_queue_service: Callable[[], SyncJobQueueService],
        sync_public_state_service: Callable[[], SyncPublicStateService],
        full_resync: Callable[[], Any] | None = None,
        full_resync_providers: Mapping[str, str] | None = None,
    ) -> None:
        self._sync_job_queue_service = sync_job_queue_service
        self._sync_public_state_service = sync_public_state_service
        self._full_resync = full_resync
        # Full-resync path to provider id; the browser polls a started resync here.
        self._full_resync_providers = dict(full_resync_providers or {})

    def routes(self) -> list[Route]:
        routes = [
            Route("GET", "/api/sync/jobs/{id:[0-9a-f-]+}", Access.SESSION, self._job),
            Route("GET", "/api/sync/status", Access.SESSION, self._status),
        ]
        if (full_resync := self._full_resync) is not None:

            def progress(handler: Any, request: RouteRequest) -> None:
                """State and outcome of the full resync started in the background.

                Request: no body; registered for `/api/garmin/full-resync`, the
                path names the provider.

                Response: 200 with `running`, `status` (progress text while
                running, else null), `last_resync_at`, `last_error` and `outcome`
                (null until a run of this process ends, then `operation_id`,
                `status` and, after a failure, `reason`).

                Errors: none beyond the common ones.
                """
                provider = self._full_resync_providers[request.path]
                handler.send_json(200, full_resync().progress(provider))

            routes += [
                Route("GET", path, Access.SESSION, progress)
                for path in self._full_resync_providers
            ]
        return routes

    def _job(self, handler: Any, request: RouteRequest) -> None:
        """Result of one sync job.

        Request: path `id`, the job id (lowercase hexadecimal and `-`); no body.

        Response: 200 with `id`, `provider`, `type`, `status`, `payload`,
        `requested_by`, `attempts`, `progress` (`completed`, `total`),
        `available_at`, `started_at`, `finished_at`, `error_class`,
        `error_detail`, `items` (per item `id`, `item_key`, `operation`,
        `remote_id`, `status`, `attempts`, `error_class`, `error_detail`,
        `created_at`, `updated_at`), `created_at` and `updated_at`.

        Errors: 404 `sync_job_not_found` "Synchronisationsjob nicht gefunden."
        when no such job exists (an id with other characters matches no route).
        """
        handler.send_json(
            200, self._sync_job_queue_service().state(request.params["id"])
        )

    def _status(self, handler: Any, _request: RouteRequest) -> None:
        """Synchronization status.

        Request: no body.

        Response: 200 with `status`, `phase`, `progress` (0 to 100),
        `operation_id`, `running`, `message`, `started_at`, `finished_at`,
        `last_error`, `state_versions`, `provider_freshness`, `maintenance`
        (`active`, `running_operations`), `jobs` (the recent sync jobs) and
        `body_push`: `garmin` (`running` and `pending` ISO days, `outcomes` per
        day) and `wahoo` (`running`, `pending`, last `outcome`) of the body
        value pushes.

        Errors: none beyond the common ones.
        """
        handler.send_json(200, self._sync_public_state_service().state())
