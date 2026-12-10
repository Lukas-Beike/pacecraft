"""Direct contracts for structured Coach receipt/effect replay lookup."""

from __future__ import annotations

import unittest
from typing import Any

from backend.coach.tool_replay import CoachStructuredToolReplayService
from backend.errors import AppError


class StructuredToolReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = CoachStructuredToolReplayService(frozenset({"get_profile"}))

    @staticmethod
    def metadata(
        *,
        call_id: str = "call-new",
        name: str = "save_nutrition_entry",
        effect_key: str = "effect-1",
    ) -> dict[str, str]:
        return {"call_id": call_id, "name": name, "effect_key": effect_key}

    @staticmethod
    def receipt(
        *,
        call_id: str = "call-old",
        name: str = "save_nutrition_entry",
        effect_key: str = "effect-1",
        result: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "call_id": call_id,
            "tool": name,
            "effect_key": effect_key,
            "result": result or {"ok": True},
        }

    def test_replays_matching_call_id_and_rejects_changed_effect(self) -> None:
        cached = self.receipt(call_id="call-1", effect_key="effect-1")
        receipts = [cached]
        result = self.service.lookup(self.metadata(call_id="call-1"), receipts)
        self.assertIs(result, cached)
        self.assert_app_error_for_changed_call_id_effect(receipts)
        self.assertEqual(receipts, [cached])

    def assert_app_error_for_changed_call_id_effect(
        self, receipts: list[dict[str, Any]]
    ) -> None:
        with self.assertRaises(AppError) as raised:
            self.service.lookup(
                self.metadata(call_id="call-1", effect_key="effect-2"), receipts
            )
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(raised.exception.reason, "tool_call_conflict")

    def test_replays_successful_mutating_effect_with_different_call_id(self) -> None:
        cached = self.receipt()
        receipts = [cached]
        self.assertIs(self.service.lookup(self.metadata(), receipts), cached)
        self.assertEqual(receipts, [cached])

    def test_does_not_replay_effect_for_read_only_tool(self) -> None:
        receipt = self.receipt(name="get_profile")
        result = self.service.lookup(self.metadata(name="get_profile"), [receipt])
        self.assertIsNone(result)

    def test_allows_exact_call_id_replay_for_read_only_tool(self) -> None:
        receipt = self.receipt(call_id="call-new", name="get_profile")
        result = self.service.lookup(self.metadata(name="get_profile"), [receipt])
        self.assertIs(result, receipt)

    def test_does_not_replay_failed_effect(self) -> None:
        failed = self.receipt(result={"ok": False})
        self.assertIsNone(self.service.lookup(self.metadata(), [failed]))


if __name__ == "__main__":
    unittest.main()
