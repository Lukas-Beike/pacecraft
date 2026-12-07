"""MCP write gate: one authority model, the credential scope (#4404, D2).

A Lesend credential writes nothing; a Schreibend ("full") one passes what the
tables of the gate name. Nothing is confirmed by a model or an athlete's words,
so every decision is checked per scope.
"""

import unittest
from contextlib import contextmanager
from unittest.mock import Mock, patch

from backend.coach import write_gate as gate
from backend.coach.authorization import dialogue_tools
from backend.coach.proposal_models import (
    LOCAL_COACH_WRITE_TOOLS,
    REMOTE_COACH_WRITE_TOOLS,
)
from backend.coach.tool_registry import build_tool_contracts
from backend.coach.tool_specs import DELETE_TOOLS, TOOL_SPECS
from backend.coach.training_template_tools import TrainingTemplateToolService
from backend.coach.turn_write_gate import CoachTurnWriteGate
from backend.planning import plan_checks

_DELETE_TOOLS = (
    "delete_competition",
    "delete_nutrition_entry",
    "delete_nutrition_template",
)
LESEND = "mcp_scope_denied"


def _check(tool, *, full=True, **kwargs):
    return gate.check_write(tool, full=full, **kwargs)


def _plan_request(*scope):
    return {"_request": {"scope": list(scope or ["training_plan:p1"])}}


# A full credential's bounded sync as the Coach's preparation leaves it (#4402).
_FULL_SYNCS = {
    "start_intervals_plan_sync": {
        "_request": {"sync_scope": "selected", "remote_write": True}
    },
    "sync_competitions": {"_request": {"sync_scope": None, "remote_write": True}},
    "push_strength_to_garmin": {
        "entries": [{"local_id": "u1"}, {"local_id": "u2", "remove": True}],
        "_request": {"sync_scope": "selected", "remote_write": True},
    },
}
GARMIN_PUSH = {"entries": [{"local_id": "u1", "remove": False}]}
GARMIN_REMOVE = {"entries": [{"local_id": "u1", "remove": True}]}
_WEEK = [{"action": "update"}] * (gate.BULK_THRESHOLD + 1)

