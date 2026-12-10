"""Tests for synchronization command HTTP transport."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from support import dispatch_route

from backend.http_api.route_table import Access
from backend.http_api.sync_commands_post import SyncCommandPostRoute


class SyncCommandPostRouteTests(unittest.TestCase):
    def test_unknown_path_does_not_construct_endpoint(self) -> None:
        factory = Mock()
        handler = Mock()

        for path in ("/api/unknown", "/api/sync/jobs/abc-123/resolve"):
            with self.subTest(path=path):
                self.assertFalse(
                    dispatch_route(
                        SyncCommandPostRoute(factory), handler, path, method="POST"
                    )
                )
        factory.assert_not_called()
        handler.read_json.assert_not_called()
        handler.send_json.assert_not_called()

    def test_a_retired_command_is_not_a_route(self) -> None:
        factory = Mock()
        handler = Mock()

        for path in ("/api/weather/sync", "/api/intervals/competitions/send"):
            with self.subTest(path=path):
                self.assertFalse(
                    dispatch_route(
                        SyncCommandPostRoute(factory), handler, path, method="POST"
                    )
                )
        factory.assert_not_called()
        handler.read_json.assert_not_called()

    def test_every_sync_route_is_a_csrf_session_route(self) -> None:
        routes = SyncCommandPostRoute(Mock()).routes()

        self.assertEqual(
            {"/api/sync/jobs", "/api/garmin/sync", "/api/garmin/full-resync"},
            {route.path for route in routes},
        )
        self.assertEqual({Access.SESSION_CSRF}, {route.access for route in routes})

    def test_body_command_reads_json_before_constructing_endpoint(self) -> None:
        order: list[str] = []
        endpoint = Mock()
        endpoint.execute.return_value = (202, {"id": "job-4"})
        handler = Mock()
        handler.read_json.side_effect = lambda: order.append("body") or {"days": 7}

        def make_endpoint() -> Mock:
            order.append("endpoint")
            return endpoint

        dispatch_route(
            SyncCommandPostRoute(make_endpoint),
            handler,
            "/api/garmin/sync",
            method="POST",
        )

        self.assertEqual(order, ["body", "endpoint"])
        endpoint.execute.assert_called_once_with("/api/garmin/sync", {"days": 7})


if __name__ == "__main__":
    unittest.main()
