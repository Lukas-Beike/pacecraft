"""MCP write gate: one authority model, the credential scope (#4404, D2).

A Lesend credential writes nothing; a Schreibend ("full") one passes what the
tables of the gate name. Nothing is confirmed by a model or an athlete's words,
so every decision is checked per scope. Since #4866 the gate knows only the
profile, nutrition, body and undo writes; no tool writes remote.
"""

import unittest
from unittest.mock import patch

from backend.coach import write_gate as gate
from backend.coach.authorization import dialogue_tools
from backend.coach.tool_registry import build_tool_contracts
from backend.coach.tool_specs import DELETE_TOOLS, TOOL_SPECS

_DELETE_TOOLS = ("delete_nutrition_entry", "delete_nutrition_template")
LESEND = "mcp_scope_denied"


def _check(tool, *, full=True, **kwargs):
    return gate.check_write(tool, full=full, **kwargs)


# (tool, arguments, a Schreibend credential's decision reason). A Lesend
# credential is denied every row with `mcp_scope_denied`.
MATRIX = (
    ("update_profile", None, "ok"),
    ("save_nutrition_entry", None, "ok"),
    ("update_nutrition_entry", None, "ok"),
    ("delete_nutrition_entry", None, "ok"),
    ("delete_nutrition_template", None, "ok"),
    ("save_nutrition_template", None, "ok"),
    ("log_nutrition_template", None, "ok"),
    ("save_nutrition_product", None, "ok"),
    ("fill_nutrition_product_gaps", {"products": [{"id": "p1"}, {"id": "p2"}]}, "ok"),
    ("manage_nutrition_products", {"payload": {"action": "favorite"}}, "ok"),
    (
        "manage_nutrition_products",
        {"payload": {"action": "archive"}},
        "impact_not_confirmed",
    ),
    (
        "manage_nutrition_products",
        {"payload": {"action": "cleanup"}},
        "impact_not_confirmed",
    ),
    ("save_body_entry", {"kind": "weight"}, "ok"),
    ("save_body_entry", {"kind": "weight", "replace": True}, "impact_not_confirmed"),
    ("save_skinfolds", None, "ok"),
    ("save_skinfolds", {"replace": True}, "impact_not_confirmed"),
    ("save_week_template", {"kind": "build"}, "ok"),
    (
        "save_week_template",
        {"kind": "build", "replace": True},
        "impact_not_confirmed",
    ),
    ("copy_meals_as_drafts", {"ids": ["a", "b"]}, "ok"),
    ("apply_week_template", {"kind": "build"}, "ok"),
    ("undo_training_change", {"change_id": "c1"}, "ok"),
    (
        "save_nutrition_entry",
        {"_request": {"remote_write": True}},
        "remote_not_requested",
    ),
    ("start_provider_refresh", {"_request": {"target": "garmin"}}, "ok"),
    (
        "start_provider_refresh",
        {"full_resync": True, "_request": {"target": "garmin"}},
        "full_resync_not_requested",
    ),
    ("brand_new_write_tool", None, "unknown_tool"),
    ("save_checkin", None, "unknown_tool"),
    ("apply_training_patch", None, "unknown_tool"),
)


class RegistryCoverageTests(unittest.TestCase):
    def test_every_non_read_registry_tool_is_gated_or_explicitly_ungated(self):
        _names, structured, read_only, dialogue, _caps = build_tool_contracts(
            default_profile={}, dialogue_tools=dialogue_tools
        )
        names = {tool["name"] for tool in structured + dialogue}
        non_read = names - read_only
        self.assertTrue(non_read)
        self.assertEqual(non_read - set(gate.TOOL_DOMAIN) - gate.UNGATED_TOOLS, set())
        self.assertFalse(set(gate.TOOL_DOMAIN) & gate.UNGATED_TOOLS)
        self.assertFalse(set(gate.TOOL_DOMAIN) & read_only)
        # No stale entries for tools that no longer exist.
        self.assertEqual((set(gate.TOOL_DOMAIN) | gate.UNGATED_TOOLS) - names, set())

    def test_domains_are_the_local_ones(self):
        self.assertEqual(set(gate.TOOL_DOMAIN.values()), gate.DOMAINS)
        self.assertEqual(gate.TOOL_DOMAIN["undo_training_change"], "undo")
        for tool in _DELETE_TOOLS:
            self.assertIn(tool, gate.TOOL_DOMAIN)


