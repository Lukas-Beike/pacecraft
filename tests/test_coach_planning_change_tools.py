from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import Mock

from backend.coach.planning_change_tools import CoachPlanningChangeToolService
from backend.errors import AppError


class CoachPlanningChangeToolServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.replacement = Mock()
        self.replacement.replace.return_value = {"ok": True, "replaced": 1}
        self.replacement_factory = Mock(return_value=self.replacement)
        self.service = CoachPlanningChangeToolService(self.replacement_factory)

    def test_replace_projects_period_constraints_and_selected_plan(self) -> None:
        arguments = {"payload": {"workouts": []}}
        intent = {
            "operation": "replace_training_plan",
            "authorization_scope": ["training_plan:plan-1"],
            "period": {"start": "2099-01-01", "end": "2099-01-07"},
            "request": {"constraints": ["easy week"]},
        }

        result = self.service.execute("replace_training_plan", arguments, intent)

        self.assertEqual(result, {"ok": True, "replaced": 1})
        self.replacement_factory.assert_called_once_with()
        self.replacement.replace.assert_called_once_with(
            {
                **arguments,
                "period": intent["period"],
                "constraints": ["easy week"],
            },
            selected_plan_id="plan-1",
        )

    def test_replace_allows_local_plan_scope_without_selected_plan(self) -> None:
        self.service.execute(
            "replace_training_plan",
            {"payload": {}},
            {
                "operation": "replace_training_plan",
                "authorization_scope": ["local_plan"],
            },
        )

        self.replacement.replace.assert_called_once_with(
            {"payload": {}, "period": None, "constraints": []}, selected_plan_id=None
        )

    def test_a_wrong_operation_or_scope_is_rejected_before_any_factory(self) -> None:
        replace = "replace_training_plan"
        denied = (403, "intent_scope_denied")
        two_plans = ["training_plan:plan-1", "training_plan:plan-2"]
        # (arguments, intent, (status, reason))
        cases: tuple[tuple[Any, ...], ...] = (
            ({}, {"operation": "other", "authorization_scope": ["local_plan"]}, denied),
            (
                {},
                {"operation": replace, "authorization_scope": two_plans},
                (400, "intent_scope_denied"),
            ),
            ({}, {"operation": replace, "authorization_scope": []}, denied),
        )
        for arguments, intent, expected in cases:
            with self.subTest(intent=intent):
                with self.assertRaises(AppError) as raised:
                    self.service.execute(replace, arguments, intent)

                self.assertEqual(
                    (raised.exception.status, raised.exception.reason), expected
                )
                self.replacement_factory.assert_not_called()

    def test_unknown_tool_name_returns_none_without_constructing_planning_services(
        self,
    ) -> None:
        result = self.service.execute("read_training_state", {}, {})

        self.assertIsNone(result)
        self.replacement_factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
