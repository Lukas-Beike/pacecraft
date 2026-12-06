"""Authenticated POST routes that create, change, archive and delete a training plan (#3950)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend import change_history
from backend.errors import AppError
from backend.http_api.route_table import Access, Route, RouteRequest

_FIELDS = {"name", "goal", "start_date", "end_date", "status"}
_MAX_BODY_BYTES = 8 * 1024
# A replacement carries up to a plan's worth of new units.
_MAX_REPLACE_BYTES = 512 * 1024


class TrainingPlanPostRoutes:
    """The Coach's `update_training_plan` use case for the athlete: plan metadata only,
    and the approval of a staged plan draft (#4645)."""

    def __init__(
        self,
        training_plan_service: Callable[[], Any],
        unit_edit: Callable[[], Any] | None = None,
        drafts: Callable[[], Any] | None = None,
    ):
        self._training_plan_service = training_plan_service
        self._unit_edit = unit_edit
        self._drafts = drafts

    def routes(self) -> list[Route]:
        draft_routes = (
            [
                Route(
                    "GET",
                    "/api/training-plans/drafts",
                    Access.SESSION,
                    self._drafts_list,
                ),
                Route(
                    "POST",
                    "/api/training-plans/drafts/{id}/approve",
                    Access.SESSION_CSRF,
                    self._draft_approve,
                ),
                Route(
                    "POST",
                    "/api/training-plans/drafts/{id}/discard",
                    Access.SESSION_CSRF,
                    self._draft_discard,
                ),
            ]
            if self._drafts is not None
            else []
        )
        return [
            *draft_routes,
            Route("POST", "/api/training-plans", Access.SESSION_CSRF, self._create),
            Route(
                "POST",
                "/api/training-plans/{id}/update",
                Access.SESSION_CSRF,
                self._update,
            ),
            Route(
                "POST",
                "/api/training-plans/{id}/delete",
                Access.SESSION_CSRF,
                self._delete,
            ),
            Route(
                "POST",
                "/api/training-plans/{id}/replace",
                Access.SESSION_CSRF,
                self._replace,
            ),
        ]

    def _drafts_list(self, handler: Any, _request: RouteRequest) -> None:
        """The open plan drafts, whoever staged them (the Coach or an MCP client). A read for the shown checks.

        Request: no parameters.

        Response: 200 `{"drafts": [{"id", "name", "goal", "start_date", "end_date",
        "unit_count", "stale", "created_at", "plan_check_notes", "check_error"?}]}`,
        newest first, at most 20. `plan_check_notes` are the findings the approval
        would raise, shaped like the notes of a planning write; `check_error` names
        a refusal the approval would give. A draft staged on an older plan is
        `stale` and has no notes. Nothing is written.

        Errors: none beyond the common ones.
        """
        assert self._drafts is not None
        handler.send_json(200, {"drafts": self._drafts().drafts()})

    def _draft_approve(self, handler: Any, request: RouteRequest) -> None:
        """Save a staged plan draft as the athlete's plan; the tool's commit under the same plan checks.

        Request: path `{id}`, the draft id; JSON body `{"accept_plan_findings": [...]}`
        (only `illness_hard` is accepted, as a second tap) and no other field.

        Response: 200 `{"ok", "status": "committed", "artifact_id", "plan_id",
        "library_entry_ids", "plan_check_notes", "changes"}`; `changes` is one undo
        batch of the plan and its units. An already saved draft answers
        `already_applied`. Nothing is written remotely.

        Errors: 404 `artifact_not_found`; 409 `artifact_not_available` for a
        discarded draft; 409 `planning_revision_conflict` "Der lokale Plan wurde
        inzwischen geändert." for a draft staged on an older plan; 409
        `illness_hard` for a unit the health rule blocks; 409 `plan_check_failed`
        or `plan_date_conflict` as the tool gives them.
        """
        payload = _read_fields(handler, {"accept_plan_findings"})
        accept = payload.get("accept_plan_findings")
        assert self._drafts is not None
        with change_history.collect_changes() as changes:
            result = self._drafts().approve(
                request.params["id"],
                accept=accept if isinstance(accept, list) else None,
            )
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

    def _draft_discard(self, handler: Any, request: RouteRequest) -> None:
        """Close a staged plan draft without saving a plan.

        Request: path `{id}`; JSON body `{}`.

        Response: 200 `{"ok", "status": "discarded", "artifact_id"}`.

        Errors: 404 `artifact_not_found`; 409 `artifact_not_available` for a draft
        already saved or closed.
        """
        _read_fields(handler, set())
        assert self._drafts is not None
        handler.send_json(200, self._drafts().discard(request.params["id"]))

    def _replace(self, handler: Any, request: RouteRequest) -> None:
        """Swap the plan's units of a period for new ones, as the Coach's plan replacement (#4024).

        Request: path `{id}`; JSON body `{"start", "end"}` (the period, today or
        later), `"replaced_ids"` (the ids of the units the athlete saw listed),
        `"workouts"` (the new units with the fields of `POST /api/library`),
        `"accept_plan_findings"` and `"confirmed": true`. One transaction; the
        replaced units stay in the local history; nothing is written remotely.

        Response: 200 `{"status": "replaced", "archived_count", "created_count",
        "plan_id", "plan_check_notes", "change"}`.

        Errors: 409 `confirmation_required` "Das Ersetzen muss bestätigt werden."
        without `confirmed: true`; 409 `period_changed` when the period holds other
        units now; 409 `plan_not_available` for an archived plan; 409
        `plan_date_conflict` for a day the calendar rules out; 400 for no new unit,
        a unit before today or outside the period.
        """
        payload = _read_fields(
            handler,
            {
                "start",
                "end",
                "replaced_ids",
                "workouts",
                "accept_plan_findings",
                "confirmed",
            },
            _MAX_REPLACE_BYTES,
        )
        if payload.get("confirmed") is not True:
            raise AppError(
                409,
                "Das Ersetzen muss bestätigt werden.",
                reason="confirmation_required",
            )
        edit = self._unit_edit
        assert edit is not None
        ids, workouts, accept = (
            payload.get("replaced_ids"),
            payload.get("workouts"),
            payload.get("accept_plan_findings"),
        )
        if not isinstance(ids, list) or not isinstance(workouts, list):
            raise AppError(
                400, "Zeitraum, Einheiten und Ersatz müssen als Listen kommen."
            )
        self._send(
            handler,
            lambda: edit().replace_period(
                request.params["id"],
                str(payload.get("start") or ""),
                str(payload.get("end") or ""),
                [str(item) for item in ids],
                workouts,
                accept=accept if isinstance(accept, list) else None,
            ),
            batch=True,
        )

    def _create(self, handler: Any, _request: RouteRequest) -> None:
        """Save a new local plan without units.

        Request: JSON body `{"name", "goal", "start_date", "end_date", "status"}`
        (dates `YYYY-MM-DD`, status one of `planned`, `active`, `paused`, `draft`,
        `completed`, `archived`, `cancelled`; default `planned`) and no other field.
        A unit joins the plan when it is planned with the plan's id.

        Response: 200 `{"status": "created", "plan_id", "plan", "change"}`;
        `change` is the undo reference.

        Errors: 400 for an unknown field, a missing name, a date that is no
        JJJJ-MM-TT date or a start after the end, or an invalid status.
        """
        payload = _read_fields(handler, _FIELDS)
        self._send(handler, lambda: self._training_plan_service().create(payload))

    def _update(self, handler: Any, request: RouteRequest) -> None:
        """Change a plan's name, goal, dates or status; its units stay as they are.

        Request: path `{id}`; the fields of the create route (a missing field keeps
        its stored value) and, for `status: "archived"`, `"confirmed": true`.

        Response: 200 `{"status": "updated", "plan_id", "plan", "change"}`.

        Errors: as the create route; 409 `confirmation_required` "Das Archivieren
        muss bestätigt werden." for an archive without `confirmed`; 400 for an id
        that is no UUID; 404 "Trainingsplan nicht gefunden.".
        """
        payload = _read_fields(handler, _FIELDS | {"confirmed"})
        # The service reads the status stripped, case-folded and by its German alias.
        archives = str(payload.get("status") or "").strip().casefold() in {
            "archived",
            "archiviert",
        }
        if archives and payload.get("confirmed") is not True:
            raise AppError(
                409,
                "Das Archivieren muss bestätigt werden.",
                reason="confirmation_required",
            )
        values = {key: value for key, value in payload.items() if key != "confirmed"}
        self._send(
            handler,
            lambda: self._training_plan_service().update(
                request.params["id"], {**values, "action": "update"}
            ),
        )

    def _delete(self, handler: Any, request: RouteRequest) -> None:
        """Delete a plan after the athlete confirmed it; its units stay without the plan.

        Request: path `{id}`; JSON body `{"confirmed": true}` and no other field.

        Response: 200 `{"status": "deleted", "plan_id", "changes"}`; `changes` is
        one undo batch of the plan and the units that named it.

        Errors: 409 `confirmation_required` "Das Löschen muss bestätigt werden."
        without `confirmed: true`; 400 for an id that is no UUID; 404
        "Trainingsplan nicht gefunden.".
        """
        payload = _read_fields(handler, {"confirmed"})
        if payload.get("confirmed") is not True:
            raise AppError(
                409,
                "Das Löschen muss bestätigt werden.",
                reason="confirmation_required",
            )
        self._send(
            handler,
            lambda: self._training_plan_service().update(
                request.params["id"], {"action": "delete"}
            ),
            batch=True,
        )

    @staticmethod
    def _send(
        handler: Any, apply: Callable[[], dict[str, Any]], *, batch: bool = False
    ) -> None:
        with change_history.collect_changes() as changes:
            result = apply()
        body = {key: value for key, value in result.items() if key != "plan" or value}
        if batch:
            # A replacement or a delete changes many records: `changes` is one undo batch.
            body["changes"] = [
                {"id": item["id"], "after_hash": item["after_hash"]} for item in changes
            ]
        else:
            plan = [item for item in changes if item["entity_type"] == "training_plan"]
            if plan:
                body["change"] = plan[-1]
        handler.send_json(200, body)


def _read_fields(
    handler: Any, allowed: set[str], limit: int = _MAX_BODY_BYTES
) -> dict[str, Any]:
    payload = handler.read_json(limit)
    if not isinstance(payload, dict):
        raise AppError(400, "Die Anfrage muss ein Objekt sein.")
    unknown = sorted(set(payload) - allowed)
    if unknown:
        raise AppError(400, f"Unbekannte Felder: {', '.join(unknown)}.")
    return payload