class ScopeMatrixTests(unittest.TestCase):
    def test_a_full_credential_is_decided_by_the_tables(self):
        for tool, arguments, reason in MATRIX:
            with self.subTest(tool=tool, arguments=arguments):
                decision = _check(tool, arguments=arguments)
                self.assertEqual(reason, decision.reason)
                self.assertEqual(reason == "ok", decision.allowed)

    def test_a_read_credential_writes_nothing(self):
        for tool, arguments, _reason in MATRIX:
            with self.subTest(tool=tool, arguments=arguments):
                state = gate.TurnGateState()
                decision = _check(tool, full=False, state=state, arguments=arguments)
                self.assertFalse(decision.allowed)
                self.assertEqual(LESEND, decision.reason)
                self.assertEqual({}, state.tool_records)
        # The default scope of the gate is the closed one.
        self.assertEqual(LESEND, gate.check_write("update_profile").reason)

    def test_only_the_boolean_true_is_the_full_scope(self):
        # A truthy value that is no `True` (a scope name, 1, a list) is closed.
        for scope in ("full", 1, ["full"], object()):
            for tool, arguments, _reason in MATRIX:
                with self.subTest(scope=scope, tool=tool):
                    state = gate.TurnGateState()
                    decision = _check(
                        tool, full=scope, state=state, arguments=arguments
                    )
                    self.assertFalse(decision.allowed)
                    self.assertEqual(LESEND, decision.reason)
                    self.assertEqual({}, state.tool_records)

    def test_a_denied_call_counts_nothing(self):
        for tool, arguments, reason in MATRIX:
            if tool in gate.UNGATED_TOOLS or reason == "ok":
                continue
            with self.subTest(tool=tool, arguments=arguments):
                state = gate.TurnGateState()
                self.assertFalse(_check(tool, state=state, arguments=arguments).allowed)
                self.assertEqual({}, state.tool_records, reason)

    def test_a_tool_the_scope_does_not_offer_is_denied_after_every_other_check(self):
        scopes = dict(gate.MCP_SCOPES)
        del scopes["save_nutrition_entry"], scopes["manage_nutrition_products"]
        state = gate.TurnGateState()
        with patch.object(gate, "MCP_SCOPES", scopes):
            for tool, arguments, reason in (
                ("save_nutrition_entry", None, LESEND),
                # An earlier denial keeps its own reason.
                (
                    "manage_nutrition_products",
                    {"payload": {"action": "cleanup"}},
                    "impact_not_confirmed",
                ),
            ):
                with self.subTest(tool=tool):
                    decision = _check(tool, state=state, arguments=arguments)
                    self.assertFalse(decision.allowed)
                    self.assertEqual(reason, decision.reason)
        # The refused calls spent no record.
        self.assertEqual(({}, {}), (state.tool_records, state.tool_record_ids))

    def test_every_write_tool_has_the_full_scope_only(self):
        for name in gate.TOOL_DOMAIN:
            self.assertEqual(gate.MCP_FULL, gate.MCP_SCOPES.get(name), name)

    def test_the_deny_matrix_follows_the_tool_specs(self):
        denied = {}
        for spec in TOOL_SPECS:
            if spec.effect == "read":
                continue
            state = gate.TurnGateState()
            decision = _check(spec.name, state=state, arguments={})
            if not decision.allowed:
                denied[spec.name] = decision.reason
                self.assertEqual({}, state.tool_records, spec.name)
        # Only a call that names no action is denied: the tool's table names
        # what passes.
        self.assertEqual(denied, {"manage_nutrition_products": "impact_not_confirmed"})
        self.assertEqual(
            {name for name, kinds in gate.MCP_FULL_ALLOWED.items() if kinds - {"bulk"}},
            {"start_provider_refresh"},
        )