# (tool, arguments, a Schreibend credential's decision reason). A Lesend
# credential is denied every row with `mcp_scope_denied`.
MATRIX = (
    # Ordinary reversible local writes.
    ("update_profile", None, "ok"),
    ("save_nutrition_entry", None, "ok"),
    ("save_checkin", None, "ok"),
    ("save_competition", None, "ok"),
    ("save_activity_feedback", None, "ok"),
    ("apply_training_patch", {"changes": [{"action": "update"}]}, "ok"),
    ("manage_training_templates", {"templates": [{"action": "create"}]}, "ok"),
    ("save_body_entry", {"kind": "weight", "date": "2026-11-19", "value": 80}, "ok"),
    ("save_skinfolds", {"date": "2026-11-19", "folds_mm": {"chest": 8}}, "ok"),
    ("save_zones", {"action": "adopt_lt2", "sport": "run", "shown": 172}, "ok"),
    ("save_equipment", {"payload": {"name": "Rad", "status": "active"}}, "ok"),
    ("update_training_plan", {"payload": {"plan_id": "p", "status": "active"}}, "ok"),
    ("preview_adaptive_replan", None, "ok"),
    ("undo_training_change", None, "ok"),
    ("classify_calendar_event", {"impact": "x"}, "ok"),
    # Deletes and archives pass only as MCP_FULL_DELETES names the pair.
    *((tool, {"id": "x"}, "ok") for tool in _DELETE_TOOLS),
    ("apply_training_patch", {"changes": [{"action": "delete"}]}, "ok"),
    ("apply_training_patch", {"changes": [{"action": " DELETE "}]}, "ok"),
    (
        "apply_training_patch",
        {"changes": [{"action": "archive"}]},
        "impact_not_confirmed",
    ),
    ("manage_training_templates", {"templates": [{"action": "archive"}]}, "ok"),
    ("manage_training_templates", {"templates": [{"action": " Archive "}]}, "ok"),
    (
        "manage_training_templates",
        {"templates": [{"action": "delete"}]},
        "impact_not_confirmed",
    ),
    ("update_training_plan", {"payload": {"status": "archived"}}, "ok"),
    ("update_training_plan", {"payload": {"status": " ARCHIVED "}}, "ok"),
    (
        "update_training_plan",
        {"payload": {"status": "archiviert"}},
        "impact_not_confirmed",
    ),
    ("update_training_plan", {"payload": {"action": "delete"}}, "impact_not_confirmed"),
    (
        "save_equipment",
        {"payload": {"name": "Rad", "status": "archived"}},
        "impact_not_confirmed",
    ),
    (
        "save_equipment",
        {"payload": {"name": "Rad", "action": "delete"}},
        "impact_not_confirmed",
    ),
    (
        "save_body_entry",
        {"kind": "weight", "value": 80, "replace": True},
        "impact_not_confirmed",
    ),
    (
        "save_skinfolds",
        {"folds_mm": {"chest": 8}, "replace": True},
        "impact_not_confirmed",
    ),
    ("save_zones", {"action": "adopt_lt2", "replace": True}, "impact_not_confirmed"),
    ("manage_nutrition_products", {"payload": {"action": "favorite"}}, "ok"),
    (
        "manage_nutrition_products",
        {"payload": {"action": "archive"}},
        "impact_not_confirmed",
    ),
    (
        "manage_nutrition_products",
        {"payload": {"action": "forget"}},
        "impact_not_confirmed",
    ),
    (
        "manage_nutrition_products",
        {"payload": {"action": "cleanup"}},
        "impact_not_confirmed",
    ),
    ("manage_nutrition_products", None, "impact_not_confirmed"),
    ("classify_calendar_event", {"impact": None}, "impact_not_confirmed"),
    (
        "classify_calendar_event",
        {"impact": "x", "series": True},
        "impact_not_confirmed",
    ),
    # Bulk passes only for the tools MCP_FULL_ALLOWED names.
    ("apply_training_patch", {"changes": _WEEK}, "ok"),
    ("apply_workout_library_plan", {"entries": [{}] * 8}, "ok"),
    ("fill_nutrition_product_gaps", {"products": [{}] * 3}, "ok"),
    (
        "manage_training_templates",
        {"templates": [{"action": "create"}] * 8},
        "impact_not_confirmed",
    ),
    ("stage_training_plan", None, "ok"),
    ("commit_training_plan", _plan_request(), "ok"),
    ("replace_training_plan", _plan_request(), "ok"),
    ("replace_training_plan", _plan_request("local_plan"), "impact_not_confirmed"),
    (
        "replace_training_plan",
        _plan_request("training_plan:a", "training_plan:b"),
        "impact_not_confirmed",
    ),
    ("replace_training_plan", _plan_request("training_plan:"), "impact_not_confirmed"),
    ("replace_training_plan", None, "impact_not_confirmed"),
    # Approval and the bounded syncs.
    ("apply_adaptive_replan", None, "ok"),
    ("apply_adaptive_replan", {"sync_illness_to_intervals": True}, "ok"),
    ("start_intervals_plan_sync", _FULL_SYNCS["start_intervals_plan_sync"], "ok"),
    ("start_intervals_plan_sync", {"_request": {"sync_scope": "created"}}, "ok"),
    (
        "start_intervals_plan_sync",
        {"_request": {"sync_scope": "all_pending"}},
        "mcp_sync_scope",
    ),
    ("start_intervals_plan_sync", {"_request": {"sync_scope": None}}, "mcp_sync_scope"),
    (
        "start_intervals_plan_sync",
        {"_request": {"sync_scope": "selected"}, "repair": True},
        "mcp_sync_scope",
    ),
    ("start_intervals_plan_sync", None, "mcp_sync_scope"),
    ("sync_competitions", _FULL_SYNCS["sync_competitions"], "ok"),
    ("push_strength_to_garmin", GARMIN_PUSH, "ok"),
    ("push_strength_to_garmin", GARMIN_REMOVE, "ok"),
    ("push_strength_to_garmin", _FULL_SYNCS["push_strength_to_garmin"], "ok"),
    ("push_strength_to_garmin", {"entries": []}, "remote_garmin_not_requested"),
    ("push_strength_to_garmin", None, "remote_garmin_not_requested"),
    ("start_provider_refresh", {"_request": {"target": "garmin"}}, "ok"),
    ("start_provider_refresh", {"full_resync": False}, "ok"),
    # A remote flag grants nothing to a tool MCP_FULL_ALLOWED names no sync.
    ("save_checkin", {"_request": {"remote_write": True}}, "remote_not_requested"),
    ("update_profile", {"sync_illness_to_intervals": True}, "remote_not_requested"),
    (
        "apply_training_patch",
        {"_request": {"remote_write": True}},
        "remote_not_requested",
    ),
    # Denied for every credential, whatever its scope.
    (
        "start_provider_refresh",
        {"full_resync": True, "_request": {"target": "garmin"}},
        "full_resync_not_requested",
    ),
    (
        "start_provider_refresh",
        {"full_resync": True, "_request": {"target": "wahoo"}},
        "full_resync_not_requested",
    ),
    ("brand_new_write_tool", None, "unknown_tool"),
)


