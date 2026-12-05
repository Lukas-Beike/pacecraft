import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call

from support import dispatch_route

from backend.http_api.planning_get import PlanningGetRoutes


class PlanningGetRoutesTests(unittest.TestCase):
    def setUp(self):
        self.handler = SimpleNamespace(path="", send_json=Mock())
        self.plan = Mock()
        self.weather = Mock()
        self.library = Mock()
        self.routes = PlanningGetRoutes(
            Mock(return_value=self.plan),
            Mock(return_value=self.weather),
            Mock(return_value=self.library),
        )

    def test_plan_uses_first_local_value_and_returns_json(self):
        self.handler.path = "/api/plan?local=1&local=0"
        self.plan.read_public.return_value = {"plans": []}

        self.assertTrue(dispatch_route(self.routes, self.handler, "/api/plan"))

        self.plan.read_public.assert_called_once_with(local_only=True)
        self.handler.send_json.assert_called_once_with(200, {"plans": []})
        self.weather.state.assert_not_called()
        self.library.page.assert_not_called()

    def test_weather_uses_first_local_value(self):
        self.handler.path = "/api/weather?local=0&local=1"
        self.weather.state.return_value = {"configured": True}

        self.assertTrue(dispatch_route(self.routes, self.handler, "/api/weather"))

        self.weather.state.assert_called_once_with(local_only=False)
        self.handler.send_json.assert_called_once_with(200, {"configured": True})

    def test_library_passes_first_cursor_and_limit_values(self):
        self.handler.path = "/api/library?cursor=first&cursor=second&limit=7&limit=9"
        self.library.page.return_value = {"workouts": []}

        self.assertTrue(dispatch_route(self.routes, self.handler, "/api/library"))

        self.library.page.assert_called_once_with("first", "7")
        self.handler.send_json.assert_called_once_with(200, {"workouts": []})

    def test_query_defaults_match_previous_handler_contract(self):
        self.handler.path = "/api/plan"
        self.plan.read_public.return_value = {"plans": []}
        dispatch_route(self.routes, self.handler, "/api/plan")
        self.plan.read_public.assert_called_once_with(local_only=False)

        self.handler.path = "/api/weather"
        dispatch_route(self.routes, self.handler, "/api/weather")
        self.weather.state.assert_called_once_with(local_only=False)

        self.handler.path = "/api/library"
        dispatch_route(self.routes, self.handler, "/api/library")
        self.library.page.assert_called_once_with(None, None)

    def test_blocked_days_pass_the_listed_dates_to_the_unit_service(self):
        unit = Mock()
        unit.blocked_days.return_value = {"2026-09-22": ["Reise"]}
        routes = PlanningGetRoutes(
            Mock(return_value=self.plan),
            Mock(return_value=self.weather),
            Mock(return_value=self.library),
            Mock(return_value=unit),
        )
        self.handler.path = (
            "/api/planned-units/abc/blocked-days?dates=2026-09-22, 2026-09-23,"
        )

        self.assertTrue(
            dispatch_route(routes, self.handler, "/api/planned-units/abc/blocked-days")
        )

        unit.blocked_days.assert_called_once_with("abc", ["2026-09-22", "2026-09-23"])
        self.handler.send_json.assert_called_once_with(
            200, {"blocked": {"2026-09-22": ["Reise"]}}
        )

    def test_library_blocked_days_pass_the_listed_dates_to_the_plan_service(self):
        service = Mock()
        service.blocked_days.return_value = {"2026-09-22": ["Reise"]}
        routes = PlanningGetRoutes(
            Mock(return_value=self.plan),
            Mock(return_value=self.weather),
            Mock(return_value=self.library),
            None,
            Mock(return_value=service),
        )
        self.handler.path = "/api/library/abc/blocked-days?dates=2026-09-22"

        self.assertTrue(
            dispatch_route(routes, self.handler, "/api/library/abc/blocked-days")
        )

        service.blocked_days.assert_called_once_with("abc", ["2026-09-22"])
        self.handler.send_json.assert_called_once_with(
            200, {"blocked": {"2026-09-22": ["Reise"]}}
        )

    def test_plan_checks_return_the_guard_findings(self):
        # #4404 G5: the week's plan check reads the guard's findings, writing nothing.
        guard = Mock()
        guard.standing_findings.return_value = [{"code": "back_to_back_hard"}]
        routes = PlanningGetRoutes(
            Mock(return_value=self.plan),
            Mock(return_value=self.weather),
            Mock(return_value=self.library),
            plan_guard_service=Mock(return_value=guard),
        )
        self.handler.path = "/api/plan/checks"

        self.assertTrue(dispatch_route(routes, self.handler, "/api/plan/checks"))

        self.handler.send_json.assert_called_once_with(
            200, {"findings": [{"code": "back_to_back_hard"}]}
        )
        self.assertEqual(guard.method_calls, [call.standing_findings()])

    def test_briefing_is_a_heavy_session_read_that_needs_its_source(self):
        # #4585: the "Offen" list reads what needs attention, writing nothing.
        self.assertFalse(dispatch_route(self.routes, self.handler, "/api/briefing"))
        found = {"as_of": "2026-12-05", "open_kinds": [], "items": {}}
        read = Mock(return_value=found)
        routes = PlanningGetRoutes(
            Mock(return_value=self.plan),
            Mock(return_value=self.weather),
            Mock(return_value=self.library),
            briefing=read,
        )
        route = next(r for r in routes.routes() if r.path == "/api/briefing")
        self.assertEqual(("GET", True), (route.method, route.heavy))

        self.assertTrue(dispatch_route(routes, self.handler, "/api/briefing"))

        read.assert_called_once_with()
        self.handler.send_json.assert_called_once_with(200, found)

    def test_unknown_route_resolves_no_factory(self):
        factories = [
            Mock(return_value=self.plan),
            Mock(return_value=self.weather),
            Mock(return_value=self.library),
        ]
        routes = PlanningGetRoutes(*factories)

        self.assertFalse(dispatch_route(routes, self.handler, "/api/unknown"))

        for factory in factories:
            factory.assert_not_called()
        self.handler.send_json.assert_not_called()


if __name__ == "__main__":
    unittest.main()
