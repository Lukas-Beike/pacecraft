"""The replan routes recalculate and apply the adaptive preview (#4020)."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from support import dispatch_route

from backend import change_history
from backend.errors import AppError
from backend.http_api.adaptive_replan_post import AdaptiveReplanPostRoutes
from backend.planning.plan_guard_service import PlanCheckError

ID = "12345678-1234-5678-1234-567812345678"


class AdaptiveReplanPostRoutesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = Mock()
        self.routes = AdaptiveReplanPostRoutes(lambda: self.service)

    @staticmethod
    def handler(payload):
        return SimpleNamespace(read_json=Mock(return_value=payload), send_json=Mock())

    def post(self, path, payload):
        handler = self.handler(payload)
        self.assertTrue(dispatch_route(self.routes, handler, path, method="POST"))
        return handler.send_json.call_args.args

    def test_apply_needs_the_confirmation_and_returns_one_undo_batch(self) -> None:
        path = "/api/planning/replan/apply"
        with self.assertRaises(AppError) as raised:
            self.post(path, {"adjustment_id": ID})
        self.assertEqual("confirmation_required", raised.exception.reason)
        self.service.apply.assert_not_called()

        def applied(*_args, **_kwargs):
            changes = change_history._collected_changes.get()
            changes.append(
                {"id": "c1", "entity_type": "planned_unit", "after_hash": "h1"}
            )
            changes.append(
                {"id": "c2", "entity_type": "planned_unit", "after_hash": "h2"}
            )
            return {"status": "ok", "id": ID, "updated": 2}

        self.service.apply.side_effect = applied

        status, body = self.post(
            path,
            {
                "adjustment_id": ID,
                "confirmed": True,
                "accept_plan_findings": ["illness_hard"],
            },
        )

        # Without the switch the route never asks for the Intervals.icu write.
        self.service.apply.assert_called_once_with(
            ID, ["illness_hard"], sync_illness_to_intervals=False
        )
        self.assertEqual(
            (
                200,
                2,
                [{"id": "c1", "after_hash": "h1"}, {"id": "c2", "after_hash": "h2"}],
            ),
            (status, body["updated"], body["changes"]),
        )

    def test_the_athletes_switch_reaches_the_service_and_only_as_a_boolean(
        self,
    ) -> None:
        # #4646: the Intervals.icu write of an illness pause is the explicit field.
        path = "/api/planning/replan/apply"
        self.service.apply.return_value = {"status": "ok", "id": ID, "updated": 1}

        self.post(
            path,
            {"adjustment_id": ID, "confirmed": True, "sync_illness_to_intervals": True},
        )
        self.service.apply.assert_called_once_with(
            ID, None, sync_illness_to_intervals=True
        )

        self.service.apply.reset_mock()
        invalid: tuple[object, ...] = ("true", 1, None, [], {"on": True})
        for value in invalid:
            with self.assertRaises(AppError) as raised:
                self.post(
                    path,
                    {
                        "adjustment_id": ID,
                        "confirmed": True,
                        "sync_illness_to_intervals": value,
                    },
                )
            self.assertEqual(400, raised.exception.status)
        self.service.apply.assert_not_called()

    def test_a_fresh_preview_is_computed_on_request(self) -> None:
        # #4404 G10: "Plan prüfen" recalculates the preview; nothing is applied.
        preview = Mock()
        preview.preview.return_value = {"id": ID, "status": "preview", "changes": []}
        routes = AdaptiveReplanPostRoutes(lambda: self.service, lambda: preview)
        handler = self.handler({})
        path = "/api/planning/replan/preview"
        self.assertTrue(dispatch_route(routes, handler, path, method="POST"))
        handler.send_json.assert_called_once_with(
            200, {"id": ID, "status": "preview", "changes": []}
        )
        self.service.apply.assert_not_called()
        # Without the preview service the route is not offered.
        self.assertFalse(dispatch_route(self.routes, handler, path, method="POST"))

    def test_an_illness_check_answers_for_a_second_tap(self) -> None:
        self.service.apply.side_effect = PlanCheckError(
            [{"code": "illness_hard", "message": "m"}]
        )

        with self.assertRaises(AppError) as raised:
            self.post(
                "/api/planning/replan/apply", {"adjustment_id": ID, "confirmed": True}
            )

        self.assertEqual(
            (409, "illness_hard"), (raised.exception.status, raised.exception.reason)
        )


if __name__ == "__main__":
    unittest.main()
