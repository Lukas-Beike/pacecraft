"""Contracts for the per-turn MCP write gate."""

from __future__ import annotations

import logging
import unittest
from typing import Any
from unittest.mock import Mock

from backend.coach.turn_write_gate import (
    MCP_CAP_GUIDANCE,
    MCP_GUIDANCE,
    CoachTurnWriteGate,
    CoachWriteGateService,
)
from backend.coach.write_gate import BULK_THRESHOLD, WRITE_CAP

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

    def test_bulk_budget_includes_records_of_resumed_receipts(self) -> None:
        receipts = [
            {"tool": "apply_training_patch", "changes": [{}] * BULK_THRESHOLD},
            {"tool": "read_profile", "changes": [{}] * 50},
        ]
        denial = denied(make_gate(receipts=receipts), "update_profile", {})
        self.assertEqual(denial["gate_reason"], "impact_not_confirmed")

    def test_resumed_budget_adds_up_the_gates_own_record_counts(self) -> None:
        # A 4-unit create stores 4 argument records, however many history rows it wrote.
        receipts = [
            {
                "tool": "apply_training_patch",
                "record_count": 4,
                "changes": [{}] * (BULK_THRESHOLD + 5),
            }
        ]
        self.assertIsNone(make_gate(receipts=receipts).denial("update_profile", {}))

        full = [{"tool": "apply_training_patch", "record_count": BULK_THRESHOLD}]
        self.assertEqual(
            denied(make_gate(receipts=full), "update_profile", {})["gate_reason"],
            "impact_not_confirmed",
        )
        # A failed call saved nothing and spends no bulk budget (#2335).
        failed = [{**full[0], "result": {"ok": False, "reason": "tool_failed"}}]
        self.assertIsNone(make_gate(receipts=failed).denial("update_profile", {}))

    def test_a_failed_write_refunds_its_bulk_records_to_the_retry(self) -> None:
        # Repro of #2335: four templates fail on a conflict; the corrected retry
        # of the same four stays within the turn's records, while a turn that
        # really writes more than the threshold is denied.
        four = {"templates": [{"action": "create"} for _ in range(4)]}
        gate = make_gate()
        self.assertIsNone(gate.denial("manage_training_templates", four))
        gate.settle({"ok": False, "reason": "planning_revision_conflict"})
        self.assertIsNone(gate.denial("manage_training_templates", four))
        gate.settle({"ok": True})
        self.assertEqual(
            denied(gate, "manage_training_templates", four)["gate_reason"],
            "impact_not_confirmed",
        )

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

    def test_cap_counts_allowed_calls_and_resumed_receipts(self) -> None:
        gate = make_gate()
        for _ in range(WRITE_CAP):
            self.assertIsNone(gate.denial("stage_training_plan", {}))
        capped = denied(gate, "stage_training_plan", {})
        self.assertEqual(capped["reason"], "write_cap_exceeded")
        self.assertIn(MCP_CAP_GUIDANCE, capped["message"])

        receipts = [{"tool": "stage_training_plan"} for _ in range(WRITE_CAP - 1)]
        receipts.append({"tool": "read_profile"})
        resumed = make_gate(receipts=receipts)
        self.assertIsNone(resumed.denial("stage_training_plan", {}))
        self.assertEqual(
            denied(resumed, "stage_training_plan", {})["reason"], "write_cap_exceeded"
        )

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