class RegistryCoverageTests(unittest.TestCase):
    def test_every_non_read_registry_tool_is_gated_or_explicitly_ungated(self):
        _names, structured, read_only, dialogue, _caps = build_tool_contracts(
            default_profile={},
            checkin_text_limits={},
            checkin_score_fields=(),
            training_change_limit=366,
            library_bulk_max_entries=100,
            training_plan_statuses=(),
            dialogue_tools=dialogue_tools,
        )
        names = {tool["name"] for tool in structured + dialogue}
        non_read = names - read_only
        self.assertTrue(non_read)
        self.assertEqual(non_read - set(gate.TOOL_DOMAIN) - gate.UNGATED_TOOLS, set())
        self.assertFalse(set(gate.TOOL_DOMAIN) & gate.UNGATED_TOOLS)
        self.assertFalse(set(gate.TOOL_DOMAIN) & read_only)
        # No stale entries for tools that no longer exist.
        self.assertEqual((set(gate.TOOL_DOMAIN) | gate.UNGATED_TOOLS) - names, set())

    def test_domains_are_known_and_proposal_tools_are_covered(self):
        self.assertLessEqual(set(gate.TOOL_DOMAIN.values()), gate.DOMAINS)
        proposal_tools = REMOTE_COACH_WRITE_TOOLS | LOCAL_COACH_WRITE_TOOLS
        self.assertLessEqual(proposal_tools, set(gate.TOOL_DOMAIN))
        # Remote tools need a tool MCP_FULL_ALLOWED names one; adaptive apply is
        # local unless flagged.
        for tool in REMOTE_COACH_WRITE_TOOLS - {
            "apply_adaptive_replan",
            "push_strength_to_garmin",
        }:
            self.assertEqual(gate.TOOL_DOMAIN[tool], "remote_intervals", tool)
            self.assertIn(gate.REMOTE, gate.MCP_FULL_ALLOWED[tool])
        self.assertEqual(gate.TOOL_DOMAIN["push_strength_to_garmin"], "remote_garmin")
        self.assertEqual(gate.TOOL_DOMAIN["apply_adaptive_replan"], "planning")
        self.assertEqual(gate.TOOL_DOMAIN["undo_training_change"], "undo")
        for tool in _DELETE_TOOLS:
            self.assertIn(tool, gate.TOOL_DOMAIN)

    def test_nutrition_transfer_request_has_no_tool_to_call(self):
        # Athlete decision (#4031): nutrition is never sent to Intervals.icu.
        self.assertNotIn("sync_nutrition", REMOTE_COACH_WRITE_TOOLS)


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
                self.assertEqual((0, 0), (state.writes_count, state.records_count))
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
                    self.assertEqual((0, 0), (state.writes_count, state.records_count))

    def test_a_denied_call_counts_nothing_and_an_allowed_one_counts_once(self):
        for tool, arguments, reason in MATRIX:
            if tool in gate.UNGATED_TOOLS:
                continue
            with self.subTest(tool=tool, arguments=arguments):
                state = gate.TurnGateState()
                decision = _check(tool, state=state, arguments=arguments)
                self.assertEqual(int(decision.allowed), state.writes_count)
                if not decision.allowed:
                    self.assertEqual(0, state.records_count, reason)

    def test_a_tool_the_scope_does_not_offer_is_denied_after_every_other_check(self):
        scopes = {name: scope for name, scope in gate.MCP_SCOPES.items()}
        del scopes["save_checkin"], scopes["delete_competition"]
        del scopes["manage_training_templates"]
        state = gate.TurnGateState()
        with patch.object(gate, "MCP_SCOPES", scopes):
            for tool, arguments, reason in (
                ("save_checkin", None, LESEND),
                ("delete_competition", {"id": "x"}, LESEND),
                # An earlier denial keeps its own reason.
                (
                    "manage_training_templates",
                    {"templates": [{"action": "delete"}]},
                    "impact_not_confirmed",
                ),
            ):
                with self.subTest(tool=tool):
                    decision = _check(tool, state=state, arguments=arguments)
                    self.assertFalse(decision.allowed)
                    self.assertEqual(reason, decision.reason)
        # The refused calls spent no write and no record.
        self.assertEqual((0, 0), (state.writes_count, state.records_count))

    def test_every_write_tool_has_the_full_scope_only(self):
        for name in gate.TOOL_DOMAIN:
            self.assertEqual(gate.MCP_FULL, gate.MCP_SCOPES.get(name), name)

    def test_a_full_resync_is_denied_for_every_credential(self):
        resync = {"full_resync": True, "_request": {"target": "garmin"}}
        self.assertEqual(
            "full_resync_not_requested",
            _check("start_provider_refresh", arguments=resync).reason,
        )
        self.assertEqual(
            LESEND,
            _check("start_provider_refresh", full=False, arguments=resync).reason,
        )
        # A normal refresh is the full credential's own.
        refresh = _check(
            "start_provider_refresh", arguments={"_request": {"target": "garmin"}}
        )
        self.assertTrue(refresh.allowed)
        self.assertIsNone(refresh.domain)

    def test_the_deny_matrix_follows_the_tool_specs(self):
        # Seven records already counted: every record-writing call is bulk.
        allowed = set()
        for spec in TOOL_SPECS:
            if spec.effect == "read":
                continue
            state = gate.TurnGateState(records_count=gate.BULK_THRESHOLD)
            decision = _check(
                spec.name,
                state=state,
                arguments=_FULL_SYNCS.get(spec.name, _plan_request()),
            )
            if decision.allowed:
                allowed.add(spec.name)
            elif decision.reason != LESEND:
                self.assertEqual(state.writes_count, 0, spec.name)
        # Allowed by name with its kinds, plus the full scope's preview that
        # has none; any other spec, a new one included, is denied.
        # An own undo (#4597) counts no record, so it is no bulk of a full turn.
        self.assertEqual(
            allowed,
            set(gate.MCP_FULL_ALLOWED)
            | {"preview_adaptive_replan", "undo_training_change"},
        )
        for name in _DELETE_TOOLS:
            self.assertNotIn(name, allowed)
        self.assertEqual(
            {name for name, kinds in gate.MCP_FULL_ALLOWED.items() if kinds - {"bulk"}},
            {*_FULL_SYNCS, "start_provider_refresh", "apply_adaptive_replan"},
        )


