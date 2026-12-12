"""Authenticated routes for the one-tap relog of frequent meals (#4915)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend import change_history
from backend.errors import AppError
from backend.http_api.route_table import Access, Route, RouteRequest
from backend.nutrition.frequent_meals import FrequentMealsService

FREQUENT_PATH = "/api/nutrition/frequent"
RELOG_PATH = "/api/nutrition/entry/relog"


class NutritionRelogRoutes:
    """The frequent meals of a meal type and the copy of stored meals."""

    def __init__(self, service: Callable[[], FrequentMealsService]) -> None:
        self._service = service

    def routes(self) -> list[Route]:
        return [
            Route("GET", FREQUENT_PATH, Access.SESSION, self._frequent),
            Route(
                "POST",
                RELOG_PATH,
                Access.SESSION_CSRF,
                self._relog,
                replayable=True,
            ),
        ]

    def _frequent(self, handler: Any, request: RouteRequest) -> None:
        """The meals the athlete logs most often as one meal type.

        Request: query `meal_type` (`breakfast`, `lunch`, `dinner` or `snack`) and
        `date` (`YYYY-MM-DD`, default today; the day to log on).

        Response: 200 `{"ok": true, "meal_type", "frequent", "previous"}`. `frequent`
        lists at most 3 meals of the last 60 days, each `id` (its latest entry),
        `description`, `kcal` and `count`, the most often logged first, then the
        newest. `previous` is `{"date", "count"}`: the day before `date` and how many
        meals of this type it has (at most 20).

        Errors: 400 "Ungültiger Mahlzeittyp. Erlaubt sind: breakfast, lunch, dinner,
        snack."; 400 "Ungültiges Datumsformat '{value}'. Erwartet wird YYYY-MM-DD.".
        """
        query = request.query
        found = self._service().read(
            query.get("meal_type", [""])[0], query.get("date", [""])[0]
        )
        handler.send_json(200, {"ok": True, **found})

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
        the same key on another path answers 409.

        Response: 200 `{"ok": true, "entries", "changes", "remote"}`; `changes` are the
        undo references of the new entries, in order.

        Errors: 404 "Mahlzeit nicht gefunden."; 404 "An diesem Tag gibt es keine
        Mahlzeit dieser Art."; 400 for a bad date or meal type as in
        `GET /api/nutrition/frequent`.
        """
        payload = handler.read_json()
        if not isinstance(payload, dict):
            raise AppError(400, "Ernährungseintrag muss ein Objekt sein.")
        with change_history.collect_changes() as changes:
            result = self._service().relog(payload)
        handler.send_json(
            200,
            {
                "ok": True,
                **result,
                "changes": [
                    item for item in changes if item["entity_type"] == "nutrition_entry"
                ],
            },
        )
