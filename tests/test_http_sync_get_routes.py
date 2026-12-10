"""Direct contract tests for authenticated sync GET routes."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from support import dispatch_route

from backend.http_api.sync_get import SyncGetRoutes


class FakeHandler:
    def __init__(self, path: str = "") -> None:
        self.path = path
        self.responses: list[tuple[int, object]] = []

    def send_json(self, status: int, payload: object) -> None:
        self.responses.append((status, payload))


class SyncGetRoutesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.queue = Mock()
        self.sync_state = Mock()
        self.queue_factory = Mock(return_value=self.queue)
        self.sync_state_factory = Mock(return_value=self.sync_state)
        self.routes = SyncGetRoutes(self.queue_factory, self.sync_state_factory)
        self.handler = FakeHandler()

    def test_sync_job_payload_and_exact_path_pattern(self) -> None:
        self.queue.state.return_value = {"id": "a1-b2", "state": "running"}
        self.assertTrue(
            dispatch_route(self.routes, self.handler, "/api/sync/jobs/a1-b2")
        )
        self.assertEqual(self.handler.responses, [(200, self.queue.state.return_value)])
        self.queue.state.assert_called_once_with("a1-b2")

        for path in (
            "/api/sync/jobs/",
            "/api/sync/jobs/G123",
            "/api/sync/jobs/g123",
            "/api/sync/jobs/123/extra",
        ):
            with self.subTest(path=path):
                handler = FakeHandler()
                factories = (Mock(), Mock())
                route = SyncGetRoutes(*factories)
                self.assertFalse(dispatch_route(route, handler, path))
                for factory in factories:
                    factory.assert_not_called()
                self.assertEqual(handler.responses, [])

    def test_full_resync_progress_is_read_for_the_registered_provider_only(
        self,
    ) -> None:
        resync = Mock()
        resync.progress.return_value = {"running": True, "outcome": None}
        routes = SyncGetRoutes(
            self.queue_factory,
            self.sync_state_factory,
            full_resync=lambda: resync,
            full_resync_providers={"/api/garmin/full-resync": "garmin"},
        )
        self.assertTrue(dispatch_route(routes, self.handler, "/api/garmin/full-resync"))
        self.assertEqual(
            self.handler.responses, [(200, {"running": True, "outcome": None})]
        )
        resync.progress.assert_called_once_with("garmin")

        self.assertFalse(
            dispatch_route(routes, FakeHandler(), "/api/wahoo/full-resync")
        )
        self.assertFalse(
            dispatch_route(self.routes, FakeHandler(), "/api/garmin/full-resync")
        )

    def test_sync_status_payload_is_forwarded_unchanged(self) -> None:
        payload = {"status": "idle", "jobs": [{"id": "fake"}]}
        self.sync_state.state.return_value = payload
        self.assertTrue(dispatch_route(self.routes, self.handler, "/api/sync/status"))
        self.assertEqual(self.handler.responses, [(200, payload)])
        self.sync_state.state.assert_called_once_with()

    def test_unknown_path_resolves_no_factories(self) -> None:
        self.assertFalse(dispatch_route(self.routes, self.handler, "/api/sync/other"))
        # The activity reads are gone (#4866).
        self.assertFalse(dispatch_route(self.routes, self.handler, "/api/activities"))
        self.queue_factory.assert_not_called()
        self.sync_state_factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