class ImpactTests(unittest.TestCase):
    def test_delete_tools_are_deletes_that_only_the_named_pairs_pass(self):
        for tool in _DELETE_TOOLS:
            with self.subTest(tool=tool):
                self.assertEqual(gate.call_impact(tool, {}), {"delete"})
                self.assertIn(tool, gate.MCP_FULL_DELETES)
                self.assertIn(tool, DELETE_TOOLS)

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
        # #3956: replacing a measured or entered threshold is a delete.
        adopt = {"action": "adopt_lt2", "sport": "run", "shown": 172}
        self.assertEqual(gate.call_impact("save_zones", adopt), frozenset())
        self.assertEqual(
            gate.call_impact("save_zones", {**adopt, "replace": True}), {"delete"}
        )

    def test_archiving_equipment_is_a_delete(self):
        # save_equipment wraps its fields in payload like the other record tools.
        archive = {"payload": {"name": "Altes Rad", "status": "archived"}}
        active = {"payload": {"name": "Neues Rad", "status": "active"}}
        self.assertEqual(gate.call_impact("save_equipment", archive), {"delete"})
        self.assertEqual(gate.call_impact("save_equipment", active), set())

    def test_removing_values_are_read_as_the_handlers_read_them(self):
        # Handlers strip and casefold action/status before dispatch (plan status
        # also maps "archiviert" to "archived"), so the gate classifies the
        # same spellings as deletes; each is then decided by its named pair.
        cases = []
        for value in (" DELETE ", "Delete", "delete\t"):
            cases += [
                ("apply_training_patch", {"changes": [{"action": value}]}, True),
                (
                    "manage_training_templates",
                    {"templates": [{"action": value}]},
                    False,
                ),
                ("update_training_plan", {"payload": {"action": value}}, False),
                (
                    "save_equipment",
                    {"payload": {"name": "Rad", "action": value}},
                    False,
                ),
            ]
        for value in ("Archive", " archive "):
            cases += [
                ("apply_training_patch", {"changes": [{"action": value}]}, False),
                ("manage_training_templates", {"templates": [{"action": value}]}, True),
            ]
        for value in (" Archived ", "ARCHIVED"):
            cases += [
                ("update_training_plan", {"payload": {"status": value}}, True),
                (
                    "save_equipment",
                    {"payload": {"name": "Rad", "status": value}},
                    False,
                ),
            ]
        for value in ("archiviert", " Archiviert "):
            cases += [
                ("update_training_plan", {"payload": {"status": value}}, False),
                (
                    "save_equipment",
                    {"payload": {"name": "Rad", "status": value}},
                    False,
                ),
            ]
        for tool, arguments, named in cases:
            with self.subTest(tool=tool, arguments=arguments):
                self.assertIn("delete", gate.call_impact(tool, arguments))
                self.assertEqual(named, _check(tool, arguments=arguments).allowed)
                self.assertFalse(_check(tool, full=False, arguments=arguments).allowed)

    def test_plain_values_and_non_removing_actions_stay_local(self):
        for tool, arguments in (
            (
                "update_training_plan",
                {"payload": {"action": " UPDATE ", "status": "Active"}},
            ),
            ("update_training_plan", {"payload": {"action": "update", "status": ""}}),
            ("manage_training_templates", {"templates": [{"action": " Restore "}]}),
            (
                "apply_training_patch",
                {"changes": [{"action": "update"}, {"action": "restore"}]},
            ),
        ):
            with self.subTest(tool=tool, arguments=arguments):
                self.assertEqual(gate.call_impact(tool, arguments), set())
                self.assertTrue(_check(tool, arguments=arguments).allowed)

    def test_whole_plan_tools_are_bulk_and_pass_only_with_the_bulk_kind(self):
        for tool in ("replace_training_plan", "commit_training_plan"):
            with self.subTest(tool=tool):
                self.assertEqual(gate.call_impact(tool, {}), {"bulk"})
                self.assertIn(gate.BULK, gate.MCP_FULL_ALLOWED[tool])
                arguments = _plan_request()
                self.assertTrue(_check(tool, arguments=arguments).allowed)
                self.assertFalse(_check(tool, full=False, arguments=arguments).allowed)

    def test_product_removals_are_deletes_and_the_cleanup_also_bulk(self):
        # #3958: archive, forget and the clean-up remove products; the
        # clean-up removes many at once; a favourite and the preview do not.
        for action, impact in (
            ("favorite", set()),
            ("cleanup_preview", set()),
            ("archive", {"delete"}),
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

    def test_many_records_in_one_turn_are_bulk(self):
        week = {"changes": [{"action": "update"}] * gate.BULK_THRESHOLD}
        self.assertEqual(gate.call_impact("apply_training_patch", week), set())
        more = {"changes": _WEEK}
        self.assertEqual(gate.call_impact("apply_training_patch", more), {"bulk"})
        library = {"entries": [{}] * (gate.BULK_THRESHOLD + 1)}
        self.assertEqual(
            gate.call_impact("apply_workout_library_plan", library), {"bulk"}
        )
        # A tool may count as bulk from fewer records: two products, not one.
        fill = "fill_nutrition_product_gaps"
        for count, impact in ((1, set()), (2, {"bulk"}), (25, {"bulk"})):
            with self.subTest(products=count):
                self.assertEqual(
                    gate.call_impact(fill, {"products": [{}] * count}), impact
                )
        # Only this tool's own earlier records count toward its threshold: a
        # product saved earlier in the turn does not make one fill bulk.
        self.assertEqual(gate.call_impact(fill, {"products": [{}]}, 1, 0), set())
        self.assertEqual(gate.call_impact(fill, {"products": [{}]}, 1, 1), {"bulk"})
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
                    gate.call_impact(fill, arguments, len(seen), len(seen), seen),
                    impact,
                )
        self.assertEqual(gate.record_count(fill, one_twice), 1)

    def test_small_calls_add_up_across_the_turn(self):
        state = gate.TurnGateState()
        for _ in range(gate.BULK_THRESHOLD):
            self.assertTrue(_check("update_profile", state=state).allowed)
        self.assertEqual(state.records_count, gate.BULK_THRESHOLD)
        decision = _check("update_profile", state=state)
        self.assertEqual(decision.reason, "impact_not_confirmed")
        self.assertEqual(state.records_count, gate.BULK_THRESHOLD)
        # A tool MCP_FULL_ALLOWED names a bulk kind passes beyond the threshold.
        self.assertTrue(
            _check(
                "apply_training_patch", state=state, arguments={"changes": _WEEK}
            ).allowed
        )

    def test_a_product_gap_fill_counts_each_product_once_in_the_turn(self):
        fill = "fill_nutrition_product_gaps"
        one_twice = {"products": [{"id": "p1"}, {"id": "p1"}]}
        state = gate.TurnGateState()
        for _ in range(2):
            self.assertTrue(_check(fill, state=state, arguments=one_twice).allowed)
        self.assertEqual(1, state.tool_records[fill])

    def test_drafts_previews_and_adaptive_apply_count_no_records(self):
        for tool in (
            "stage_training_plan",
            "preview_adaptive_replan",
            "apply_adaptive_replan",
        ):
            with self.subTest(tool=tool):
                self.assertEqual(gate.record_count(tool, {"workouts": [{}] * 50}), 0)
                self.assertEqual(gate.call_impact(tool, {}, 100), set())

    def test_records_counted_in_the_turn_never_make_an_approval_bulk(self):
        # An approval writes no counted record, so the turn's bulk rule never
        # turns it into a misleading impact_not_confirmed (#4419 review).
        state = gate.TurnGateState(records_count=3 * gate.BULK_THRESHOLD)
        self.assertEqual(
            gate.call_impact("apply_adaptive_replan", {}, state.records_count),
            frozenset(),
        )
        self.assertTrue(_check("apply_adaptive_replan", state=state).allowed)

    def test_the_only_blocking_plan_code_is_the_illness_the_server_derives(self):
        self.assertEqual(plan_checks.BLOCKING_CODES, ("illness_hard",))
        # A named override exists for the plan-checked tools and no other.
        override = {
            tool
            for tool, actions in gate.MCP_FULL_ILLNESS_ACTIONS.items()
            if "override" in actions
        }
        self.assertEqual(override, gate.PLAN_CHECKED_TOOLS - {"apply_adaptive_replan"})
        self.assertEqual(
            {"end_pause", "approve_return"},
            gate.MCP_FULL_ILLNESS_ACTIONS["apply_adaptive_replan"],
        )
        self.assertEqual(
            {"end", "shorten"}, gate.MCP_FULL_ILLNESS_ACTIONS["save_checkin"]
        )


