"""The athlete's approval of a staged plan draft over the real services (#4645)."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from server_test_support import ServerTestCase, server

from backend.errors import AppError
from backend.http_api.route_table import Access, RouteRequest

MCP_CONVERSATION = "mcp:synthetic-credential"


class PlanDraftRouteTests(ServerTestCase):
    def stage(self, conversation_id: str = MCP_CONVERSATION) -> str:
        """A draft that passes the plan checks: its units name a library template and a focus."""
        unit = {
            "sport": "Ride",
            "description": "- 30m 60%",
            "duration_minutes": 30,
        }
        template = server.PLANNING_DATA.workout_library().create_template(
            {**unit, "name": "Grundlage"}
        )
        service = server.COACH_PLANNING_TOOLS.training_plan_artifact_service()
        return service.stage(
            {
                "payload": {
                    "plan_name": "Halbmarathon Aufbau",
                    "goal": "Halbmarathon",
                    "workouts": [
                        {
                            **unit,
                            "date": day,
                            "name": "Grundlage",
                            "template_id": template["id"],
                            "session_focus": "endurance",
                        }
                        for day in ("2099-01-05", "2099-01-07")
                    ],
                }
            },
            conversation_id,
            "mcp:turn",
        )["artifact_id"]

    @staticmethod
    def call(method: str, path: str, body: dict | None = None):
        found = server.HTTP_API.route_table.match(method, path)
        assert found is not None, path
        route, params = found
        handler = Mock(read_json=Mock(return_value=body or {}), send_json=Mock())
        route.handle(handler, RouteRequest(path, params, {}, {}))
        return route, handler.send_json.call_args.args

    @staticmethod
    def plan_names() -> list[str]:
        return [plan["name"] for plan in server.APP.planning.training_plan().list()]

    def test_routes_need_a_session_and_writes_need_the_csrf_token(self) -> None:
        access = []
        for method, path in (
            ("GET", "/api/training-plans/drafts"),
            ("POST", "/api/training-plans/drafts/x/approve"),
            ("POST", "/api/training-plans/drafts/x/discard"),
        ):
            match = server.HTTP_API.route_table.match(method, path)
            self.assertIsNotNone(match, path)
            assert match is not None
            access.append(match[0].access)
        self.assertEqual(
            [Access.SESSION, Access.SESSION_CSRF, Access.SESSION_CSRF], access
        )

    def test_a_draft_staged_over_mcp_is_listed_and_approved_with_receipt_and_undo(
        self,
    ) -> None:
        artifact_id = self.stage()

        _, (status, listed) = self.call("GET", "/api/training-plans/drafts")
        [draft] = listed["drafts"]
        self.assertEqual(200, status)
        self.assertEqual(
            ("Halbmarathon Aufbau", "2099-01-05", "2099-01-07", 2, False),
            (
                draft["name"],
                draft["start_date"],
                draft["end_date"],
                draft["unit_count"],
                draft["stale"],
            ),
        )
        self.assertEqual([], self.plan_names())

        _, (status, body) = self.call(
            "POST", f"/api/training-plans/drafts/{artifact_id}/approve"
        )

        self.assertEqual((200, "committed"), (status, body["status"]))
        self.assertEqual(["Halbmarathon Aufbau"], self.plan_names())
        self.assertTrue(body["plan_id"])
        self.assertEqual(2, len(body["library_entry_ids"]))
        # The plan and its two units form one undo batch.
        self.assertEqual(3, len(body["changes"]))
        self.assertEqual(
            [], self.call("GET", "/api/training-plans/drafts")[1][1]["drafts"]
        )

        undone = server.HISTORY.undo_service().apply_batch({"changes": body["changes"]})

        self.assertEqual("undone", undone["status"])
        self.assertEqual([], self.plan_names())

    def test_a_stale_draft_is_refused_and_stays_listed(self) -> None:
        artifact_id = self.stage()
        with server.database_manager.unit_of_work() as db:
            db.execute("UPDATE planning_state SET revision=revision+1 WHERE id=1")

        with self.assertRaises(AppError) as refused:
            self.call("POST", f"/api/training-plans/drafts/{artifact_id}/approve")

        self.assertEqual("planning_revision_conflict", refused.exception.reason)
        [draft] = self.call("GET", "/api/training-plans/drafts")[1][1]["drafts"]
        self.assertTrue(draft["stale"])
        self.assertEqual([], self.plan_names())

    def test_discard_closes_the_draft_without_a_plan(self) -> None:
        artifact_id = self.stage()

        _, (status, body) = self.call(
            "POST", f"/api/training-plans/drafts/{artifact_id}/discard"
        )

        self.assertEqual((200, "discarded"), (status, body["status"]))
        self.assertEqual(
            [], self.call("GET", "/api/training-plans/drafts")[1][1]["drafts"]
        )
        self.assertEqual([], self.plan_names())
        with self.assertRaises(AppError) as again:
            self.call("POST", f"/api/training-plans/drafts/{artifact_id}/approve")
        self.assertEqual("artifact_not_available", again.exception.reason)


if __name__ == "__main__":
    unittest.main()
