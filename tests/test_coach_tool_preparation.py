"""Direct contracts for structured Coach action preparation."""

from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import Mock

from backend.coach.dialogue_action import CoachDialogueActionService
from backend.coach.tool_preparation import CoachStructuredToolPreparationService
from backend.errors import AppError


class StructuredToolPreparationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dialogue_action = Mock(spec=CoachDialogueActionService)
        self.planning_authority = Mock()
        self.read_only_tools = frozenset({"get_profile", "get_sync_job"})
        self.service = CoachStructuredToolPreparationService(
            self.dialogue_action,
            self.read_only_tools,
        )

    @staticmethod
    def metadata(
        name: str,
        arguments: dict[str, Any] | None = None,
        action: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "name": name,
            "arguments": arguments if arguments is not None else {},
            "action": action if action is not None else {"authorization_scope": []},
        }

    @staticmethod
    def assert_app_error(
        test: unittest.TestCase, expected_status: int, expected_reason: str, call
    ) -> None:
        with test.assertRaises(AppError) as raised:
            call()
        test.assertEqual(raised.exception.status, expected_status)
        test.assertEqual(raised.exception.reason, expected_reason)

    def test_paused_or_cancelled_turn_blocks_mutating_tools(self) -> None:
        for question, cancelled in (("Which plan?", False), ("", True)):
            with self.subTest(question=bool(question), cancelled=cancelled):
                self.assert_app_error(
                    self,
                    409,
                    "request_paused",
                    lambda question=question, cancelled=cancelled: self.service.prepare(
                        self.metadata("update_training_plan"),
                        [],
                        question=question,
                        cancelled=cancelled,
                        context={},
                        allow_mutations=True,
                    ),
                )
        self.dialogue_action.classify.assert_not_called()

    def test_readonly_tools_skip_classifier(self) -> None:
        metadata = self.metadata("get_profile")
        result = self.service.prepare(
            metadata,
            [],
            question="pending",
            cancelled=False,
            context={},
            allow_mutations=False,
        )
        self.assertIs(result, metadata["action"])
        self.dialogue_action.classify.assert_not_called()

    def test_round_pause_blocks_writes_but_allows_reads(
        self,
    ) -> None:
        self.assert_app_error(
            self,
            409,
            "request_paused",
            lambda: self.service.prepare(
                self.metadata("save_checkin"),
                [],
                question="",
                cancelled=False,
                context={},
                allow_mutations=True,
                paused=True,
            ),
        )
        for name in ("get_profile",):
            with self.subTest(name=name):
                metadata = self.metadata(name)
                result = self.service.prepare(
                    metadata,
                    [],
                    question="",
                    cancelled=False,
                    context={},
                    allow_mutations=True,
                    paused=True,
                )
                self.assertIs(result, metadata["action"])
        self.dialogue_action.classify.assert_not_called()

    def test_allow_mutations_is_forwarded_to_dialogue_authorization(self) -> None:
        self.dialogue_action.classify.side_effect = AppError(
            403, "denied", reason="intent_scope_denied"
        )
        self.assert_app_error(
            self,
            403,
            "intent_scope_denied",
            lambda: self.service.prepare(
                self.metadata("update_training_plan"),
                [],
                question="",
                cancelled=False,
                context={"current_user_message_id": "synthetic"},
                allow_mutations=False,
            ),
        )
        self.dialogue_action.classify.assert_called_once_with(
            "update_training_plan",
            {},
            {"current_user_message_id": "synthetic"},
            allow_mutations=False,
        )

    def test_remote_write_is_blocked_by_unresolved_local_failure(self) -> None:
        action = {"request": {"remote_write": True}}
        self.dialogue_action.classify.return_value = action
        receipts = [
            {
                "tool": "update_training_plan",
                "step_key": "local-step",
                "result": {"ok": False, "reason": "tool_failed"},
            }
        ]
        self.assert_app_error(
            self,
            409,
            "request_dependency",
            lambda: self.service.prepare(
                self.metadata("start_intervals_plan_sync"),
                receipts,
                question="",
                cancelled=False,
                context={},
                allow_mutations=True,
            ),
        )
        self.planning_authority.pending_plan_push_entries.assert_not_called()

    def test_intervals_refresh_gets_wait_flag_without_inventing_a_period(
        self,
    ) -> None:
        self.dialogue_action.classify.return_value = {"target_system": "garmin"}
        arguments: dict[str, Any] = {}
        result = self.service.prepare(
            self.metadata("start_provider_refresh", arguments),
            [],
            question="",
            cancelled=False,
            context={},
            allow_mutations=True,
        )
        self.assertEqual(arguments, {"_wait_for_completion": True})
        self.assertEqual(result["target_system"], "garmin")

    def test_intervals_refresh_preserves_selected_period(self) -> None:
        self.dialogue_action.classify.return_value = {"target_system": "garmin"}
        arguments = {"days": 12}
        self.service.prepare(
            self.metadata("start_provider_refresh", arguments),
            [],
            question="",
            cancelled=False,
            context={},
            allow_mutations=True,
        )
        self.assertEqual(arguments, {"days": 12, "_wait_for_completion": True})

    def test_get_sync_job_receives_object_scope_without_reclassification(self) -> None:
        action = {"authorization_scope": ["old"]}
        metadata = self.metadata("get_sync_job", {"job_id": "job-123"}, action)
        result = self.service.prepare(
            metadata,
            [],
            question="",
            cancelled=False,
            context={},
            allow_mutations=True,
        )
        self.assertIs(result, action)
        self.assertEqual(action["authorization_scope"], ["sync_job:job-123"])
        self.dialogue_action.classify.assert_not_called()

    def test_selected_sync_preserves_explicit_selection(self) -> None:
        action = {"authorization_scope": [], "request": {"sync_scope": "selected"}}
        self.dialogue_action.classify.return_value = action
        selected = [{"library_workout_id": "unit-a", "expected_payload_hash": "hash-a"}]
        arguments = {"entries": selected}
        self.service.prepare(
            self.metadata("start_intervals_plan_sync", arguments),
            [],
            question="",
            cancelled=False,
            context={},
            allow_mutations=True,
        )
        self.assertIs(arguments["entries"], selected)
        self.planning_authority.pending_plan_push_entries.assert_not_called()


if __name__ == "__main__":
    unittest.main()