class WriteCapTests(unittest.TestCase):
    def test_cap_is_25_and_counts_allowed_writes(self):
        self.assertEqual(gate.WRITE_CAP, 25)
        state = gate.TurnGateState()
        for _ in range(gate.WRITE_CAP):
            self.assertTrue(_check("stage_training_plan", state=state).allowed)
        self.assertEqual(state.writes_count, 25)
        decision = _check("stage_training_plan", state=state)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reason, "cap_exceeded")
        self.assertEqual(state.writes_count, 25)

    def test_denied_calls_do_not_count(self):
        state = gate.TurnGateState()
        _check("replace_training_plan", state=state)
        _check("sync_competitions", full=False, state=state)
        _check("manage_nutrition_products", state=state)
        self.assertEqual((state.writes_count, state.records_count), (0, 0))

    def test_an_own_undo_counts_no_record_and_ignores_the_turn_cap(self):
        # #4597: a full credential's undo is no bulk and no record, whatever the
        # turn holds.
        full = gate.TurnGateState(
            writes_count=gate.WRITE_CAP, records_count=gate.BULK_THRESHOLD
        )
        decision = _check("undo_training_change", state=full)
        self.assertTrue(decision.allowed)
        self.assertEqual(gate.WRITE_CAP + 1, full.writes_count)
        self.assertEqual(gate.BULK_THRESHOLD, full.records_count)
        # Any other full call is still capped at the turn's writes.
        self.assertEqual(
            "cap_exceeded", _check("save_nutrition_entry", state=full).reason
        )
        self.assertEqual(
            {"bulk"},
            gate.call_impact(
                "undo_training_change", {}, records_so_far=gate.BULK_THRESHOLD
            ),
        )
        # A read credential has no undo.
        self.assertEqual(
            LESEND, _check("undo_training_change", full=False, state=full).reason
        )


