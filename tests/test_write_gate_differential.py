"""The write gate still decides every case as the gate before the Coach removal.

``tests/fixtures/write_gate_golden.json`` holds what the gate of commit
44dcb05a9 (the classifier and the MCP authorities, before #4404 slice 5)
decided for a Schreibend credential over the cases enumerated below: allowed,
domain, reason and the turn counters afterwards. The cases are fully enumerated
(tools x argument shapes x turn states), so no random seed exists and the order
is fixed. A Lesend credential is checked directly: every write is denied.

A changed decision, or a new tool, fails here on purpose: review the change,
then regenerate with ``python scripts/regenerate_write_gate_golden.py``
(the current gate; pass ``--old-gate FILE`` to record another baseline).
"""

import copy
import itertools
import json
import unittest
from pathlib import Path
from typing import Any

from backend.coach import write_gate as gate
from backend.coach.tool_specs import TOOL_SPECS

FIXTURE = Path(__file__).parent / "fixtures" / "write_gate_golden.json"
UNKNOWN_TOOL = "brand_new_write_tool"
SEQUENCE_BASE = 0x100
PLAN = {"_request": {"scope": ["training_plan:p1"]}}
ARGUMENTS: tuple[dict[str, Any] | None, ...] = (
    None,
    {},
    PLAN,
    {"_request": {"scope": []}},
    {"_request": {"scope": ["training_plan:a", "training_plan:b"]}},
    {"_request": {"scope": ["training_plan:"]}},
    {"_request": {"remote_write": True}},
    {"_request": {"remote_write": True, "sync_scope": "selected"}},
    {"_request": {"sync_scope": "created"}},
    {"_request": {"sync_scope": "all_pending"}},
    {"_request": {"sync_scope": "selected"}, "repair": True},
    {"sync_illness_to_intervals": True},
    {"full_resync": True, "_request": {"target": "garmin"}},
    {"_request": {"target": "garmin"}},
    {"entries": [{"local_id": "u1"}]},
    {"entries": [{"local_id": "u1", "remove": True}]},
    {"entries": [{"local_id": "u1"}, {"local_id": "u2", "remove": True}]},
    {"entries": []},
    {"replace": True},
    {"replace": False},
    {"kind": "weight", "replace": True},
    {"payload": {"action": "favorite"}},
    {"payload": {"action": "archive"}},
    {"payload": {"action": "forget"}},
    {"payload": {"action": "cleanup"}},
    {"payload": {"action": "delete"}},
    {"payload": {"status": "archived"}},
    {"payload": {"status": "archiviert"}},
    {"payload": {"status": "Archived", "action": "update"}},
    {"payload": {"status": "archived", "action": "delete"}},
    {"payload": {"status": "active"}},
    {"impact": None},
    {"impact": "x"},
    {"impact": "x", "series": True},
    {"changes": [{"action": "delete"}]},
    {"changes": [{"action": " Delete "}]},
    {"changes": [{"action": "archive"}]},
    {"changes": [{"action": "update"}] * 7},
    {"changes": [{"action": "update"}] * 8},
    {"templates": [{"action": "archive"}]},
    {"templates": [{"action": "delete"}]},
    {"templates": [{"action": "create"}] * 8},
    {"entries": [{}] * 8},
    {"products": [{}]},
    {"products": [{}] * 2},
    {"products": [{"id": "p1"}, {"id": "p1"}]},
    {"products": [{"id": "p1"}, {"id": "p2"}]},
    {"thresholds": {"run": {"lt1_hr": None}}},
    {"approved": True},
    {"workouts": [{}] * 50},
)
STATES: tuple[dict[str, Any], ...] = (
    {},
    {"records_count": 7},
    {"records_count": 21},
    {"writes_count": 25},
    {"writes_count": 25, "records_count": 7},
    {"tool_records": {"fill_nutrition_product_gaps": 1}, "records_count": 1},
    # Product ids the turn already touched: a distinct-record tool counts them once.
    {
        "tool_records": {"fill_nutrition_product_gaps": 1},
        "tool_record_ids": {"fill_nutrition_product_gaps": frozenset({"p1"})},
        "records_count": 1,
    },
    {
        "tool_records": {"fill_nutrition_product_gaps": 2},
        "tool_record_ids": {"fill_nutrition_product_gaps": frozenset({"p1", "p2"})},
        "records_count": 2,
    },
)


def tools():
    return sorted({s.name for s in TOOL_SPECS if s.effect != "read"}) + [UNKNOWN_TOOL]


def cases():
    return itertools.product(tools(), ARGUMENTS, STATES)


def outcome(decision, state):
    """A decision and the turn counters after it, as plain JSON values."""
    return [
        decision.allowed,
        decision.domain,
        decision.reason,
        state.writes_count,
        state.records_count,
        dict(sorted(state.tool_records.items())),
        {key: sorted(value) for key, value in sorted(state.tool_record_ids.items())},
    ]


def golden(decide):
    """The deduplicated table: the distinct outcomes, and the outcome of each case
    in order as one character per case (``chr(SEQUENCE_BASE + outcome id)``)."""
    outcomes, index, sequence = [], {}, []
    for tool, arguments, state in cases():
        result = decide(tool, copy.deepcopy(arguments), copy.deepcopy(state))
        key = json.dumps(result, sort_keys=True)
        number = index.setdefault(key, len(outcomes))
        if number == len(outcomes):
            outcomes.append(result)
        sequence.append(chr(SEQUENCE_BASE + number))
    return {"outcomes": outcomes, "sequence": "".join(sequence)}


def decide_full(tool, arguments, state_arguments):
    state = gate.TurnGateState(**state_arguments)
    decision = gate.check_write(tool, full=True, state=state, arguments=arguments)
    return outcome(decision, state)


class WriteGateGoldenTests(unittest.TestCase):
    def test_a_schreibend_credential_is_decided_as_before_the_removal(self):
        expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
        table = golden(decide_full)
        self.assertEqual(
            len(expected["sequence"]),
            len(table["sequence"]),
            "the cases changed: regenerate the golden table after review",
        )
        self.assertEqual(expected["outcomes"], table["outcomes"])
        self.assertEqual(expected["sequence"], table["sequence"])

    def test_a_lesend_credential_is_denied_every_write_and_counts_nothing(self):
        for tool, arguments, state_arguments in cases():
            state = gate.TurnGateState(**copy.deepcopy(state_arguments))
            before = outcome(gate.GateDecision(False, None, ""), state)[3:]
            decision = gate.check_write(
                tool, full=False, state=state, arguments=copy.deepcopy(arguments)
            )
            self.assertFalse(decision.allowed, (tool, arguments))
            self.assertEqual("mcp_scope_denied", decision.reason, (tool, arguments))
            self.assertEqual(before, outcome(decision, state)[3:], (tool, arguments))

    def test_the_golden_table_is_compact_and_names_its_baseline(self):
        expected = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual("44dcb05a9", expected["baseline"])
        self.assertLess(len(expected["outcomes"]), 400)
        self.assertLess(FIXTURE.stat().st_size, 100_000)


if __name__ == "__main__":
    unittest.main()
