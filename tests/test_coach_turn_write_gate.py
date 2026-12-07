"""Contracts for the per-turn MCP write gate."""

from __future__ import annotations

import logging
import unittest
from typing import Any
from unittest.mock import Mock

from backend.coach.turn_write_gate import (
    MCP_GUIDANCE,
    CoachTurnWriteGate,
    CoachWriteGateService,
)

READ_ONLY = frozenset({"read_profile"})


def make_gate(
    *,
    full: bool = True,
    receipts: list[dict[str, Any]] | None = None,
    logger: logging.Logger | None = None,
) -> CoachTurnWriteGate:
    return CoachWriteGateService(
        READ_ONLY, logger or Mock(spec=logging.Logger)
    ).open_mcp_turn(receipts or [], full=full)


def denied(
    gate: CoachTurnWriteGate, tool_name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    denial = gate.denial(tool_name, arguments)
    if denial is None:
        raise AssertionError(f"{tool_name} was unexpectedly allowed")
    return denial


class TurnWriteGateTests(unittest.TestCase):
    def test_read_only_tools_are_never_gated(self) -> None:
        for full in (True, False):
            self.assertIsNone(make_gate(full=full).denial("read_profile", {}))

    def test_reversible_local_writes_pass_for_a_full_credential(self) -> None:
        gate = make_gate()
        self.assertIsNone(gate.denial("save_nutrition_entry", {}))
        self.assertIsNone(gate.denial("update_profile", {}))
        self.assertIsNone(
            gate.denial("apply_training_patch", {"changes": [{"action": "update"}]})
        )

    def test_a_read_credential_writes_nothing(self) -> None:
        gate = make_gate(full=False)
        for tool in ("update_profile", "save_nutrition_entry", "delete_competition"):
            with self.subTest(tool=tool):
                denial = denied(gate, tool, {})
                self.assertEqual(denial["status"], "not_performed")
                self.assertFalse(denial["ok"])
                self.assertEqual(denial["reason"], "write_not_authorized")
                self.assertEqual(denial["gate_reason"], "mcp_scope_denied")
                self.assertIn("Nothing was saved", denial["message"])
                self.assertIn(MCP_GUIDANCE, denial["message"])

    def test_the_default_credential_is_the_closed_one(self) -> None:
        gate = CoachWriteGateService(READ_ONLY, Mock(spec=logging.Logger))
        self.assertEqual(
            denied(gate.open_mcp_turn([]), "update_profile", {})["gate_reason"],
            "mcp_scope_denied",
        )

    def test_only_the_boolean_true_opens_a_full_gate(self) -> None:
        service = CoachWriteGateService(READ_ONLY, Mock(spec=logging.Logger))
        for scope in ("full", 1, ["full"]):
            with self.subTest(scope=scope):
                gate = service.open_mcp_turn([], full=scope)  # type: ignore[arg-type]
                self.assertEqual(
                    denied(gate, "update_profile", {})["gate_reason"],
                    "mcp_scope_denied",
                )
                direct = CoachTurnWriteGate(
                    command_receipts=[],
                    read_only_tools=READ_ONLY,
                    logger=Mock(spec=logging.Logger),
                    full=scope,  # type: ignore[arg-type]
                )
                self.assertEqual(
                    denied(direct, "update_profile", {})["gate_reason"],
                    "mcp_scope_denied",
                )

    def test_unknown_non_read_tool_fails_closed(self) -> None:
        denial = denied(make_gate(), "brand_new_write_tool", {})
        self.assertEqual(denial["gate_reason"], "unknown_tool")

    def test_an_unnamed_removal_is_denied_with_the_app_guidance(self) -> None:
        for tool, arguments in (
            ("manage_training_templates", {"templates": [{"action": "delete"}]}),
            ("manage_nutrition_products", {"payload": {"action": "cleanup"}}),
            ("save_body_entry", {"replace": True}),
        ):
            with self.subTest(tool=tool):
                denial = denied(make_gate(), tool, arguments)
                self.assertEqual(denial["gate_reason"], "impact_not_confirmed")
                self.assertIn(MCP_GUIDANCE, denial["message"])
        # A named pair passes.
        self.assertIsNone(make_gate().denial("delete_competition", {}))

    def test_a_failed_write_refunds_its_bulk_records_to_the_retry(self) -> None:
        # #2335: a gap fill that failed saved no product, so its corrected
        # retry is still the turn's first; once it succeeded, a further one is bulk.
        fill = "fill_nutrition_product_gaps"
        one: dict[str, Any] = {"products": [{}]}
        gate = make_gate()
        self.assertIsNone(gate.denial(fill, one))
        gate.settle({"ok": False, "reason": "planning_revision_conflict"})
        self.assertEqual(frozenset(), gate.impact(fill, one))
        self.assertIsNone(gate.denial(fill, one))
        gate.settle({"ok": True})
        self.assertEqual(frozenset({"bulk"}), gate.impact(fill, one))

    def test_a_resumed_gap_fill_counts_each_product_once(self) -> None:
        # Receipts keep the product ids: two calls for p1 are one product, so a
        # further call for p1 is not bulk; a second product is (#2336).
        fill = "fill_nutrition_product_gaps"
        receipts = [
            {"tool": fill, "record_count": 1, "record_ids": ["p1"]},
            {"tool": fill, "record_count": 1, "record_ids": ["p1"]},
        ]
        for products, impact in ((["p1"], frozenset()), (["p2"], frozenset({"bulk"}))):
            with self.subTest(products=products):
                gate = make_gate(receipts=receipts)
                arguments = {"products": [{"id": item} for item in products]}
                self.assertEqual(impact, gate.impact(fill, arguments))
        # A failed call saved nothing and counts no product.
        failed = [{**receipts[0], "result": {"ok": False, "reason": "tool_failed"}}]
        gate = make_gate(receipts=failed)
        self.assertEqual(frozenset(), gate.impact(fill, {"products": [{"id": "p2"}]}))

    def test_remote_writes_pass_only_for_the_tools_that_name_a_sync(self) -> None:
        gate = make_gate()
        denial = denied(gate, "start_intervals_plan_sync", {})
        self.assertEqual(denial["gate_reason"], "mcp_sync_scope")
        remote_flag = {"_request": {"remote_write": True}}
        denial = denied(gate, "apply_training_patch", remote_flag)
        self.assertEqual(denial["gate_reason"], "remote_not_requested")
        self.assertIsNone(
            gate.denial(
                "start_intervals_plan_sync",
                {"_request": {"sync_scope": "selected", "remote_write": True}},
            )
        )

    def test_a_denial_names_the_app_and_no_provider(self) -> None:
        garmin_push: dict[str, Any] = {"entries": []}
        for tool, arguments, reason in (
            ("push_strength_to_garmin", garmin_push, "remote_garmin_not_requested"),
            ("start_intervals_plan_sync", {}, "mcp_sync_scope"),
        ):
            with self.subTest(tool=tool, reason=reason):
                denial = denied(make_gate(), tool, arguments)
                self.assertEqual(denial["gate_reason"], reason)
                self.assertEqual(denial["reason"], "write_not_authorized")
                self.assertIn("Pacecraft", denial["message"])
                for provider in ("Garmin", "Wahoo", "Intervals"):
                    self.assertNotIn(provider, denial["message"])

    def test_no_number_of_calls_in_a_turn_is_denied(self) -> None:
        gate = make_gate()
        for _ in range(30):
            self.assertIsNone(gate.denial("stage_training_plan", {}))
        receipts = [{"tool": "stage_training_plan"} for _ in range(30)]
        resumed = make_gate(receipts=receipts)
        self.assertIsNone(resumed.denial("stage_training_plan", {}))

    def test_denial_is_logged_with_tool_domain_and_reason_only(self) -> None:
        logger = Mock(spec=logging.Logger)
        gate = make_gate(logger=logger)
        gate.denial(
            "manage_training_templates",
            {"templates": [{"action": "delete"}], "note": "synthetic-secret-token"},
        )
        logger.warning.assert_called_once_with(
            "Coach write denied",
            extra={
                "event": "coach_write_denied",
                "context": {
                    "tool": "manage_training_templates",
                    "domain": "planning",
                    "reason": "impact_not_confirmed",
                },
            },
        )
        gate.denial("synthetic-secret-token", {})
        self.assertEqual(
            logger.warning.call_args.kwargs["extra"]["context"]["tool"], "unknown"
        )