class McpFullTierTests(unittest.TestCase):
    """The full MCP credential's explicit allowlist (#4402, CA21)."""

    def test_a_tool_without_the_scope_is_denied_for_a_read_credential(self):
        state = gate.TurnGateState()
        for tool in (
            "preview_adaptive_replan",
            "start_provider_refresh",
            # Unit refinement is Schreibend's (#4596).
            "classify_calendar_event",
            "split_activity_session",
            "merge_activity_sessions",
            "rename_activity_route",
            # Profile, thresholds and zones are Schreibend's (#4525).
            "update_profile",
            "save_zones",
            # Equipment is Schreibend's too (#4594).
            "save_equipment",
            "assign_activity_equipment",
            "log_equipment_maintenance",
            # Product upkeep is Schreibend's too (#4595).
            "fill_nutrition_product_gaps",
            "manage_nutrition_products",
            # An own undo is Schreibend's too (#4597).
            "undo_training_change",
        ):
            with self.subTest(tool=tool):
                decision = _check(tool, full=False, state=state)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reason, LESEND)
        self.assertEqual((state.writes_count, state.records_count), (0, 0))

    def test_a_threshold_change_is_one_ordinary_write_of_one_record(self):
        # An LT1 clear included; only replace makes a zone call a delete.
        clear = {"thresholds": {"run": {"lt1_hr": None, "lt2_hr": 174}}}
        self.assertEqual(gate.call_impact("update_profile", clear), frozenset())
        state = gate.TurnGateState()
        self.assertTrue(_check("update_profile", state=state, arguments=clear).allowed)
        self.assertEqual((state.writes_count, state.records_count), (1, 1))
        self.assertFalse(_check("update_profile", full=False, arguments=clear).allowed)

    def test_whole_plans_and_bulk_pass_only_for_the_full_credential(self):
        changes = {
            "changes": [{"local_id": f"u{index}"} for index in range(8)],
            **_plan_request(),
        }
        for tool, arguments in (
            ("commit_training_plan", _plan_request()),
            ("replace_training_plan", _plan_request()),
            ("apply_training_patch", changes),
        ):
            with self.subTest(tool=tool):
                self.assertTrue(_check(tool, arguments=arguments).allowed)
                self.assertFalse(_check(tool, full=False, arguments=arguments).allowed)
        # A bulk change of a tool not named in the allowlist stays denied.
        meals = {"templates": [{"name": f"T{index}"} for index in range(8)]}
        decision = _check("manage_training_templates", arguments=meals)
        self.assertEqual(decision.reason, "impact_not_confirmed")

    def test_only_the_named_removing_pairs_pass_and_only_for_full(self):
        # #4432: every named pair and every removing spelling of the gate
        # (_REMOVING_ACTIONS, _ARCHIVED_STATUSES, the delete tools, replace,
        # forget, cleanup) against read and full.
        def changes(tool, action):
            key = gate.RECORD_LISTS[tool][0]
            return {key: [{"local_id": "u1", "id": "t1", "action": action}]}

        cases = []
        for action in (*sorted(gate._REMOVING_ACTIONS), " Delete ", "DELETE"):
            cases.append(
                (
                    "apply_training_patch",
                    changes("apply_training_patch", action),
                    action.strip().lower() == "delete",
                )
            )
        for action in (*sorted(gate._REMOVING_ACTIONS), "ARCHIVE"):
            cases.append(
                (
                    "manage_training_templates",
                    changes("manage_training_templates", action),
                    action.lower() == "archive",
                )
            )
        for payload, named in (
            *(
                ({"status": status}, status == "archived")
                for status in sorted(gate._ARCHIVED_STATUSES)
            ),
            ({"status": "Archived"}, True),
            ({"action": "delete"}, False),
            ({"action": "delete", "status": "archived"}, False),
        ):
            cases.append(
                (
                    "update_training_plan",
                    {"payload": {"plan_id": "p1", **payload}},
                    named,
                )
            )
        for tool in sorted(DELETE_TOOLS):
            cases.append((tool, {"id": "x"}, tool in gate.MCP_FULL_DELETES))
        for tool, arguments in (
            ("save_body_entry", {"replace": True}),
            ("save_zones", {"replace": True}),
            ("save_skinfolds", {"replace": True}),
            ("manage_nutrition_products", {"payload": {"action": "forget"}}),
            ("manage_nutrition_products", {"payload": {"action": "cleanup"}}),
            ("manage_nutrition_products", {"payload": {"action": "archive"}}),
            ("save_equipment", {"payload": {"action": "delete"}}),
        ):
            cases.append((tool, arguments, False))
        for tool, arguments, named in cases:
            with self.subTest(tool=tool, arguments=arguments):
                self.assertIn(gate.DELETE, gate.call_impact(tool, arguments))
                full = _check(tool, arguments=arguments)
                self.assertEqual(full.allowed, named, full.reason)
                limited = _check(tool, full=False, arguments=arguments)
                self.assertFalse(limited.allowed)
        self.assertEqual(
            {tool for tool in DELETE_TOOLS if tool in gate.MCP_FULL_DELETES},
            set(_DELETE_TOOLS),
        )

    def test_bounded_syncs_pass_only_for_the_full_credential(self):
        for tool, arguments in _FULL_SYNCS.items():
            with self.subTest(tool=tool):
                state = gate.TurnGateState()
                self.assertTrue(_check(tool, state=state, arguments=arguments).allowed)
                self.assertEqual(state.writes_count, 1)
                self.assertFalse(_check(tool, full=False, arguments=arguments).allowed)

    def test_a_full_plan_sync_names_its_units_and_never_repairs(self):
        for sync_scope in ("created", "selected"):
            arguments = {"_request": {"sync_scope": sync_scope}}
            self.assertTrue(
                _check("start_intervals_plan_sync", arguments=arguments).allowed
            )
        for arguments in (
            {"_request": {"sync_scope": "all_pending"}},
            {"_request": {"sync_scope": None}},
            {},
            None,
            {"_request": {"sync_scope": "selected"}, "repair": True},
            {"_request": {"sync_scope": "selected"}, "repair": "true"},
        ):
            with self.subTest(arguments=arguments):
                decision = _check("start_intervals_plan_sync", arguments=arguments)
                self.assertEqual(decision.reason, "mcp_sync_scope")

    def test_a_garmin_push_needs_an_entry_and_names_no_other_provider(self):
        for arguments in (GARMIN_PUSH, GARMIN_REMOVE):
            self.assertTrue(
                _check("push_strength_to_garmin", arguments=arguments).allowed
            )
        for arguments in ({"entries": []}, {"entries": ["x"]}, {}, None):
            with self.subTest(arguments=arguments):
                decision = _check("push_strength_to_garmin", arguments=arguments)
                self.assertEqual(
                    ("remote_garmin", "remote_garmin_not_requested"),
                    (decision.domain, decision.reason),
                )
        # A Garmin push is no Intervals.icu write and the reverse.
        self.assertEqual(
            "remote_garmin_not_requested",
            _check(
                "push_strength_to_garmin", arguments={"sync_illness_to_intervals": True}
            ).reason,
        )
        self.assertEqual(
            "mcp_sync_scope",
            _check("start_intervals_plan_sync", arguments=GARMIN_PUSH).reason,
        )

    def test_the_full_remote_authority_never_reaches_another_tool(self):
        remote = {"_request": {"remote_write": True, "scope": ["local_checkin"]}}
        decision = _check("save_checkin", arguments=remote)
        self.assertEqual(decision.reason, "remote_not_requested")

    def test_a_full_refresh_is_a_normal_one_never_a_full_resync(self):
        refresh = {"_request": {"target": "garmin"}}
        self.assertTrue(_check("start_provider_refresh", arguments=refresh).allowed)
        decision = _check(
            "start_provider_refresh", arguments={**refresh, "full_resync": True}
        )
        self.assertEqual(decision.reason, "full_resync_not_requested")

    def test_an_illness_sync_only_for_full(self):
        # The illness pause sync is a full credential's remote sync (#4432);
        # Lesend is never offered the approval at all.
        illness_sync = {"sync_illness_to_intervals": True}
        self.assertTrue(_check("apply_adaptive_replan", arguments=illness_sync).allowed)
        self.assertFalse(
            _check("apply_adaptive_replan", full=False, arguments=illness_sync).allowed
        )
        self.assertTrue(_check("apply_adaptive_replan").allowed)
        # No other tool is made a remote write by the flag.
        self.assertEqual(
            "remote_not_requested",
            _check("apply_training_patch", arguments=illness_sync).reason,
        )

    def test_an_approval_needs_the_allowlist_naming_it(self):
        self.assertIn(gate.APPROVAL, gate.MCP_FULL_ALLOWED["apply_adaptive_replan"])
        with patch.dict(gate.MCP_FULL_ALLOWED, {"apply_adaptive_replan": frozenset()}):
            decision = _check("apply_adaptive_replan")
        self.assertEqual("approval_not_confirmed", decision.reason)

    def test_a_replace_names_exactly_the_one_plan_it_may_archive(self):
        for scope in (
            (),
            ("local_plan",),
            ("training_plan:a", "training_plan:b"),
            # An empty id names no plan (Gitar on #4419).
            ("training_plan:",),
            ("training_plan: ",),
            ("training_plan:", "training_plan:a", "training_plan:b"),
        ):
            with self.subTest(scope=scope):
                decision = _check(
                    "replace_training_plan",
                    arguments={"_request": {"scope": list(scope)}},
                )
                self.assertEqual(decision.reason, "impact_not_confirmed")


