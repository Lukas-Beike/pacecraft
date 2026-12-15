"""Authenticated routes for the relog of stored meals, the copy of a day into
drafts and the week templates (#5004)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend import change_history
from backend.errors import AppError
from backend.http_api.route_table import Access, Route, RouteRequest
from backend.nutrition.frequent_meals import FrequentMealsService
from backend.nutrition.week_templates import WeekTemplateService

RELOG_PATH = "/api/nutrition/entry/relog"
WEEK_TEMPLATES_PATH = "/api/nutrition/week-templates"
WEEK_TEMPLATES_APPLY_PATH = "/api/nutrition/week-templates/apply"


def _entry_changes(changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in changes if item["entity_type"] == "nutrition_entry"]


class NutritionRelogRoutes:
    """The copy of stored meals and the week templates."""

    def __init__(
        self,
        service: Callable[[], FrequentMealsService],
        week_templates: Callable[[], WeekTemplateService],
    ) -> None:
        self._service = service
        self._week_templates = week_templates

    def routes(self) -> list[Route]:
        return [
            Route(
                "POST",
                RELOG_PATH,
                Access.SESSION_CSRF,
                self._relog,
                replayable=True,
            ),
            Route("GET", WEEK_TEMPLATES_PATH, Access.SESSION, self._templates),
            Route("POST", WEEK_TEMPLATES_PATH, Access.SESSION_CSRF, self._save),
            Route("POST", WEEK_TEMPLATES_APPLY_PATH, Access.SESSION_CSRF, self._apply),
        ]

    def _relog(self, handler: Any, _request: RouteRequest) -> None:
        """Log a stored meal again, or copy a day's meals of one type.

        Request: JSON body `{"id": string, "meal_date": string, "meal_type": string}`
        copies one entry, or `{"from_date": string, "meal_type": string,
        "meal_date": string}` copies every meal of that type of that day (at most 20).
        `meal_date` defaults to today; `meal_type` is `breakfast`, `lunch`, `dinner` or
        `snack` and, with `id`, moves the copy into that meal. Values, nutrient basis
        and estimate flag are the stored ones; a meal of today without a named time
        takes its type's default time, as `POST /api/nutrition/entry`. A repeated
        `Idempotency-Key` header (UUID) answers the stored result and writes nothing;
        the same key on another path answers 409. `{"ids": [string], "planned": true,
        "meal_date": string}` copies the chosen eaten entries of any day as draft meals
        (#5004) of `meal_date`, each at its time and meal type, with the stored values
        and nutrient basis; the draft rules of `POST /api/nutrition/entry` apply
        (today to today + 7). A draft is no source, and nothing is sent to
        Intervals.icu.

        Response: 200 `{"ok": true, "entries", "changes", "remote"}`; `changes` are the
        undo references of the new entries, in order.

        Errors: 404 "Mahlzeit nicht gefunden."; 404 "An diesem Tag gibt es keine
        Mahlzeit dieser Art."; 400 for a bad date or meal type as in
        `POST /api/nutrition/entry`; 400 "ids (eine Liste) und planned true sind
        erforderlich."; 400 "Nur erfasste Mahlzeiten lassen sich als Entwurf
        kopieren."; 400 `draft_out_of_range` "Entwürfe gibt es nur für heute bis in
        sieben Tagen.".
        """
        payload = handler.read_json()
        if not isinstance(payload, dict):
            raise AppError(400, "Ernährungseintrag muss ein Objekt sein.")
        with change_history.collect_changes() as changes:
            result = self._service().relog(payload)
        handler.send_json(
            200, {"ok": True, **result, "changes": _entry_changes(changes)}
        )

    def _templates(self, handler: Any, _request: RouteRequest) -> None:
        """The saved week templates (#5004).

        Request: no query, no body.

        Response: 200 `{"ok": true, "kinds", "templates"}`. `kinds` are the three week
        types, each `kind` (`build`, `recovery` or `taper`) and `name` ("Aufbau",
        "Erholung", "Tapering"). `templates` are the saved ones, at most one per type:
        `kind`, `name`, `days` (7), `meals`, `avg_kcal` (per day with meals) and
        `saved_at`.

        Errors: none beyond the session check.
        """
        handler.send_json(200, {"ok": True, **self._week_templates().read()})

    def _save(self, handler: Any, _request: RouteRequest) -> None:
        """Save the eaten meals of the last 7 days as the template of a week type.

        Request: JSON body `{"kind": string, "replace": boolean}`. `kind` is `build`,
        `recovery` or `taper`. The template holds yesterday and the 6 days before, day
        0 the oldest: each eaten meal with its values, nutrient basis, meal type and
        time; a draft is never kept. A template of that type is replaced only with
        `replace` true.

        Response: 200 `{"ok": true, "template", "replaced"}`, `template` as in
        `GET /api/nutrition/week-templates`.

        Errors: 400 "Ungültige Wochenvorlage. Erlaubt sind: build, recovery, taper.";
        400 `week_template_empty` "In den letzten 7 Tagen sind keine Mahlzeiten
        erfasst."; 409 `week_template_exists` "Die Vorlage „Aufbau“ gibt es schon;
        Ersetzen braucht die Bestätigung.".
        """
        handler.send_json(
            200, {"ok": True, **self._week_templates().save(handler.read_json())}
        )

    def _apply(self, handler: Any, _request: RouteRequest) -> None:
        """Plan a week template as draft meals.

        Request: JSON body `{"kind": string, "start_date": string, "days": [int]}`;
        `start_date` (`YYYY-MM-DD`) defaults to today and lies from today to today + 7.
        Day 1 of the template goes to `start_date`, day 2 to the next, and so on, each
        meal at its time and type; `days` (1 to 7, default all) plans only those days.
        Only a day from today to today + 7 gets drafts, and only a day without a
        draft: a day that has one is left as it is, and a template day without meals
        plans nothing.

        Response: 200 `{"ok": true, "entries", "changes", "planned", "skipped",
        "message"}`. `planned` lists the days planned; `skipped` lists `{"date",
        "reason"}` with `drafts_exist` or `outside_window`; `message` names both in
        words; `changes` are the undo references of the new drafts.

        Errors: 400 for a bad `kind` as in `POST /api/nutrition/week-templates`; 400
        for a bad date; 400 `invalid_days` for a bad `days`; 400 `draft_out_of_range` for a start outside today to today +
        7; 404 `week_template_missing` "Die Vorlage „Aufbau“ gibt es
        nicht.".
        """
        with change_history.collect_changes() as changes:
            result = self._week_templates().apply(handler.read_json())
        handler.send_json(
            200, {"ok": True, **result, "changes": _entry_changes(changes)}
        )