class ImpactTests(unittest.TestCase):
    def test_delete_tools_are_deletes_that_only_the_named_pairs_pass(self):
        self.assertEqual(set(_DELETE_TOOLS), set(DELETE_TOOLS))
        for tool in _DELETE_TOOLS:
            with self.subTest(tool=tool):
                self.assertEqual(gate.call_impact(tool, {}), {"delete"})
                self.assertIn(tool, gate.MCP_FULL_DELETES)

    def test_replacing_an_entered_value_is_a_delete(self):
        # #3640: a new day's weight is a local write; changing an existing one
        # removes the old value.
        new = {"kind": "weight", "date": "2026-11-19", "value": 80, "replace": False}
        self.assertEqual(gate.call_impact("save_body_entry", new), frozenset())
        self.assertEqual(
            gate.call_impact("save_body_entry", {**new, "replace": True}), {"delete"}
        )
        # #3959: so does replacing a day's skinfold measurement.
        folds = {"date": "2026-11-19", "folds_mm": {"chest": 8}}
        self.assertEqual(gate.call_impact("save_skinfolds", folds), frozenset())
        self.assertEqual(
            gate.call_impact("save_skinfolds", {**folds, "replace": True}), {"delete"}
        )

    def test_week_templates_replace_is_a_delete_and_drafts_in_bulk_are_bulk(self):
        # #5004: replacing a saved template removes it, so it stays in the app; two
        # copied meals and any applied template are the reviewed bulk of drafts.
        save = {"kind": "build"}
        self.assertEqual(gate.call_impact("save_week_template", save), frozenset())
        self.assertEqual(
            gate.call_impact("save_week_template", {**save, "replace": True}),
            {"delete"},
        )
        copy = "copy_meals_as_drafts"
        self.assertEqual(gate.call_impact(copy, {"ids": ["a"]}), frozenset())
        self.assertEqual(gate.call_impact(copy, {"ids": ["a", "b"]}), {"bulk"})
        self.assertEqual(gate.call_impact(copy, {"ids": ["a"]}, 1), {"bulk"})
        self.assertEqual(gate.call_impact("apply_week_template", save), {"bulk"})
        for tool in (copy, "apply_week_template"):
            self.assertEqual(gate.MCP_FULL_ALLOWED[tool], {"bulk"})
        self.assertNotIn("save_week_template", gate.MCP_FULL_ALLOWED)

    def test_product_removals_are_deletes_and_the_cleanup_also_bulk(self):
        # #3958: archive, forget and the clean-up remove products; the
        # clean-up removes many at once; a favourite and the preview do not.
        for action, impact in (
            ("favorite", set()),
            ("cleanup_preview", set()),
            ("archive", {"delete"}),
            (" ARCHIVE ", {"delete"}),
            ("forget", {"delete"}),
            ("cleanup", {"delete", "bulk"}),
        ):
            with self.subTest(action=action):
                self.assertEqual(
                    gate.call_impact(
                        "manage_nutrition_products", {"payload": {"action": action}}
                    ),
                    impact,
                )
        self.assertEqual(
            {"favorite"}, set(gate.MCP_FULL_ACTIONS["manage_nutrition_products"])
        )

    def test_only_a_tools_own_threshold_makes_records_bulk(self):
        # A tool may count as bulk from a number of records: two products, not one.
        fill = "fill_nutrition_product_gaps"
        for count, impact in ((1, set()), (2, {"bulk"}), (25, {"bulk"})):
            with self.subTest(products=count):
                self.assertEqual(
                    gate.call_impact(fill, {"products": [{}] * count}), impact
                )
        # Only this tool's own earlier records count toward its threshold.
        self.assertEqual(gate.call_impact(fill, {"products": [{}]}, 0), set())
        self.assertEqual(gate.call_impact(fill, {"products": [{}]}, 1), {"bulk"})
        # Products count by id: one product with values from two origins is
        # one product, also after an earlier attempt for it in the turn (#2336).
        one_twice = {"products": [{"id": "p1"}, {"id": "p1"}]}
        for arguments, seen, impact in (
            (one_twice, frozenset(), set()),
            ({"products": [{"id": "p1"}]}, frozenset({"p1"}), set()),
            ({"products": [{"id": "p1"}, {"id": "p2"}]}, frozenset(), {"bulk"}),
            ({"products": [{"id": "p2"}]}, frozenset({"p1"}), {"bulk"}),
            # An item without an id is always a product of its own.
            ({"products": [{}]}, frozenset({"p1"}), {"bulk"}),
        ):
            with self.subTest(arguments=arguments, seen=seen):
                self.assertEqual(
                    gate.call_impact(fill, arguments, len(seen), seen), impact
                )
        self.assertEqual(gate.record_count(fill, one_twice), 1)

    def test_a_product_gap_fill_counts_each_product_once_in_the_turn(self):
        fill = "fill_nutrition_product_gaps"
        one_twice = {"products": [{"id": "p1"}, {"id": "p1"}]}
        state = gate.TurnGateState()
        for _ in range(2):
            self.assertTrue(_check(fill, state=state, arguments=one_twice).allowed)
        self.assertEqual(1, state.tool_records[fill])


class NoQuantityLimitTests(unittest.TestCase):
    def test_a_turn_takes_any_number_of_ordinary_writes(self):
        state = gate.TurnGateState()
        for tool in ("update_profile", "save_nutrition_entry", "save_body_entry"):
            for _ in range(30):
                self.assertTrue(_check(tool, state=state).allowed, tool)

    def test_an_own_undo_counts_no_record(self):
        state = gate.TurnGateState()
        self.assertTrue(
            _check("undo_training_change", state=state, arguments={}).allowed
        )
        self.assertEqual(0, state.tool_records.get("undo_training_change", 0))


if __name__ == "__main__":
    unittest.main()