class _TemplateManager:
    @contextmanager
    def unit_of_work(self):
        yield None


class _TemplateLibrary:
    def __init__(self):
        self.updated = []

    def update(self, local_id, values):
        self.updated.append((local_id, values.get("action")))
        return {"local_id": local_id}

    def create_template(self, values):
        raise AssertionError("Unexpected create")


class CoachToolPathDeleteTests(unittest.TestCase):
    """Dispatch runs only after the gate allows the call, as in an MCP turn."""

    def _gate(self, *, full):
        return CoachTurnWriteGate(
            command_receipts=[],
            read_only_tools=frozenset(),
            logger=Mock(),
            full=full,
        )

    def _dispatch(self, turn, arguments, library):
        denial = turn.denial("manage_training_templates", arguments)
        if denial is not None:
            return denial
        TrainingTemplateToolService(
            lambda: _TemplateManager(), lambda: library
        ).execute(
            arguments,
            {
                "operation": "manage_training_templates",
                "authorization_scope": ["library_workout:x"],
            },
        )
        return None

    def test_padded_delete_is_not_dispatched_for_any_credential(self):
        arguments = {"templates": [{"action": " DELETE ", "local_id": "x"}]}
        for full, reason in ((True, "impact_not_confirmed"), (False, LESEND)):
            with self.subTest(full=full):
                library = _TemplateLibrary()
                denial = self._dispatch(self._gate(full=full), arguments, library)
                self.assertEqual(denial["status"], "not_performed")
                self.assertEqual(denial["gate_reason"], reason)
                self.assertEqual(library.updated, [])

    def test_padded_archive_is_dispatched_only_for_a_full_credential(self):
        arguments = {"templates": [{"action": " Archive ", "local_id": "x"}]}
        library = _TemplateLibrary()
        self.assertIsNotNone(self._dispatch(self._gate(full=False), arguments, library))
        self.assertEqual(library.updated, [])
        self.assertIsNone(self._dispatch(self._gate(full=True), arguments, library))
        self.assertEqual(library.updated, [("x", " Archive ")])


if __name__ == "__main__":
    unittest.main()
