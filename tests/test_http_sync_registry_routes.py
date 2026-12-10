"""Table-derived sync HTTP routes keep the literal Garmin-only contract (#4866).

The literal tables below are the surface that is left. Derived sets must equal
them exactly, and every provider route reaches the same HTTP command path.
"""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from support import dispatch_route

from backend.errors import AppError, public_error_contract
from backend.http_api.sync_commands import (
    GARMIN_FULL_RESYNC_PATH,
    GARMIN_SYNC_PATH,
    PROVIDER_NOT_CONFIGURED_MESSAGES,
    SYNC_BODY_PATHS,
    SYNC_POST_PATHS,
    SyncCommandEndpoint,
)
from backend.http_api.sync_commands_post import SyncCommandPostRoute

GARMIN_MESSAGE = (
    "Garmin ist nicht eingerichtet. Unter Mehr → Anbindungen bei Garmin anmelden "
    "oder einen Schlüssel der Garmin Personal API hinterlegen."
)
GARMIN_PERIOD_MESSAGE = (
    "Der Zeitraum für garmin muss -1 oder zwischen 1 und 90 Tagen liegen."
)
NON_INTEGER_PERIOD_MESSAGE = "Der Synchronisationszeitraum muss eine ganze Zahl sein."
POST_PATHS = frozenset(
    {"/api/sync/jobs", "/api/garmin/sync", "/api/garmin/full-resync"}
)
BODY_PATHS = POST_PATHS
RETIRED_PATHS = (
    "/api/external-calendar/sync",
    "/api/weather/sync",
    "/api/wahoo/sync",
    "/api/wahoo/full-resync",
    "/api/intervals/competitions/send",
)
NOT_CONFIGURED_MESSAGES = {"garmin": GARMIN_MESSAGE}


def _build() -> tuple[SyncCommandEndpoint, Mock, Mock]:
    """Return the endpoint with its queue and sync-state mocks."""
    queue = Mock()
    queue.enqueue.return_value = {"id": "job-1"}
    state = Mock()
    state.sync_period.return_value = 90
    state.set_sync_period.return_value = 7
    endpoint = SyncCommandEndpoint(
        queue,
        state,
        Mock(),
        lambda: "operation-1",
        {"garmin": 30},
        -1,
        provider_configured=Mock(return_value=True),
    )
    return endpoint, queue, state


class DerivedSyncTableTests(unittest.TestCase):
    def test_post_and_body_paths_equal_the_literal_tables(self) -> None:
        self.assertEqual(POST_PATHS, SYNC_POST_PATHS)
        self.assertEqual(BODY_PATHS, SYNC_BODY_PATHS)

    def test_module_path_exports_equal_literals(self) -> None:
        self.assertEqual("/api/garmin/sync", GARMIN_SYNC_PATH)
        self.assertEqual("/api/garmin/full-resync", GARMIN_FULL_RESYNC_PATH)

    def test_not_configured_messages_are_byte_identical(self) -> None:
        self.assertEqual(NOT_CONFIGURED_MESSAGES, PROVIDER_NOT_CONFIGURED_MESSAGES)

    def test_endpoint_accepts_exactly_the_garmin_routes(self) -> None:
        for path in POST_PATHS:
            with self.subTest(path=path):
                self.assertTrue(SyncCommandEndpoint.handles(path))
                self.assertEqual(
                    path in BODY_PATHS, SyncCommandEndpoint.needs_body(path)
                )
        for path in ("/api/other", *RETIRED_PATHS):
            with self.subTest(path=path):
                self.assertFalse(SyncCommandEndpoint.handles(path))


class SyncRouteDispatchTests(unittest.TestCase):
    def test_period_error_messages_are_byte_identical(self) -> None:
        cases = (
            ("/api/garmin/sync", 91, GARMIN_PERIOD_MESSAGE),
            ("/api/garmin/sync", "abc", NON_INTEGER_PERIOD_MESSAGE),
            ("/api/garmin/sync", None, NON_INTEGER_PERIOD_MESSAGE),
        )
        for path, days, expected in cases:
            with self.subTest(path=path, days=days):
                endpoint, queue, state = _build()
                state.set_sync_period.side_effect = ValueError("invalid")
                with self.assertRaises(AppError) as raised:
                    endpoint.execute(path, {"days": days})
                self.assertEqual(raised.exception.status, 400)
                self.assertEqual(expected, raised.exception.message)
                queue.enqueue.assert_not_called()

    def test_period_route_stores_the_period_and_enqueues_with_the_fixed_payload(
        self,
    ) -> None:
        endpoint, queue, state = _build()

        self.assertEqual(
            (202, {"id": "job-1"}), endpoint.execute("/api/garmin/sync", {"days": 7})
        )

        state.set_sync_period.assert_called_once_with("garmin", 7, -1)
        queue.enqueue.assert_called_once_with(
            "garmin", "refresh", {"days": 7, "reason": "manual"}, requested_by="user"
        )

    def test_job_route_validates_payload_shape_and_accepts_non_string_provider(
        self,
    ) -> None:
        endpoint, queue, _ = _build()
        with self.assertRaises(AppError) as raised:
            endpoint.execute("/api/sync/jobs", ["not", "an", "object"])
        self.assertEqual(
            public_error_contract(raised.exception), (400, "invalid_job_request")
        )
        queue.enqueue.assert_not_called()
        self.assertEqual(
            (202, {"id": "job-1"}),
            endpoint.execute(
                "/api/sync/jobs",
                {"provider": 5, "type": "refresh", "payload": {"reason": "manual"}},
            ),
        )
        queue.enqueue.assert_called_once_with(
            5, "refresh", {"reason": "manual"}, requested_by="user"
        )

    def test_unknown_path_is_rejected_by_execute(self) -> None:
        endpoint, _, _ = _build()
        for path in ("/api/other", *RETIRED_PATHS):
            with self.subTest(path=path), self.assertRaises(ValueError):
                endpoint.execute(path)


class PostRouteTableTests(unittest.TestCase):
    """The POST route handles every provider path and reads a body only where due."""

    def test_every_path_is_handled_and_reads_a_body_only_when_required(self) -> None:
        for path in sorted(POST_PATHS):
            with self.subTest(path=path):
                endpoint = Mock()
                endpoint.execute.return_value = (202, {"id": "job-9"})
                handler = Mock()
                handler.read_json.return_value = {"days": 7}
                expects_body = path in BODY_PATHS

                handled = dispatch_route(
                    SyncCommandPostRoute(Mock(return_value=endpoint)),
                    handler,
                    path,
                    method="POST",
                )

                self.assertTrue(handled)
                self.assertEqual(expects_body, handler.read_json.called)
                endpoint.execute.assert_called_once_with(
                    path, {"days": 7} if expects_body else None
                )
                handler.send_json.assert_called_once_with(202, {"id": "job-9"})

    def test_a_path_no_provider_declares_is_not_handled(self) -> None:
        for path in ("/api/wahoo/other", *RETIRED_PATHS):
            with self.subTest(path=path):
                factory = Mock()
                handler = Mock()

                handled = dispatch_route(
                    SyncCommandPostRoute(factory), handler, path, method="POST"
                )

                self.assertFalse(handled)
                factory.assert_not_called()
                handler.read_json.assert_not_called()


if __name__ == "__main__":
    unittest.main()
