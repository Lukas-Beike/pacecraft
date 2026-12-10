"""The bootstrap over HTTP on a fresh current-schema database (#4866)."""

from __future__ import annotations

import http.client
import json
import threading
from unittest.mock import patch

from server_test_support import ServerTestCase, create_test_session, server

from backend.http_api import server as http_server_module

TRAINING_KEYS = (
    "planned",
    "calendar",
    "library",
    "plans",
    "competitions",
    "planning",
    "performance",
    "activities",
    "checkins",
    "weather",
    "external_calendar",
    "threshold_warnings",
)


READ_ROUTES = (
    "/api/profile",
    "/api/body/weight",
    "/api/body/body-fat",
    "/api/body/skinfolds",
    "/api/body/history?days=91",
    "/api/body/energy",
    "/api/nutrition/day",
    "/api/nutrition/week",
    "/api/nutrition/products",
    "/api/nutrition/templates",
    "/api/change-history",
    "/api/sync/status",
    "/api/providers/connections",
    "/api/privacy/delete/preview",
    "/api/diagnostics",
    "/api/settings/mcp",
    "/api/push",
)


class BootstrapOverHttpTests(ServerTestCase):
    def setUp(self):
        super().setUp()
        patcher = patch.object(
            server.app_config, "security_configuration_error", return_value=None
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        handler_class = server.HTTP_API.request_handler_class()
        handler_class.protocol_version = "HTTP/1.1"
        self.httpd = http_server_module.CoachHTTPServer(("127.0.0.1", 0), handler_class)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.session = create_test_session(server)

    def bootstrap(self) -> dict:
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.httpd.server_port, timeout=10
        )
        connection.request(
            "GET",
            "/api/bootstrap",
            headers={"Cookie": f"ic_session={self.session}"},
        )
        response = connection.getresponse()
        data = response.read()
        connection.close()
        self.assertEqual(response.status, 200)
        return json.loads(data)

    def test_a_fresh_database_serves_the_nutrition_and_body_state(self):
        state = self.bootstrap()

        for key in ("app", "profile", "garmin", "wahoo", "intervals", "sync"):
            self.assertIn(key, state)
        self.assertEqual(
            {"performance", "garmin", "profile"}, set(state["state_versions"])
        )

    def test_the_bootstrap_names_no_training_area(self):
        state = self.bootstrap()

        for key in TRAINING_KEYS:
            self.assertNotIn(key, state)

    def test_every_read_route_of_the_app_answers_on_a_fresh_database(self):
        for path in READ_ROUTES:
            with self.subTest(path=path):
                connection = http.client.HTTPConnection(
                    "127.0.0.1", self.httpd.server_port, timeout=30
                )
                connection.request(
                    "GET", path, headers={"Cookie": f"ic_session={self.session}"}
                )
                response = connection.getresponse()
                response.read()
                connection.close()
                self.assertLess(response.status, 500)
