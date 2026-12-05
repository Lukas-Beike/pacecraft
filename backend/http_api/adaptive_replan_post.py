"""Authenticated POST route that applies the shown adaptive replan preview (#4020)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend import change_history
from backend.errors import AppError
from backend.http_api.route_table import Access, Route, RouteRequest
from backend.planning.plan_guard_service import PlanCheckError


class AdaptiveReplanPostRoutes:
    """The Coach's `preview_adaptive_replan` and `apply_adaptive_replan` for the athlete."""

    def __init__(
        self,
        replan_service: Callable[[], Any],
        preview_service: Callable[[], Any] | None = None,
    ):
        self._replan_service = replan_service
        self._preview_service = preview_service

    def routes(self) -> list[Route]:
        routes = [
            Route(
                "POST",
                "/api/planning/replan/apply",
                Access.SESSION_CSRF,
                self._apply,
            ),
        ]
        if self._preview_service is not None:
            routes.append(
                Route(
                    "POST",
                    "/api/planning/replan/preview",
                    Access.SESSION_CSRF,
                    self._preview,
                )
            )
        return routes

    def _preview(self, handler: Any, _request: RouteRequest) -> None:
        """Compute and store a fresh replan preview (#4404 G10); no unit changes until it is applied.

        Request: no body. The preview reads today's check-in, weather and calendar.

        Response: 200 `{"id", "status": "preview", "changes", "illness_pause",
        "illness_return", "message", ...}`, the stored preview the calendar's
        "Plananpassung" card then shows.

        Errors: 409 when more than 500 future local units exist, so the preview
        cannot be built completely (the message asks to archive unneeded units).
        """
        assert self._preview_service is not None
        handler.send_json(200, self._preview_service().preview())

    def _apply(self, handler: Any, _request: RouteRequest) -> None:
        """Apply the shown preview to future local units; remote only with `sync_illness_to_intervals`.

        Request: JSON body `{"adjustment_id": string, "confirmed": true,
        "accept_plan_findings": [string], "sync_illness_to_intervals": boolean}`
        (the codes of blocking plan checks the athlete accepts, `illness_hard`).
        During an illness pause applying also records today's check-in as ill;
        the Intervals.icu entries of the pause days are written only with
        `sync_illness_to_intervals: true` (default false), once the local apply
        committed, so a failed write keeps the apply.

        Response: 200 `{"status", "id", "updated", "updated_checkins", "stale",
        "illness_pause", "intervals_sync", "planning", "plan_check_notes",
        "changes"}`; `intervals_sync` is null without the sync, else
        `{"status": "ok", "synced": days}` or `{"status": "error", "error"}`;
        `changes` is one undo batch for `POST /api/change-history/undo-batch`.

        Errors: 409 `confirmation_required` without `confirmed: true`; 409
        `preview_outdated` when a newer preview replaced it; 409 `illness_hard` for
        a hard or long unit within days of a reported illness; 400 for an id that
        is no UUID or a `sync_illness_to_intervals` that is no boolean; 404
        "Plananpassung nicht gefunden.".
        """
        payload = _read_fields(
            handler,
            {
                "adjustment_id",
                "confirmed",
                "accept_plan_findings",
                "sync_illness_to_intervals",
            },
        )
        if payload.get("confirmed") is not True:
            raise AppError(
                409,
                "Das Übernehmen muss bestätigt werden.",
                reason="confirmation_required",
            )
        sync_illness = payload.get("sync_illness_to_intervals", False)
        if not isinstance(sync_illness, bool):
            raise AppError(
                400, "Das Senden an Intervals.icu muss true oder false sein."
            )
        accept = payload.get("accept_plan_findings")
        try:
            with change_history.collect_changes() as changes:
                result = self._replan_service().apply(
                    payload.get("adjustment_id"),
                    accept if isinstance(accept, list) else None,
                    sync_illness_to_intervals=sync_illness,
                )
        except PlanCheckError as error:
            if {item["code"] for item in error.findings} != {"illness_hard"}:
                raise
            raise AppError(
                409,
                "Krankheit gemeldet: In den nächsten Tagen keine harte oder lange Einheit.",
                reason="illness_hard",
            ) from error
        handler.send_json(
            200,
            {
                **result,
                "changes": [
                    {"id": item["id"], "after_hash": item["after_hash"]}
                    for item in changes
                ],
            },
        )


def _read_fields(handler: Any, allowed: set[str]) -> dict[str, Any]:
    payload = handler.read_json(4096)
    if not isinstance(payload, dict):
        raise AppError(400, "Die Anfrage muss ein Objekt sein.")
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise AppError(400, f"Unbekannte Felder: {', '.join(unknown)}.")
    return payload
