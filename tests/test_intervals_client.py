"""Focused unit tests for the extracted IntervalsClient provider class."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from unittest.mock import Mock, patch

from server_test_support import server

from backend.errors import AppError
from backend.nutrition.wiring import intervals_calendar
from backend.providers import http as provider_http
from backend.providers.intervals import TRAINING_WRITES_STOPPED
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
            "Pacecraft sendet kein Training an Intervals.icu.", TRAINING_WRITES_STOPPED
        )
        # Only reads remain on the client.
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


if __name__ == "__main__":
    unittest.main()
