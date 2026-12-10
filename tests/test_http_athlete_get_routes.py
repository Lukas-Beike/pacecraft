from __future__ import annotations

import unittest
from unittest.mock import Mock

from support import dispatch_route

from backend.http_api.athlete_get import AthleteGetRoutes


class AthleteGetRoutesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = Mock()
        self.profile = Mock()
        self.body_history = Mock(return_value={"version": 1})
        self.factories = {"profile": Mock(return_value=self.profile)}
        self.routes = AthleteGetRoutes(
            self.factories["profile"], body_history=self.body_history
        )

    def test_the_body_history_reads_the_base_or_one_longer_period(self) -> None:
        for path, days in (
            ("/api/body/history", None),
            ("/api/body/history?days=365", 365),
            ("/api/body/history?days=x", -1),
        ):
            with self.subTest(path=path):
                self.handler.reset_mock()
                self.body_history.reset_mock()
                self.assertTrue(dispatch_route(self.routes, self.handler, path))
                self.body_history.assert_called_once_with(days)
                self.handler.send_json.assert_called_once_with(200, {"version": 1})
        routes = AthleteGetRoutes(self.factories["profile"])
        self.assertFalse(dispatch_route(routes, self.handler, "/api/body/history"))

    def test_each_route_preserves_its_response_payload(self) -> None:
        self.profile.get.return_value = {"name": "Test Athlete"}
        self.assertTrue(dispatch_route(self.routes, self.handler, "/api/profile"))
        self.handler.send_json.assert_called_once_with(
            200, {"profile": {"name": "Test Athlete"}}
        )

    def test_unknown_route_returns_false_without_resolving_any_factory(self) -> None:
        for path in ("/api/not-an-athlete-read", "/api/performance", "/api/feedback"):
            self.assertFalse(dispatch_route(self.routes, self.handler, path))
        for factory in self.factories.values():
            factory.assert_not_called()
        self.handler.send_json.assert_not_called()


if __name__ == "__main__":
    unittest.main()
