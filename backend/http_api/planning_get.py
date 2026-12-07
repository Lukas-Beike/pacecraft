"""Authenticated public planning GET routes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.http_api.library_page import LibraryPageService
from backend.http_api.public_plan import PublicPlanStateService
from backend.http_api.public_weather import PublicWeatherStateService
from backend.http_api.route_table import Access, Route, RouteRequest


class PlanningGetRoutes:
    """Dispatch planning reads through their existing state owners."""

    def __init__(
        self,
        public_plan_state_service: Callable[[], PublicPlanStateService],
        public_weather_state_service: Callable[[], PublicWeatherStateService],
        library_page_service: Callable[[], LibraryPageService],
        planned_unit_service: Callable[[], Any] | None = None,
        library_plan_service: Callable[[], Any] | None = None,
        plan_guard_service: Callable[[], Any] | None = None,
        briefing: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._briefing_read = briefing
        self._plan_guard_service = plan_guard_service
        self._planned_unit_service = planned_unit_service
        self._library_plan_service = library_plan_service
        self._public_plan_state_service = public_plan_state_service
        self._public_weather_state_service = public_weather_state_service
        self._library_page_service = library_page_service

    def routes(self) -> list[Route]:
        routes = [
            Route("GET", "/api/plan", Access.SESSION, self._plan),
            Route("GET", "/api/weather", Access.SESSION, self._weather),
            Route("GET", "/api/library", Access.SESSION, self._library),
        ]
        if self._planned_unit_service is not None:
            routes.append(
                Route(
                    "GET",
                    "/api/planned-units/{id}/blocked-days",
                    Access.SESSION,
                    self._blocked_days,
                )
            )
        if self._library_plan_service is not None:
            routes.append(
                Route(
                    "GET",
                    "/api/library/{id}/blocked-days",
                    Access.SESSION,
                    self._library_blocked_days,
                )
            )
        if self._plan_guard_service is not None:
            routes.append(
                Route("GET", "/api/plan/checks", Access.SESSION, self._plan_checks)
            )
        if self._briefing_read is not None:
            routes.append(
                Route(
                    "GET", "/api/briefing", Access.SESSION, self._briefing, heavy=True
                )
            )
        return routes

    def _briefing(self, handler: Any, _request: RouteRequest) -> None:
        """What needs the athlete's attention now, the list the calendar shows as
        "Offen" (#4585). A read; nothing is written or sent, no model runs.

        Request: no parameters.

        Response: 200 `{"as_of", "open_kinds", "tabs", "items"}`. `tabs` names
        the kinds each tab shows (Kalender, Analyse, Ernährung, Mehr). `items` holds each kind
        (`sessions_without_feedback`, `session_analysis`, `missed_units`,
        `moved_units`, `threshold_offers`, `stale_thresholds`, `infection_hint`,
        `sync_conflicts`, `failed_jobs`, `units_not_pushed`, `incomplete_products`,
        `maintenance_due`) as `{"status", "count", "samples",
        "read", "screen"}`: `status` `ok`, `not_covered` (no source answers the
        kind) or `unavailable` (its source failed), both without a count and
        never zero; `samples` at most 5 identifiers; `screen` the route hash that
        owns the kind; `open_kinds` the kinds with a count above zero.

        Errors: none beyond the common ones.
        """
        assert self._briefing_read is not None
        handler.send_json(200, self._briefing_read())

    def _plan_checks(self, handler: Any, _request: RouteRequest) -> None:
        """The plan checks' findings on the planned units now. A read; nothing is written.

        Request: no parameters.

        Response: 200 `{"findings": [{"code", "blocking", "dates", "message",
        "evidence_strength", "evidence"}, ...]}`, shaped like the `plan_check_notes`
        of a planning write; the calendar shows them per week (#4404 G5).

        Errors: none beyond the common ones.
        """
        assert self._plan_guard_service is not None
        handler.send_json(
            200, {"findings": self._plan_guard_service().standing_findings()}
        )

    def _library_blocked_days(self, handler: Any, request: RouteRequest) -> None:
        """Name the days a library entry could not be planned on. A read; nothing is written.

        Request: path `{id}`, the library entry id; query `dates`, up to 31 days as
        `YYYY-MM-DD` separated by commas.

        Response: 200 `{"blocked": {"YYYY-MM-DD": [name, ...]}}`: per day the names of
        the calendar entries in the way; free days are left out.

        Errors: 400 for an id that is no UUID; 404 "Bibliothekseinheit nicht
        gefunden." for an unknown entry.
        """
        dates = [
            day.strip()
            for day in request.query.get("dates", [""])[0].split(",")
            if day.strip()
        ]
        assert self._library_plan_service is not None
        handler.send_json(
            200,
            {
                "blocked": self._library_plan_service().blocked_days(
                    request.params["id"], dates
                )
            },
        )

    def _blocked_days(self, handler: Any, request: RouteRequest) -> None:
        """Name the days a move of one planned unit would be refused. A read; nothing is written.

        Request: path `{id}`, the local unit id; query `dates`, up to 31 days as
        `YYYY-MM-DD` separated by commas.

        Response: 200 `{"blocked": {"YYYY-MM-DD": [name, ...]}}`: per day the names of
        the calendar entries in the way (an appointment with a marker, an overlapping
        entry, a competition); days that are free, past or the unit's own are left out.

        Errors: 400 "Ungültige lokale Planungs-ID." for an id that is no UUID; 404
        "Einheit nicht gefunden." or "Lokale Planung nicht gefunden." for an unknown,
        archived or deleted unit.
        """
        dates = [
            day.strip()
            for day in request.query.get("dates", [""])[0].split(",")
            if day.strip()
        ]
        assert self._planned_unit_service is not None
        handler.send_json(
            200,
            {
                "blocked": self._planned_unit_service().blocked_days(
                    request.params["id"], dates
                )
            },
        )

    def _plan(self, handler: Any, request: RouteRequest) -> None:
        """Planning projection.

        Request: query `local` (`1` skips the weather refresh and answers from
        stored data; any other value or none first refreshes the weather when it is stale).

        Response: 200 with `plans`, `planned`, `training_calendar`, `calendar`,
        `planning_view`, `planning_compliance`, `parallel_cycling`, `weather`,
        `external_calendar`, `daily_planning_context` and `planning`, composed
        by `PublicPlanStateService.read_public` from one database snapshot.

        Errors: none beyond the common ones.
        """
        handler.send_json(
            200,
            self._public_plan_state_service().read_public(
                local_only=request.query.get("local", ["0"])[0] == "1"
            ),
        )

    def _weather(self, handler: Any, request: RouteRequest) -> None:
        """Weather projection.

        Request: query `local` (`1` answers from the stored forecast without
        contacting the weather provider; any other value or none refreshes it
        when it is stale).

        Response: 200 with `configured`, `state` (`not_configured`, `loading`,
        `ready`, `stale` or `error`), `provider`, `days` and `recommendations`;
        a ready or stale forecast adds `attribution`, `model`, `location`,
        `fetched_at`, and a stale one `stale` and `error`. Without a configured
        location it carries `message` instead; `error` and `loading` states
        carry `error` or `loading` and `message`.

        Errors: none beyond the common ones.
        """
        handler.send_json(
            200,
            self._public_weather_state_service().state(
                local_only=request.query.get("local", ["0"])[0] == "1"
            ),
        )

    def _library(self, handler: Any, request: RouteRequest) -> None:
        """Workout library page.

        Request: query `cursor` (opaque `next_cursor` of the previous page; an
        invalid cursor is ignored and starts at the first page) and `limit`
        (1 to 100, default 100; an unparsable value gives 100), `archived` (`1`
        answers the archived templates instead, newest archive first, up to 100
        in one answer without a cursor).

        Response: 200 with `workouts` (active, undated library templates ordered
        by sport, name and id, each with the derived `type` and, when Wahoo state
        exists, `wahoo_state`), `next_cursor` (null on the last page) and
        `limit` (the applied page size).

        Errors: none beyond the common ones.
        """
        query = request.query
        if query.get("archived", ["0"])[0] == "1":
            handler.send_json(200, self._library_page_service().archived())
            return
        handler.send_json(
            200,
            self._library_page_service().page(
                query.get("cursor", [None])[0], query.get("limit", [None])[0]
            ),
        )
