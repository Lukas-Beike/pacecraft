"""Focused unit tests for the extracted IntervalsClient provider class."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from unittest.mock import Mock, patch

from server_test_support import server

from backend.errors import AppError
from backend.nutrition.wiring import intervals_calendar
from backend.providers import http as provider_http
from backend.providers.intervals import (
    NUTRITION_WELLNESS_FIELDS,
    TRAINING_WRITES_STOPPED,
    IntervalsApiClient,
)
from backend.providers.intervals_client import IntervalsClient


class IntervalsClientTests(unittest.TestCase):
    def test_server_owned_client_uses_explicit_dependencies(self) -> None:
        config = type(
            "ConfigStub",
            (),
            {
                "intervals_api_key": "test-key",
                "intervals_athlete_id": "test-athlete",
            },
        )()
        request = Mock(return_value=[])
        with patch.object(
            provider_http.JSON_HTTP_CLIENT_CACHE,
            "get",
            return_value=Mock(request=request),
        ):
            client = server.PROVIDER_TRANSPORT.intervals_client(config)
            self.assertIs(client.config, config)
            self.assertEqual(client.get("/health"), [])
        request.assert_called_once()

    def test_direct_intervals_client_instantiation_and_methods(self) -> None:
        config = type(
            "ConfigStub",
            (),
            {
                "intervals_api_key": "test-key",
                "intervals_athlete_id": "test-athlete",
            },
        )()
        request_mock = Mock(return_value=[])
        client = IntervalsClient(config, request=request_mock)
        self.assertIs(client.config, config)
        self.assertEqual(client.get("/test"), [])

    def test_injected_clock_controls_provider_local_date(self) -> None:
        config = type(
            "ConfigStub",
            (),
            {"intervals_api_key": "test-key", "intervals_athlete_id": "test-athlete"},
        )()
        now = datetime(2026, 9, 20, 22, 30, tzinfo=UTC)
        client = IntervalsClient(config, request=Mock(), now=lambda: now)
        self.assertEqual(client.local_today().isoformat(), "2026-09-20")

    def test_no_write_path_reaches_intervals(self) -> None:
        # #4866: Pacecraft sends no training to Intervals.icu; every non-GET
        # request is refused before it leaves, through the client and the API.
        config = type(
            "ConfigStub",
            (),
            {"intervals_api_key": "key", "intervals_athlete_id": "a-1"},
        )()
        request = Mock(return_value={})
        client = IntervalsClient(config, request=request)
        for call in (
            lambda: client.post("/athlete/a-1/events", {"name": "Lauf"}),
            lambda: client.put("/athlete/a-1/events/1", {"name": "Lauf"}),
            lambda: client.delete("/athlete/a-1/events/1"),
        ):
            with self.assertRaises(AppError) as refused:
                call()
            self.assertEqual(
                (409, "training_writes_stopped", TRAINING_WRITES_STOPPED),
                (
                    refused.exception.status,
                    refused.exception.reason,
                    refused.exception.message,
                ),
            )
        request.assert_not_called()
        self.assertEqual(
            "Fuelcraft sendet kein Training an Intervals.icu.", TRAINING_WRITES_STOPPED
        )
        # Only reads and the one named write remain on the client.
        for name in ("get_or_create_workout_folder", "push_workout", "sync_events"):
            self.assertFalse(hasattr(client, name), name)
        # The energy model's calendar read sends GET requests only (#4866).
        ctx = Mock()
        ctx.config.return_value = config
        ctx.clock.now.return_value = datetime(2026, 10, 12, 9, tzinfo=UTC)
        ctx.provider_transport.intervals_client.side_effect = lambda: client
        request.return_value = []
        calendar = intervals_calendar(ctx)
        with patch.object(calendar, "_store"), patch.object(calendar, "_kept"):
            calendar.refresh()
        url = (
            "https://intervals.icu/api/v1/athlete/a-1/events?oldest=2026-10-12"
            "&newest=2026-10-20&limit=500&offset=0"
        )
        self.assertEqual(
            [("GET", url)], [call.args[:2] for call in request.call_args_list]
        )

    def test_the_only_intervals_write_is_one_days_nutrition_totals(self) -> None:
        # #4867: the single named exception to the no-write rule. One endpoint,
        # the wellness record of an ISO day, and exactly four fields; nothing
        # else is ever sent, and the allowlist is the constant the client checks.
        config = type(
            "ConfigStub",
            (),
            {"intervals_api_key": "key", "intervals_athlete_id": "a/1"},
        )()
        request = Mock(return_value={})
        client = IntervalsClient(config, request=request)
        totals = {
            "kcalConsumed": 2400,
            "carbohydrates": 310.5,
            "protein": 150.0,
            "fatTotal": 70.2,
        }
        self.assertEqual(
            {"kcalConsumed", "carbohydrates", "protein", "fatTotal"},
            NUTRITION_WELLNESS_FIELDS,
        )
        client.put_nutrition_totals("2026-12-09", totals)
        args, kwargs = request.call_args
        self.assertEqual(
            (
                "PUT",
                "https://intervals.icu/api/v1/athlete/a%2F1/wellness/2026-12-09",
                {"id": "2026-12-09", **totals},
            ),
            args[:3],
        )
        self.assertEqual("intervals", kwargs["service"])
        request.reset_mock()
        refused = (
            ("2026-12-09", {**totals, "weight": 80.0}),  # another wellness field
            ("2026-12-09", {"kcalConsumed": 2400}),  # a field missing
            ("2026-12-09", {**totals, "protein": "150"}),  # not a number
            ("2026-12-09", {**totals, "protein": True}),
            ("2026-12-09/../events", totals),  # another endpoint
            ("yesterday", totals),
            ("2026-12-09", {"name": "Meal"}),  # a single meal's text
        )
        for day, fields in refused:
            with self.assertRaises(AppError) as error:
                client.put_nutrition_totals(day, fields)
            self.assertEqual("training_writes_stopped", error.exception.reason)
        request.assert_not_called()
        # Every other write method stays refused, and nothing else can write.
        for call in (
            lambda: client.post("/athlete/a/wellness/2026-12-09", totals),
            lambda: client.put("/athlete/a/wellness/2026-12-09", totals),
            lambda: client.delete("/athlete/a/wellness/2026-12-09"),
        ):
            with self.assertRaises(AppError):
                call()
        request.assert_not_called()
        writers = {
            name
            for owner in (IntervalsClient, IntervalsApiClient)
            for name in dir(owner)
            if name.split("_")[0]
            in {"put", "post", "delete", "patch", "push", "update"}
        }
        self.assertEqual({"put", "post", "delete", "put_nutrition_totals"}, writers)


if __name__ == "__main__":
    unittest.main()
