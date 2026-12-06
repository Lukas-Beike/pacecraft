"""MCP endpoint, credentials and Coach surface (#4389, mcp-desktop-interface)."""

from __future__ import annotations

import base64
import copy
import hashlib
import inspect
import ipaddress
import json
import re
import tempfile
import unittest
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

from support import dispatch_route, make_config, temp_database

from backend.backup import restore_validation
from backend.backup.export import application_state
from backend.coach import mcp_surface
from backend.coach.context import bounded_coach_context_sections_by_priority
from backend.coach.detail_fetch_scope import detail_fetch_allowed
from backend.coach.mcp_credentials import (
    McpCredentialStore,
    McpWrongPeer,
    stored_scope_counts,
)
from backend.coach.mcp_packs import _CONTEXT, McpContextPacks, read_briefing
from backend.coach.playbooks import MORNING_MESSAGE, nutrition_playbook, playbook_for
from backend.coach.tool_specs import (
    MCP_SCOPES,
    READ_ONLY_TOOLS,
    SPECS,
    TOOL_SPECS,
    ToolSpec,
)
from backend.config import mcp_network_error
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError
from backend.http_api import wiring
from backend.http_api.mcp import McpRoutes, default_gateways
from backend.http_api.rate_limit import RateLimiter
from backend.http_api.route_table import Access, Route
from backend.observability import BriefingCounts
from backend.performance.briefing import KINDS, BriefingSources
from backend.provider_credentials import CREDENTIAL_KV_KEYS, MCP_CREDENTIALS_KEY

PASSWORD = "fake-app-password-1234"
# The budgeted local writes of the former middle level, offered to Schreibend
# since the two levels (#4519).
_LOCAL_WRITES = {
    "apply_training_patch",
    "apply_workout_library_plan",
    "assign_activity_equipment",
    "calculate_food_nutrition",
    "classify_calendar_event",
    "confirm_activity_session",
    "fill_nutrition_product_gaps",
    "get_sync_job",
    "log_equipment_maintenance",
    "log_nutrition_template",
    "lookup_food",
    "manage_nutrition_products",
    "manage_training_templates",
    "merge_activity_sessions",
    "rename_activity_route",
    "save_activity_feedback",
    "save_body_entry",
    "save_checkin",
    "save_competition",
    "save_equipment",
    "save_nutrition_entry",
    "save_nutrition_product",
    "save_nutrition_template",
    "save_skinfolds",
    "split_activity_session",
    "update_nutrition_entry",
    "update_training_plan",
}
# The former Vollzugriff's own tools (#4402), with the local writes above the
# whole of Schreibend.
_FULL = {
    "apply_adaptive_replan",
    "commit_training_plan",
    # The three named delete tools (#4432).
    "delete_competition",
    "delete_nutrition_entry",
    "delete_nutrition_template",
    "preview_adaptive_replan",
    "push_strength_to_garmin",
    "replace_training_plan",
    # Profile, thresholds and zones (#4525).
    "save_zones",
    # An own change or MCP turn, never a creation (#4597).
    "undo_training_change",
    "update_profile",
    "stage_training_plan",
    "start_intervals_plan_sync",
    "start_provider_refresh",
    "sync_competitions",
}
_LOCAL_READS = {
    "read_coach_context",
    "read_profile",
    "read_training_state",
    "list_recent_activities",
    "get_activity_details",
    "get_training_report",
    "read_training_records",
    "list_workout_library",
    "list_planned_workouts",
    "list_change_history",
    "list_competitions",
    "list_training_plans",
    "read_nutrition",
    "list_incomplete_nutrition_products",
    "read_threshold_estimates",
}


def _networks(*entries: str) -> tuple[Any, ...]:
    return tuple(ipaddress.ip_network(entry) for entry in entries)


def _chars(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


class Clock:
    def __init__(self) -> None:
        self.value = 1_800_000_000.0

    def __call__(self) -> float:
        return self.value


def _store(
    case: unittest.TestCase, password: list[str], clock: Clock
) -> McpCredentialStore:
    manager = temp_database(case, schema=True)
    return McpCredentialStore(
        lambda: manager,
        KeyValueRepository(lambda: "2027-01-15T00:00:00+00:00"),
        lambda: password[0],
        now=clock,
    )


class CredentialStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.password = [PASSWORD]
        self.clock = Clock()
        self.store = _store(self, self.password, self.clock)

    def test_token_is_shown_once_and_only_a_keyed_digest_is_stored(self) -> None:
        created = self.store.create("Claude Desktop", "read")
        token = created["token"]
        self.assertRegex(token, r"^pcmcp_[0-9a-f]{8}_[A-Za-z0-9_-]{43}$")
        verified = self.store.verify(token)
        assert verified is not None
        self.assertEqual(verified["scope"], "read")
        with self.store._database_manager().unit_of_work() as db:
            stored = KeyValueRepository(lambda: "x").get(db, MCP_CREDENTIALS_KEY) or ""
        self.assertNotIn(token, stored)
        # The whole secret: base64url may itself hold "_" (pcmcp_<id>_<secret>).
        self.assertNotIn(token.split("_", 2)[2], stored)
        self.assertNotIn("digest", json.dumps(self.store.list()))

    def test_failures_share_one_answer(self) -> None:
        token = self.store.create("Claude Desktop", "read")["token"]
        other_secret = token[:15] + ("A" if token[15] != "A" else "B") + token[16:]
        unknown_id = "pcmcp_00000000_" + token[15:]
        for candidate in ("", "nonsense", other_secret, unknown_id, token + "x"):
            with self.subTest(candidate=candidate[:12]):
                self.assertIsNone(self.store.verify(candidate))

    def test_revoke_limit_and_validation(self) -> None:
        tokens = [self.store.create(f"Client {n}", "read")["token"] for n in range(5)]
        with self.assertRaises(AppError) as raised:
            self.store.create("Sixth", "read")
        self.assertEqual(raised.exception.status, 409)
        first = self.store.list()[0]["id"]
        self.store.revoke(first)
        self.assertIsNone(self.store.verify(tokens[0]))
        self.assertIsNotNone(self.store.verify(tokens[1]))
        with self.assertRaises(AppError):
            self.store.revoke(first)
        for label, scope in (("", "read"), ("x" * 61, "read"), ("ok", "admin")):
            with (
                self.subTest(label=label[:5], scope=scope),
                self.assertRaises(AppError),
            ):
                self.store.create(label, scope)

    def test_a_changed_app_password_and_idle_expiry_remove_credentials(self) -> None:
        token = self.store.create("Desktop", "read")["token"]
        self.password[0] = "another-fake-password-5678"
        self.assertIsNone(self.store.verify(token))
        self.password[0] = PASSWORD
        self.assertEqual(self.store.list(), [])
        token = self.store.create("Desktop", "read")["token"]
        self.clock.value += 89 * 86400
        self.assertIsNotNone(self.store.verify(token))
        self.clock.value += 91 * 86400
        self.assertIsNone(self.store.verify(token))
        self.assertFalse(self.store.any_active())

    def test_a_full_credential_is_confirmed_and_bound(self) -> None:
        with self.assertRaises(AppError) as raised:
            self.store.create("Desktop", "full", client_address="192.168.1.30")
        self.assertEqual(raised.exception.reason, "mcp_full_unconfirmed")
        with self.assertRaises(AppError):
            self.store.create("Desktop", "full", confirm_full=True)
        created = self.store.create(
            "Desktop", "full", confirm_full=True, client_address="192.168.1.30"
        )
        self.assertEqual(created["credential"]["client_address"], "192.168.1.30")
        # Several Schreibend credentials, each bound to its client; two may
        # share an address, never a label (#4533).
        laptop = self.store.create(
            "Laptop", "full", confirm_full=True, client_address="192.168.1.31"
        )
        self.store.create(
            "Container", "full", confirm_full=True, client_address="192.168.1.31"
        )
        with self.assertRaises(AppError) as raised:
            self.store.create(
                "laptop", "full", confirm_full=True, client_address="192.168.1.32"
            )
        self.assertEqual(
            (raised.exception.status, raised.exception.reason),
            (409, "mcp_label_taken"),
        )
        self.assertEqual(
            [(item["label"], item["client_address"]) for item in self.store.list()],
            [
                ("Desktop", "192.168.1.30"),
                ("Laptop", "192.168.1.31"),
                ("Container", "192.168.1.31"),
            ],
        )
        token = created["token"]
        # Another machine, even one with its own Schreibend credential:
        # refused before its last use is touched.
        with self.assertRaises(McpWrongPeer):
            self.store.verify(token, "192.168.1.31")
        with self.assertRaises(McpWrongPeer):
            self.store.verify(laptop["token"], "192.168.1.30")
        self.assertIsNone(self.store.list()[0]["last_used_at"])
        # Revoking one leaves the others' authority intact.
        self.store.revoke(laptop["credential"]["id"])
        self.assertEqual(len(self.store.list()), 2)
        verified = self.store.verify(token, "192.168.1.30")
        assert verified is not None
        self.assertEqual(verified["scope"], "full")
        # The write lock's re-check reads the store and the bound client.
        self.assertEqual(
            self.store.authority_of(verified["id"], "192.168.1.30"), "full"
        )
        self.assertIsNone(self.store.authority_of(verified["id"], "192.168.1.31"))
        self.assertIsNone(self.store.authority_of(verified["id"], None))
        # 30 idle days, not 90.
        self.clock.value += 31 * 86400
        self.assertIsNone(self.store.verify(token, "192.168.1.30"))

    def test_a_former_read_write_credential_reads_only_and_none_is_created(
        self,
    ) -> None:
        # Two levels (#4519): the middle one is never created again, and a
        # stored one is narrowed to reading, never widened to Schreibend.
        with self.assertRaises(AppError) as refused:
            self.store.create("Desktop", "read_write")
        self.assertEqual(refused.exception.status, 400)
        reader = self.store.create("Phone", "read")["credential"]["id"]
        token = self.store.create("Desktop", "read")["token"]
        legacy = self.store.list()[1]["id"]
        with self.store._database_manager().unit_of_work() as db:
            records = json.loads(
                self.store._key_values.get(db, MCP_CREDENTIALS_KEY) or "[]"
            )
            records[1]["scope"] = "read_write"
            self.store._key_values.set(db, MCP_CREDENTIALS_KEY, json.dumps(records))
        self.assertIsNone(self.store.authority_of(reader, None))
        self.assertIsNone(self.store.authority_of(legacy, None))
        verified = self.store.verify(token)
        assert verified is not None
        self.assertEqual((verified["scope"], verified["narrowed"]), ("read", True))
        self.assertEqual(
            [(item["scope"], item.get("narrowed")) for item in self.store.list()],
            [("read", None), ("read", True)],
        )
        with self.store._database_manager().reader() as db:
            counts = stored_scope_counts(self.store._key_values, db)
        self.assertEqual(counts, {"read": 1, "full": 0, "read_write": 1})

    def test_a_revoke_between_read_and_write_authenticates_nothing(self) -> None:
        token = self.store.create("Desktop", "read")["token"]
        snapshot = self.store._read()
        self.store.revoke(self.store.list()[0]["id"])
        self.store._read = lambda: snapshot  # type: ignore[method-assign]
        self.assertIsNone(self.store.verify(token))

    def test_records_never_leave_through_export_or_state_reads(self) -> None:
        self.store.create("Desktop", "read")
        self.assertIn(MCP_CREDENTIALS_KEY, CREDENTIAL_KV_KEYS)
        with self.store._database_manager().unit_of_work() as db:
            state = application_state(db, excluded_keys=set(CREDENTIAL_KV_KEYS))
        self.assertNotIn(MCP_CREDENTIALS_KEY, state)


class NetworkConfigTests(unittest.TestCase):
    def test_only_narrow_private_client_networks_enable_mcp(self) -> None:
        proxy = _networks("192.168.1.6/32")
        cases = (
            ((), (), 0, None, True),
            (_networks("192.168.1.30/32"), (), 0, None, False),
            (_networks("10.0.0.0/8"), (), 0, None, False),
            (_networks("8.8.8.8/32"), (), 0, None, True),
            (_networks("0.0.0.0/0"), (), 0, None, True),
            (_networks("0.0.0.0/1"), (), 0, None, True),
            (_networks("10.0.0.0/7"), (), 0, None, True),
            (_networks("224.0.0.0/8"), (), 0, None, True),
            (_networks("100.64.0.0/10"), (), 0, None, False),
            (_networks("fd00::/8"), (), 0, None, False),
            (_networks("fe80::/10"), (), 0, None, False),
            (_networks("169.254.0.0/16"), (), 0, None, False),
            (_networks("172.16.0.0/12"), (), 0, None, False),
            (_networks("172.0.0.0/11"), (), 0, None, True),
            # Teredo, 6to4, NAT64 and 192.0.0.0/24 reach public hosts (#4391 review).
            (_networks("2001::/23"), (), 0, None, True),
            (_networks("2001::/32"), (), 0, None, True),
            (_networks("2002::/16"), (), 0, None, True),
            (_networks("64:ff9b:1::/48"), (), 0, None, True),
            (_networks("192.0.0.0/24"), (), 0, None, True),
            (_networks("2001:db8::/32", "2a00::/16"), (), 0, None, True),
            (_networks("::/0"), (), 0, None, True),
            (_networks("192.168.1.0/24"), proxy, 0, None, True),
            (_networks("127.0.0.1/32"), proxy, 0, None, True),
            (_networks("127.0.0.1/32"), (), 0, None, False),
            (
                _networks("172.17.0.0/16"),
                (),
                0,
                ipaddress.ip_address("172.17.0.1"),
                True,
            ),
            ((), (), 1, None, True),
        )
        for allowed, proxies, invalid, gateway, refused in cases:
            with self.subTest(allowed=allowed, proxies=proxies, gateway=gateway):
                config = make_config(
                    mcp_allowed_networks=allowed,
                    trusted_proxies=proxies,
                    invalid_mcp_networks=invalid,
                )
                error = mcp_network_error(config, (gateway,) if gateway else ())
                if not allowed and not invalid:
                    continue  # empty: off, decided by the route (disabled_reason)
                self.assertEqual(error is not None, refused)

    def test_default_gateway_is_read_from_the_route_table(self) -> None:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        table = folder / "route"
        table.write_text(
            "Iface\tDestination\tGateway\tFlags\n"
            "eth0\t00000000\t010011AC\t0003\n"
            "eth0\t000011AC\t00000000\t0001\n",
            encoding="ascii",
        )
        self.assertEqual(default_gateways(table), (ipaddress.ip_address("172.17.0.1"),))
        self.assertEqual(default_gateways(folder / "missing"), ())


class SurfaceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.read_tools = Mock()
        self.read_tools.execute.return_value = {"ok": True}
        self.dialogue = [
            {
                "name": name,
                "description": f"{name} text",
                "parameters": {"type": "object", "properties": {}},
            }
            for name in sorted(SPECS)
        ]
        self.surface = mcp_surface.McpCoachSurface(
            lambda: self.dialogue, lambda: self.read_tools
        )

    def test_a_tool_without_an_mcp_scope_is_never_offered(self) -> None:
        self.assertIsNone(ToolSpec("brand_new_tool", "Owner").mcp)
        reads = {name for name, level in MCP_SCOPES.items() if level == "read"}
        self.assertEqual(reads, _LOCAL_READS)
        self.assertLessEqual(reads, READ_ONLY_TOOLS)
        # Two levels only (#4519): every offered write is Schreibend's.
        self.assertEqual(set(MCP_SCOPES.values()), {"read", "full"})
        self.assertEqual(
            {name for name, level in MCP_SCOPES.items() if level == "full"},
            _LOCAL_WRITES | _FULL,
        )
        for spec in TOOL_SPECS:
            with self.subTest(tool=spec.name):
                if spec.mcp is None:
                    continue
                # No control effect for any scope; whole plans, approvals, the
                # bounded syncs, a refresh and the named delete tools only for
                # Schreibend (D6, #4402, #4432, #4519), and only those of _FULL.
                self.assertNotEqual(spec.effect, "control")
                if spec.mcp != "full" or spec.name in _LOCAL_WRITES:
                    self.assertFalse(spec.deletes)
                    self.assertFalse(spec.whole_plan or spec.needs_approval)
                    self.assertNotIn(
                        spec.effect,
                        {
                            "remote_write",
                            "conditional_remote_write",
                            "provider_read_job",
                        },
                    )
                self.assertNotEqual(spec.name, "search_web_for_product_values")
                if spec.external_food_lookup:
                    self.assertIn(spec.name, _LOCAL_WRITES)

    def test_read_scope_lists_the_coach_schemas_plus_the_playbook_tool(self) -> None:
        tools = self.surface.tools("read")
        names = {tool["name"] for tool in tools}
        self.assertEqual(names, _LOCAL_READS | {mcp_surface.PLAYBOOK_TOOL})
        schema = {tool["name"]: tool["inputSchema"] for tool in tools}
        by_name = {tool["name"]: tool["parameters"] for tool in self.dialogue}
        for name in _LOCAL_READS:
            # The Coach's own schema plus the MCP-only section and page (#4401).
            properties = dict(schema[name]["properties"])
            self.assertEqual(properties.pop("page")["minimum"], 1)
            self.assertEqual(properties.pop("section")["type"], "string")
            own = cast(dict[str, Any], by_name[name])
            self.assertEqual(
                {**schema[name], "properties": properties},
                {**own, "properties": own.get("properties", {})},
            )
        self.assertEqual(
            {tool["name"] for tool in self.surface.tools("admin")},
            {mcp_surface.PLAYBOOK_TOOL},
        )

    def test_only_vollzugriff_is_offered_the_illness_action(self) -> None:
        # #4432: on the plan writes, the check-in and the replan apply.
        def actions(scope: str) -> dict[str, list[str]]:
            return {
                tool["name"]: tool["inputSchema"]["properties"]["illness_action"][
                    "enum"
                ]
                for tool in self.surface.tools(scope)
                if "illness_action" in tool["inputSchema"].get("properties", {})
            }

        full = actions("full")
        self.assertEqual(full["save_checkin"], ["end", "shorten"])
        self.assertEqual(full["apply_adaptive_replan"], ["approve_return", "end_pause"])
        self.assertEqual(
            {name for name, values in full.items() if values == ["override"]},
            {
                "apply_training_patch",
                "apply_workout_library_plan",
                "commit_training_plan",
                "replace_training_plan",
            },
        )
        self.assertEqual(actions("read_write"), {})
        self.assertEqual(actions("read"), {})

    def test_unoffered_tools_fail_without_effect(self) -> None:
        for scope, name in (
            ("read", "save_nutrition_entry"),
            ("read", "lookup_food"),
            ("read", "delete_competition"),
            ("read", "sync_competitions"),
            ("read", "update_profile"),
            ("read", "save_zones"),
            # A former middle-level credential is listed as read (#4519); its
            # raw scope offers nothing either.
            ("read_write", "save_nutrition_entry"),
            ("full", "unknown"),
        ):
            with (
                self.subTest(scope=scope, tool=name),
                self.assertRaises(AppError) as raised,
            ):
                self.surface.call(scope, name, {})
            self.assertEqual(raised.exception.reason, "tool_scope_denied")
        self.read_tools.execute.assert_not_called()

    def test_write_tools_go_to_the_write_path_with_server_set_fields_hidden(
        self,
    ) -> None:
        writes = Mock()
        writes.call.return_value = {"ok": True}
        fields = [
            "source_message_ids",
            "target",
            "summary",
            "remote_write",
            "sync_scope",
        ]
        dialogue = [
            {
                "name": name,
                "description": "",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "_request": {
                            "type": "object",
                            "properties": {field: {} for field in fields},
                            "required": list(fields),
                        }
                    },
                },
            }
            for name in ("save_checkin", "start_intervals_plan_sync")
        ]
        surface = mcp_surface.McpCoachSurface(
            lambda: dialogue, lambda: self.read_tools, lambda: writes
        )
        tool = next(
            item for item in surface.tools("full") if item["name"] == "save_checkin"
        )
        request = tool["inputSchema"]["properties"]["_request"]
        self.assertEqual(set(request["properties"]), {"target", "summary"})
        self.assertEqual(request["required"], ["target", "summary"])
        # A full credential's sync names its own sync fields (#4402).
        sync = next(
            item
            for item in surface.tools("full")
            if item["name"] == "start_intervals_plan_sync"
        )
        self.assertEqual(
            sync["inputSchema"]["properties"]["_request"]["required"], fields[1:]
        )
        self.assertFalse(tool["annotations"]["readOnlyHint"])
        self.assertEqual(
            surface.call(
                "full",
                "save_checkin",
                {
                    "_named_x": 1,
                    "_wait_for_completion": True,
                    "_food_calculation": {},
                    "_request": {"target": "local", "_named_y": 1},
                    "payload": {"units": [{"name": "Run", "_computed_hard": False}]},
                },
                "c1",
            ),
            {"ok": True},
        )
        # Nested private keys (a unit's _computed_hard) are dropped too.
        writes.call.assert_called_once_with(
            "c1",
            None,
            "save_checkin",
            {"_request": {"target": "local"}, "payload": {"units": [{"name": "Run"}]}},
            "",
        )
        self.assertEqual(
            {item["name"] for item in surface.tools("read")},
            {mcp_surface.PLAYBOOK_TOOL},
        )

    def test_a_model_cannot_name_the_analysed_session(self) -> None:
        self.surface.call(
            "read",
            "get_activity_details",
            {"activity_id": "a1", "_named_activity_id": "a2"},
        )
        arguments = self.read_tools.execute.call_args.args[1]
        self.assertIsNone(arguments["_named_activity_id"])
        self.surface.call("read", "read_profile", {"_named_activity_id": "a2"})
        self.assertNotIn(
            "_named_activity_id", self.read_tools.execute.call_args.args[1]
        )

    def test_the_two_reads_that_may_load_details_say_so_for_schreibend_only(
        self,
    ) -> None:
        packs = Mock()
        surface = mcp_surface.McpCoachSurface(
            lambda: self.dialogue, lambda: self.read_tools, packs=lambda: packs
        )
        for scope, expected in (("read", False), ("full", True)):
            hints = {
                tool["name"]: tool["annotations"]["openWorldHint"]
                for tool in surface.tools(scope)
            }
            self.assertIs(hints["get_activity_details"], expected)
            self.assertIs(hints[mcp_surface.PACK_TOOL], expected)
            self.assertIs(hints["read_profile"], False)

    def test_only_schreibend_may_load_the_missing_details_of_a_read(self) -> None:
        # #4755: Lesend only reports what is missing; Schreibend's read may load it first.
        seen: list[bool] = []

        def execute(name, arguments):
            seen.append(detail_fetch_allowed())
            return {"ok": True}

        self.read_tools.execute.side_effect = execute
        self.surface.call("read", "get_activity_details", {"activity_id": "a1"})
        self.surface.call("full", "get_activity_details", {"activity_id": "a1"})
        self.assertEqual(seen, [False, True])
        # The permission ends with the call.
        self.assertFalse(detail_fetch_allowed())
        packs = Mock()

        def build(_arguments):
            seen.append(detail_fetch_allowed())
            return {"ok": True}

        packs.build.side_effect = build
        surface = mcp_surface.McpCoachSurface(
            lambda: self.dialogue, lambda: self.read_tools, packs=lambda: packs
        )
        seen.clear()
        for scope in ("read", "full"):
            surface.call(scope, mcp_surface.PACK_TOOL, {"task": "session_analysis"})
        self.assertEqual(seen, [False, True])
        self.assertFalse(detail_fetch_allowed())

    def test_playbooks_are_the_coach_texts_without_athlete_data(self) -> None:
        self.assertEqual(
            mcp_surface.coaching_text("session_analysis", "ride"),
            playbook_for("session_analysis", "ride")
            + mcp_surface.MCP_NOTE
            + mcp_surface.MCP_SIZE_NOTE,
        )
        self.assertEqual(
            mcp_surface.coaching_text("nutrition"),
            nutrition_playbook(True) + mcp_surface.MCP_NOTE + mcp_surface.MCP_SIZE_NOTE,
        )
        result = self.surface.call(
            "read", mcp_surface.PLAYBOOK_TOOL, {"kind": "plan_week"}
        )
        # The rule holds without naming a tool (#4401).
        self.assertNotIn("clarify_coach_request", result["text"])
        self.assertIn("ask the athlete (grouped) whether to train", result["text"])
        self.assertTrue(
            result["text"].endswith(mcp_surface.MCP_NOTE + mcp_surface.MCP_SIZE_NOTE)
        )
        prompt = mcp_surface.prompt("coach", None)["messages"][0]["content"]["text"]
        self.assertIn("<coaching_rules>", prompt)
        for kind in mcp_surface.PLAYBOOK_KINDS:
            self.assertNotIn("fake-athlete-name", mcp_surface.coaching_text(kind))
        with self.assertRaises(AppError):
            mcp_surface.coaching_text("unknown")

    def test_skills_and_prompts_name_only_offered_tools(self) -> None:
        offered = set(MCP_SCOPES) | {mcp_surface.PLAYBOOK_TOOL, "read_context_pack"}
        coach_tools = {spec.name for spec in TOOL_SPECS}
        texts = {
            uri["uri"]: mcp_surface.read_skill_file(uri["uri"])["text"]
            for uri in mcp_surface.skill_resources()
        }
        texts.update(
            {
                kind: mcp_surface.coaching_text(kind)
                for kind in mcp_surface.PLAYBOOK_KINDS
            }
        )
        for name, text in texts.items():
            with self.subTest(text=name):
                named = set(re.findall(r"[a-z_]{4,}", text)) & coach_tools
                self.assertEqual(named - offered, set())
                self.assertNotIn("source_message_ids", text)
        for entry in mcp_surface.skills():
            self.assertEqual(entry["frontmatter"]["metadata"], {"version": "13"})
        # No orphaned follow-up of a dropped sentence, no empty rule number
        # (Gitar on #4411).
        core = mcp_surface.coaching_text("coach")
        self.assertNotIn("very next Coach Chat", core)
        self.assertEqual(re.findall(r"(?m)^\d+[a-z]?\.\s+\d+[a-z]?\.\s", core), [])

    def test_skills_are_built_from_the_coach_texts(self) -> None:
        sources = {
            "session-analysis": playbook_for("session_analysis"),
            "week-planning": playbook_for("plan_week").split("- If an event")[0],
            "meal-logging": nutrition_playbook(True),
            "morning-checkin": MORNING_MESSAGE,
            "progress-review": playbook_for("progress_review"),
            "week-adjustment": playbook_for("adjust_week").split("- If an event")[0],
            "race-week": playbook_for("adjust_week").split("- If an event")[0],
            "briefing": mcp_surface._BRIEFING_RULES,
        }
        for name, source in sources.items():
            with self.subTest(skill=name):
                text = mcp_surface.read_skill_file(f"skill://{name}/SKILL.md")["text"]
                self.assertTrue(text.startswith(f"---\nname: {name}\ndescription: "))
                self.assertIn('metadata:\n  version: "13"\n---', text)
                self.assertIn("Start with read_context_pack and task ", text)
                self.assertIn(source, text)
                rules = mcp_surface.read_skill_file(f"skill://{name}/coach-rules.md")[
                    "text"
                ]
                self.assertEqual(rules, mcp_surface.coaching_text("coach"))
        run = mcp_surface.read_skill_file("skill://session-analysis/run.md")["text"]
        self.assertEqual(
            run,
            playbook_for("session_analysis", "run")
            + mcp_surface.MCP_NOTE
            + mcp_surface.MCP_SIZE_NOTE,
        )

    def test_the_threshold_skill_starts_with_its_read_tool_and_holds_the_method(
        self,
    ) -> None:
        text = mcp_surface.read_skill_file("skill://threshold-estimates/SKILL.md")[
            "text"
        ]
        self.assertTrue(
            text.startswith(
                "---\nname: threshold-estimates\ndescription: Schwellen aus Einheiten\n"
            )
        )
        self.assertNotIn("read_context_pack", text)
        self.assertNotIn("Start with", text)
        # The method of #4518, word for word.
        self.assertTrue(
            text.endswith(
                "- Read first: call read_threshold_estimates with weeks 8 unless the athlete names 6 or 12. Never compute a threshold yourself; only quote and judge the rows the app returns (method, values, sessions, from-to, quality, in_effect).\n"
                "- Data sufficiency: a row with status unknown has too few or unusable sessions; name its reason and do not judge it. Prefer quality good over low; with only low-quality rows, say the value is uncertain.\n"
                "- LT1 plausibility: an LT1 heart rate usually lies at 75-95 % of the LT2 heart rate in effect. Outside that range, say so and suggest checking (chest strap, a step test) before adopting.\n"
                "- Method agreement: compare the rows of one threshold. Heart rates within about 3 bpm, or pace/power within about 3 %, agree. Larger gaps: name them and which basis is stronger (more sessions, newer window, good quality, a recent good step test).\n"
                "- Known biases: critical speed/power from best efforts of 3-12 min usually lies a few percent above the sustainable threshold. Garmin's LT2 is the provider's own value, not computed by the app. Steady-session LT1 pace/power follows the stored LT1 heart rate and cannot be adopted on its own.\n"
                "- A value more than 5 % from the one in effect needs the athlete's explicit confirmation (confirm_deviation).\n"
                "- Adopting: only on the athlete's request in this chat, only through save_zones (action adopt_first_threshold or adopt_lt2) with the row's adopt body unchanged, including window_weeks. Replacing a measured or self-entered value (replace) stays in the app; tell the athlete to do that in Zonen & Schwellen. The result's threshold_receipt names what moved (zones, cap, stale units, export); report it."
            )
        )
        entry = mcp_surface.skill("skill://threshold-estimates/SKILL.md")
        self.assertEqual(entry["frontmatter"]["name"], "threshold-estimates")

    def test_the_supplements_skill_serves_the_caffeine_ranges_with_their_sources(
        self,
    ) -> None:
        text = mcp_surface.read_skill_file("skill://supplements/SKILL.md")["text"]
        self.assertTrue(text.startswith("---\nname: supplements\ndescription: "))
        # It starts with the race pack, which carries the confirmed line.
        self.assertIn("Start with read_context_pack and task race", text)
        self.assertTrue(text.endswith(mcp_surface.SUPPLEMENTS_METHOD))
        for part in (
            "3-6 mg/kg about 60 min before the start (Guest et al. 2021",
            "Grgic et al. 2020",
            "the late dose and its timing are the app's rule",
            "confirmed_now.above_limit",
            "Spriet 2014",
            "EFSA 2015",
            "200 mg",
            "400 mg a day",
            "test the amount in training first",
            "The confirmed line is authoritative",
            "Never compute or suggest a dose beyond the app's proposal",
            "Never more than 6 mg/kg",
        ):
            with self.subTest(part=part):
                self.assertIn(part, text)
        self.assertEqual(
            "supplements",
            mcp_surface.skill("skill://supplements/SKILL.md")["frontmatter"]["name"],
        )


class Headers(dict):
    def get(self, key: str, default: Any = None) -> Any:  # case-insensitive like http
        for name, value in self.items():
            if name.lower() == key.lower():
                return value
        return default


def _handler(
    body: Any, headers: dict[str, str] | None = None, peer: str = "192.168.1.30"
) -> SimpleNamespace:
    raw = json.dumps(body).encode()
    base = {"Content-Type": "application/json", "Content-Length": str(len(raw))}
    return SimpleNamespace(
        headers=Headers({**base, **(headers or {})}),
        client_address=(peer, 50000),
        read_body=Mock(return_value=raw),
        read_json=Mock(return_value=body),
        send_json=Mock(),
        send_response=Mock(),
        send_header=Mock(),
        end_headers=Mock(),
    )


class EndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.password = [PASSWORD]
        self.store = _store(self, self.password, Clock())
        self.limiter = RateLimiter()
        self.auth = SimpleNamespace(
            client_ip=lambda handler: handler.client_address[0],
            rate_limiter=self.limiter,
            require_password=Mock(),
        )
        self.config = make_config(
            app_password=PASSWORD, mcp_allowed_networks=_networks("192.168.1.30/32")
        )
        self.read_tools = Mock()
        self.read_tools.execute.return_value = {"ok": True, "profile": {}}
        dialogue = [
            {
                "name": "read_profile",
                "description": "",
                "parameters": {"type": "object", "properties": {}},
            }
        ]
        self.gate = SimpleNamespace(operation=nullcontext)
        self.logger = Mock()
        self.writes = Mock()
        self.writes.recent_turns.return_value = {
            "turns": [],
            "undoable_total": 0,
            "unlisted": 0,
        }
        self.routes = McpRoutes(
            lambda: self.config,
            lambda: cast(Any, self.auth),
            self.store,
            mcp_surface.McpCoachSurface(lambda: dialogue, lambda: self.read_tools),
            self.gate,
            self.logger,
            "9.9.9",
            writes=lambda: self.writes,
        )

    def _post(self, body: Any, token: str | None, **options: Any) -> SimpleNamespace:
        headers = dict(options.pop("headers", {}))
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        handler = _handler(body, headers, **options)
        dispatch_route(self.routes, handler, "/mcp", method="POST")
        return handler

    def _status(self, body: Any, token: str | None, **options: Any) -> int:
        try:
            handler = self._post(body, token, **options)
        except AppError as exc:
            return exc.status
        return handler.send_json.call_args.args[0] if handler.send_json.called else 202

    def test_routes_declare_mcp_access_only_for_mcp(self) -> None:
        access = {
            (route.method, route.path): route.access for route in self.routes.routes()
        }
        self.assertEqual(access[("POST", "/mcp")], Access.MCP_BEARER)
        self.assertEqual(access[("POST", "/api/settings/mcp")], Access.SESSION_CSRF)
        with self.assertRaises(ValueError):
            Route("POST", "/api/other", Access.MCP_BEARER, Mock())

    def test_off_until_networks_and_a_credential_exist(self) -> None:
        call = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        self.assertEqual(self._status(call, "x"), 404)
        token = self.store.create("Desktop", "read")["token"]
        self.config = make_config(app_password=PASSWORD)
        self.assertEqual(self._status(call, token), 404)
        self.config = make_config(
            app_password=PASSWORD, mcp_allowed_networks=_networks("0.0.0.0/0")
        )
        self.assertEqual(self._status(call, token), 404)

    def test_network_origin_bearer_and_shape_checks(self) -> None:
        token = self.store.create("Desktop", "read")["token"]
        call = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        self.assertEqual(self._status(call, token), 200)
        self.assertEqual(self._status(call, token, peer="192.168.1.31"), 403)
        self.assertEqual(
            self._status(call, token, headers={"Origin": "http://evil"}), 403
        )
        self.assertEqual(self._status(call, None), 401)
        self.assertEqual(
            self._status(call, token[:-1] + ("B" if token.endswith("A") else "A")), 401
        )
        self.assertEqual(
            self._status(call, token, headers={"Content-Type": "text/plain"}), 415
        )
        self.assertEqual(
            self._status(call, token, headers={"Content-Length": str(300 * 1024)}), 413
        )
        batch = self._post([call], token).send_json.call_args.args[1]
        self.assertEqual(batch["error"]["code"], -32600)
        self.assertEqual(
            self._status(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}, token
            ),
            202,
        )
        logged = json.dumps(
            [
                call.kwargs
                for call in self.logger.info.call_args_list
                + self.logger.warning.call_args_list
            ]
        )
        self.assertNotIn(token, logged)

    def test_failed_bearer_checks_are_limited_per_address(self) -> None:
        self.store.create("Desktop", "read")
        call = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        statuses = [self._status(call, "pcmcp_00000000_" + "A" * 43) for _ in range(11)]
        self.assertEqual(statuses[:10], [401] * 10)
        self.assertEqual(statuses[10], 429)

    def test_initialize_lists_and_calls_read_tools(self) -> None:
        token = self.store.create("Desktop", "read")["token"]
        init = self._post(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
            token,
        )
        result = init.send_json.call_args.args[1]["result"]
        self.assertEqual(result["protocolVersion"], "2025-06-18")
        self.assertIn("prompts", result["capabilities"])
        listed = self._post({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, token)
        names = {
            tool["name"]
            for tool in listed.send_json.call_args.args[1]["result"]["tools"]
        }
        self.assertEqual(names, {"read_profile", mcp_surface.PLAYBOOK_TOOL})
        called = self._post(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "read_profile", "arguments": {}},
            },
            token,
        )
        answer = called.send_json.call_args.args[1]["result"]
        self.assertFalse(answer["isError"])
        self.assertEqual(answer["structuredContent"], {"ok": True, "profile": {}})
        denied = self._post(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "save_checkin", "arguments": {}},
            },
            token,
        )
        answer = denied.send_json.call_args.args[1]["result"]
        self.assertTrue(answer["isError"])
        self.assertEqual(answer["structuredContent"]["reason"], "tool_scope_denied")
        prompts = self._post(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "prompts/get",
                "params": {"name": "nutrition"},
            },
            token,
        )
        self.assertIn("mcp_note", json.dumps(prompts.send_json.call_args.args[1]))
        unknown = self._post(
            {"jsonrpc": "2.0", "id": 6, "method": "resources/subscribe"}, token
        )
        self.assertEqual(unknown.send_json.call_args.args[1]["error"]["code"], -32601)
        # Counts only for the diagnostics (#4401): no argument or result text.
        usage = self.routes._usage.summary()
        self.assertEqual(usage["calls_by_tool"]["read_profile"], 1)
        self.assertEqual(usage["denials_by_reason"], {"tool_scope_denied": 1})
        self.assertEqual(sum(usage["result_size_chars"].values()), 2)
        self.assertEqual(usage["result_size_chars"].get("<=15000"), 2)
        self.assertEqual(usage["protocol_revisions"], {"legacy": 6})
        self.assertEqual(usage["cap_hits"], 0)
        self.assertEqual(
            set(usage),
            {
                "calls_by_tool",
                "result_size_chars",
                "denials_by_reason",
                "cap_hits",
                "protocol_revisions",
                "wrong_peer",
            },
        )

    def _modern(
        self,
        method: str,
        token: str,
        params: dict[str, Any] | None = None,
        **headers: str,
    ) -> tuple[int, Any]:
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        params = {
            **(params or {}),
            "_meta": {**meta, **(params or {}).get("_meta", {})},
        }
        sent = {
            "MCP-Protocol-Version": params["_meta"][
                "io.modelcontextprotocol/protocolVersion"
            ],
            "Mcp-Method": method,
        }
        name = params.get("uri" if method == "resources/read" else "name")
        if isinstance(name, str):
            sent["Mcp-Name"] = name
        handler = self._post(
            {"jsonrpc": "2.0", "id": 7, "method": method, "params": params},
            token,
            headers={**sent, **headers},
        )
        status, body = handler.send_json.call_args.args[:2]
        return status, body

    def test_revision_2026_07_28_discover_and_header_rules(self) -> None:
        token = self.store.create("Desktop", "read")["token"]
        status, body = self._modern("server/discover", token)
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertEqual(result["supportedVersions"][0], "2026-07-28")
        self.assertIn(
            "io.modelcontextprotocol/skills", result["capabilities"]["extensions"]
        )
        self.assertIn("resources", result["capabilities"])
        self.assertEqual((result["cacheScope"], result["ttlMs"] > 0), ("private", True))
        self.assertEqual(
            result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"], "pacecraft"
        )
        cases: tuple[tuple[dict[str, Any], dict[str, str], int, int], ...] = (
            (
                {"_meta": {"io.modelcontextprotocol/protocolVersion": "1900-01-01"}},
                {},
                400,
                -32022,
            ),
            (
                {"_meta": {"io.modelcontextprotocol/clientCapabilities": None}},
                {},
                400,
                -32602,
            ),
            ({}, {"Mcp-Method": "tools/call"}, 400, -32020),
            ({}, {"MCP-Protocol-Version": "2025-11-25"}, 400, -32020),
        )
        for params, headers, expected_status, code in cases:
            with self.subTest(params=params, headers=headers):
                status, body = self._modern("tools/list", token, params, **headers)
                self.assertEqual(
                    (status, body["error"]["code"]), (expected_status, code)
                )
        status, body = self._modern(
            "tools/list",
            token,
            {"_meta": {"io.modelcontextprotocol/protocolVersion": "1900-01-01"}},
        )
        self.assertIn("2026-07-28", body["error"]["data"]["supported"])
        status, body = self._modern(
            "tools/call",
            token,
            {"name": "read_profile", "arguments": {}},
            **{"Mcp-Name": "other"},
        )
        self.assertEqual((status, body["error"]["code"]), (400, -32020))
        encoded = "=?base64?" + base64.b64encode(b"read_profile").decode() + "?="
        status, body = self._modern(
            "tools/call",
            token,
            {"name": "read_profile", "arguments": {}},
            **{"Mcp-Name": encoded},
        )
        self.assertFalse(body["result"]["isError"])
        status, body = self._modern("resources/subscribe", token)
        self.assertEqual((status, body["error"]["code"]), (404, -32601))

    def test_skills_are_served_with_digests_and_read_as_resources(self) -> None:
        token = self.store.create("Desktop", "read")["token"]
        _status, body = self._modern("skills/list", token)
        listed = {
            entry["frontmatter"]["name"]: entry for entry in body["result"]["skills"]
        }
        self.assertEqual(
            set(listed),
            {
                "session-analysis",
                "week-planning",
                "meal-logging",
                "morning-checkin",
                "progress-review",
                "week-adjustment",
                "threshold-estimates",
                "race-week",
                "supplements",
                "briefing",
            },
        )
        for name, entry in listed.items():
            self.assertEqual(entry["uri"], f"skill://{name}/SKILL.md")
            for item in entry["resources"]:
                _status, read = self._modern(
                    "resources/read", token, {"uri": item["uri"]}
                )
                data = read["result"]["contents"][0]["text"].encode("utf-8")
                self.assertEqual(item["size"], len(data))
                self.assertEqual(
                    item["digest"], "sha256:" + hashlib.sha256(data).hexdigest()
                )
        _status, got = self._modern(
            "skills/get", token, {"uri": "skill://meal-logging/SKILL.md"}
        )
        self.assertEqual(got["result"]["skill"], listed["meal-logging"])
        for uri in (
            "skill://unknown/SKILL.md",
            "skill://meal-logging/../x",
            "file:///etc/passwd",
        ):
            with self.subTest(uri=uri):
                _status, missing = self._modern("resources/read", token, {"uri": uri})
                self.assertEqual(missing["error"]["code"], -32602)

    def test_review_edge_cases_answer_protocol_errors(self) -> None:
        token = self.store.create("Desktop", "read")["token"]
        failed = self._post(
            {"jsonrpc": "2.0", "id": 1, "method": "ping"}, "pcmcp_00000000_" + "A" * 43
        )
        status, _body, headers = failed.send_json.call_args.args
        self.assertEqual(
            (status, headers), (401, {"WWW-Authenticate": 'Bearer realm="pacecraft"'})
        )
        broken = _handler({}, {"Authorization": f"Bearer {token}"})
        broken.read_body = Mock(return_value=b'{"jsonrpc": "2.0", "id": 1')
        dispatch_route(self.routes, broken, "/mcp", method="POST")
        status, body = broken.send_json.call_args.args[:2]
        self.assertEqual((status, body["error"]["code"]), (400, -32700))
        prompt = self._post(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "prompts/get",
                "params": {"name": "session_analysis", "arguments": "x"},
            },
            token,
        )
        self.assertIn("result", prompt.send_json.call_args.args[1])
        self._post(
            {"jsonrpc": "2.0", "id": 3, "method": {"secret": "s3cret-value"}}, token
        )
        logged = json.dumps(
            [
                call.kwargs
                for call in self.logger.warning.call_args_list
                + self.logger.info.call_args_list
            ]
        )
        self.assertNotIn("s3cret-value", logged)

    def test_ipv6_default_gateways_are_read_too(self) -> None:
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "ipv6_route").write_text(
            "00000000000000000000000000000000 00 00000000000000000000000000000000 00 "
            "fd000000000000000000000000000001 00000400 00000000 00000000 00000003 eth0\n",
            encoding="ascii",
        )
        self.assertEqual(
            default_gateways(folder / "route", folder / "ipv6_route"),
            (ipaddress.ip_address("fd00::1"),),
        )

    def test_forwarded_addresses_never_admit_or_move_the_bucket(self) -> None:
        # The session service would trust a proxy's header; MCP must not ask it.
        self.auth.client_ip = lambda handler: "192.168.1.30"
        token = self.store.create("Desktop", "read")["token"]
        call = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        forged = {"X-Forwarded-For": "192.168.1.30"}
        self.assertEqual(
            self._status(call, token, peer="10.9.9.9", headers=forged), 403
        )
        self.config = make_config(
            app_password=PASSWORD,
            mcp_allowed_networks=_networks("192.168.1.30/32"),
            trusted_proxies=_networks("192.168.1.6/32"),
        )
        self.assertEqual(
            self._status(call, token, peer="192.168.1.6", headers=forged), 404
        )
        self.config = make_config(
            app_password=PASSWORD, mcp_allowed_networks=_networks("192.168.1.30/32")
        )
        bad = "pcmcp_00000000_" + "A" * 43
        statuses = [
            self._status(call, bad, headers={"X-Forwarded-For": f"10.0.0.{n}"})
            for n in range(11)
        ]
        self.assertEqual(statuses[10], 429)

    def test_get_is_gated_like_post(self) -> None:
        handler = _handler(None)
        with self.assertRaises(AppError) as raised:
            dispatch_route(self.routes, handler, "/mcp")
        self.assertEqual(raised.exception.status, 404)
        self.store.create("Desktop", "read")
        dispatch_route(self.routes, handler, "/mcp")
        self.assertEqual(handler.send_json.call_args.args[0], 405)

        def restoring() -> Any:
            raise AppError(503, "Wartung", reason="maintenance")

        self.gate.operation = restoring
        with self.assertRaises(AppError) as raised:
            dispatch_route(self.routes, _handler(None), "/mcp")
        self.assertEqual(raised.exception.status, 503)

    def test_a_refused_network_list_is_logged_once_at_startup(self) -> None:
        logger = Mock()
        McpRoutes(
            lambda: make_config(mcp_allowed_networks=_networks("0.0.0.0/0")),
            lambda: cast(Any, self.auth),
            self.store,
            mcp_surface.McpCoachSurface(list, lambda: self.read_tools),
            self.gate,
            logger,
            "9.9.9",
        )
        logger.warning.assert_called_once()
        self.assertEqual(
            logger.warning.call_args.kwargs["extra"]["event"], "mcp_config_refused"
        )
        self.assertNotIn("0.0.0.0", json.dumps(logger.warning.call_args.kwargs))

    def test_maintenance_refuses_mcp_during_a_restore(self) -> None:
        token = self.store.create("Desktop", "read")["token"]

        def restoring() -> Any:
            raise AppError(503, "Wartung", reason="maintenance")

        self.gate.operation = restoring
        self.assertEqual(
            self._status({"jsonrpc": "2.0", "id": 1, "method": "ping"}, token), 503
        )

    def test_settings_routes_create_list_and_revoke(self) -> None:
        handler = _handler(
            {"label": "Desktop", "scope": "read", "app_password": PASSWORD}
        )
        dispatch_route(self.routes, handler, "/api/settings/mcp", method="POST")
        self.auth.require_password.assert_called_once_with(handler, PASSWORD)
        status, created = handler.send_json.call_args.args[:2]
        self.assertEqual(status, 201)
        listing = _handler(None)
        dispatch_route(self.routes, listing, "/api/settings/mcp")
        listed = listing.send_json.call_args.args[1]
        self.assertTrue(listed["enabled"])
        self.assertNotIn(created["token"], json.dumps(listed))
        revoke = _handler(None)
        path = f"/api/settings/mcp/{created['credential']['id']}/revoke"
        dispatch_route(self.routes, revoke, path, method="POST")
        self.assertIsNone(self.store.verify(created["token"]))
        # Its queued MCP jobs are cancelled with it (#4402).
        self.writes.cancel_jobs.assert_called_once_with(created["credential"]["id"])

    def test_a_full_credential_names_an_allowed_client_and_is_bound_to_it(
        self,
    ) -> None:
        def create(address: str) -> SimpleNamespace:
            handler = _handler(
                {
                    "label": "Desktop",
                    "scope": "full",
                    "app_password": PASSWORD,
                    "confirm_full": True,
                    "client_address": address,
                }
            )
            dispatch_route(self.routes, handler, "/api/settings/mcp", method="POST")
            return handler

        for address in ("x", "127.0.0.1", "10.0.0.5"):
            with self.subTest(address=address), self.assertRaises(AppError) as raised:
                create(address)
            self.assertEqual(raised.exception.reason, "mcp_client_address")
        self.routes._own_addresses = lambda: {"192.168.1.30"}
        with self.assertRaises(AppError):
            create("192.168.1.30")
        self.routes._own_addresses = lambda: {"192.168.1.99"}
        self.routes._gateways = (ipaddress.ip_address("192.168.1.30"),)
        with self.assertRaises(AppError):
            create("192.168.1.30")
        self.routes._gateways = ()
        token = create("192.168.1.30").send_json.call_args.args[1]["token"]
        listed = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        self.assertEqual(self._status(listed, token), 200)
        # The same token from another allowed machine: one 401, counted.
        self.config = make_config(
            app_password=PASSWORD, mcp_allowed_networks=_networks("192.168.1.0/24")
        )
        self.assertEqual(self._status(listed, token, peer="192.168.1.31"), 401)
        self.assertEqual(self.routes._usage.summary()["wrong_peer"], 1)

    def _create_full(self, address: str) -> SimpleNamespace:
        handler = _handler(
            {
                "label": "Desktop",
                "scope": "full",
                "app_password": PASSWORD,
                "confirm_full": True,
                "client_address": address,
            }
        )
        dispatch_route(self.routes, handler, "/api/settings/mcp", method="POST")
        return handler

    def test_full_client_addresses_are_unwrapped_and_checked(self) -> None:
        self.routes._own_addresses = lambda: {"192.168.1.99"}
        self.config = make_config(
            app_password=PASSWORD,
            mcp_allowed_networks=_networks("192.168.1.0/24", "fd00::5/128"),
            trusted_proxies=_networks("192.168.1.6/32"),
        )
        for address in ("::ffff:127.0.0.1", "192.168.1.6"):
            with self.subTest(address=address), self.assertRaises(AppError) as raised:
                self._create_full(address)
            self.assertEqual(raised.exception.reason, "mcp_client_address")
        # Unknown own addresses fail closed.
        self.routes._own_addresses = set
        with self.assertRaises(AppError) as raised:
            self._create_full("192.168.1.30")
        self.assertEqual(raised.exception.status, 503)
        self.routes._own_addresses = lambda: {"192.168.1.99"}
        # A mapped allowed address is stored unwrapped; an IPv6 /128 is a client.
        for address, stored in (
            ("::ffff:192.168.1.30", "192.168.1.30"),
            ("fd00::5", "fd00::5"),
        ):
            with self.subTest(address=address):
                created = self._create_full(address).send_json.call_args.args[1]
                self.assertEqual(created["credential"]["client_address"], stored)
                self.store.revoke(created["credential"]["id"])

    def test_wrong_peers_answer_like_bad_tokens_and_are_never_refunded(self) -> None:
        self.routes._own_addresses = lambda: {"192.168.1.99"}
        self.config = make_config(
            app_password=PASSWORD, mcp_allowed_networks=_networks("192.168.1.0/24")
        )
        token = self._create_full("192.168.1.30").send_json.call_args.args[1]["token"]
        listed = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        wrong_peer = self._post(listed, token, peer="192.168.1.31")
        bad_token = self._post(listed, token[:-1] + ("A" if token[-1] != "A" else "B"))
        self.assertEqual(
            json.dumps(wrong_peer.send_json.call_args.args, sort_keys=True),
            json.dumps(bad_token.send_json.call_args.args, sort_keys=True),
        )
        for _ in range(9):
            self.assertEqual(self._status(listed, token, peer="192.168.1.31"), 401)
        # Ten failures from that address: the next answers 429, nothing refunded.
        self.assertEqual(self._status(listed, token, peer="192.168.1.31"), 429)
        self.assertEqual(self.routes._usage.summary()["wrong_peer"], 10)

    def test_a_full_credential_is_told_and_its_calls_carry_the_peer(self) -> None:
        # The mcp_action push on a wrong peer, the card's warning without a
        # push device, and the socket peer for the write lock (#4402).
        push = Mock()
        push.state.return_value = {"subscribed": False}
        self.routes._push = lambda: push
        self.routes._own_addresses = lambda: {"192.168.1.99"}
        self.config = make_config(
            app_password=PASSWORD, mcp_allowed_networks=_networks("192.168.1.0/24")
        )
        token = self._create_full("192.168.1.30").send_json.call_args.args[1]["token"]
        listed = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        self.assertEqual(self._status(listed, token, peer="192.168.1.31"), 401)
        (notification,) = push.notify.call_args.args
        self.assertEqual(notification.type, "mcp_action")
        self.assertEqual(
            notification.body, "Schreibender MCP-Zugang von fremder Adresse abgelehnt"
        )
        listing = _handler(None)
        dispatch_route(self.routes, listing, "/api/settings/mcp")
        self.assertIs(listing.send_json.call_args.args[1]["push_subscribed"], False)
        # A failing push never changes the answer.
        push.notify.side_effect = RuntimeError("offline")
        self.assertEqual(self._status(listed, token, peer="192.168.1.31"), 401)
        surface = Mock()
        surface.call.return_value = {"ok": True}
        self.routes._surface = surface
        called = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "save_checkin", "arguments": {}},
        }
        self.assertEqual(self._status(called, token, peer="192.168.1.30"), 200)
        # The peer for the write lock, the label for the receipt (#4533).
        self.assertEqual(surface.call.call_args.args[-2:], ("192.168.1.30", "Desktop"))


class ExampleTests(unittest.TestCase):
    """The phone container example stays locked down (MD8)."""

    folder = Path(__file__).resolve().parents[1] / "docs/examples/coach-container"

    def test_the_coaching_folder_offers_only_the_pacecraft_server(self) -> None:
        settings = json.loads(
            (self.folder / "coach/.claude/settings.json").read_text(encoding="utf-8")
        )
        self.assertEqual(settings["permissions"]["allow"], ["mcp__pacecraft"])
        denied = set(settings["permissions"]["deny"])
        required = {
            "Agent",
            "Bash",
            "Edit",
            "Glob",
            "Grep",
            "NotebookEdit",
            "PowerShell",
            "Read",
            "WebFetch",
            "WebSearch",
            "Write",
        }
        self.assertLessEqual(required, denied)
        self.assertIn("Read(/home/coach/.claude/**)", denied)
        self.assertEqual(settings["enabledMcpjsonServers"], ["pacecraft"])
        self.assertFalse(settings["enableAllProjectMcpServers"])
        servers = json.loads(
            (self.folder / "coach/.mcp.json").read_text(encoding="utf-8")
        )["mcpServers"]
        self.assertEqual(set(servers), {"pacecraft"})
        self.assertIn(
            "/home/coach/.claude/pacecraft-mcp-token",
            servers["pacecraft"]["env"]["PACECRAFT_MCP_TOKEN_FILE"],
        )

    def test_the_container_has_one_volume_and_no_privileges(self) -> None:
        compose = (self.folder / "compose.yaml").read_text(encoding="utf-8")
        mounts = [
            line.strip()
            for line in compose.splitlines()
            if line.strip().startswith("- ") and ":" in line and "/" in line
        ]
        self.assertEqual(mounts, ["- coach-claude:/home/coach/.claude"])
        for setting in (
            "read_only: true",
            "- ALL",
            "no-new-privileges:true",
            "restart: unless-stopped",
        ):
            self.assertIn(setting, compose)
        self.assertNotIn("docker.sock", compose)
        dockerfile = (self.folder / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("USER coach", dockerfile)
        self.assertIn('test -n "$CLAUDE_CODE_VERSION"', dockerfile)


class RestoreTests(unittest.TestCase):
    def test_restore_validation_deletes_credentials_with_the_sessions(self) -> None:
        source = inspect.getsource(restore_validation)
        sessions = source.index('connection.execute("DELETE FROM sessions")')
        credentials = source.index("MCP_CREDENTIALS_KEY,)")
        commit = source.index("connection.commit()", sessions)
        self.assertLess(sessions, credentials)
        self.assertLess(credentials, commit)


_PACK_TODAY = date(2026, 9, 7)
_DAY_METRICS = ("sleep_hours", "sleep_score", "hrv", "readiness", "resting_hr")


def _filler(count: int) -> dict[str, Any]:
    return {"notes": [f"note {n} " + "y" * 190 for n in range(count)]}


def _day_row(day: date) -> dict[str, Any]:
    return {
        "date": day.isoformat(),
        "weekday": "Mo",
        "planned": [
            {"id": f"u-{day}", "name": "Lauf", "starts_at_local": f"{day}T07:00"}
        ],
        "recovery": {
            **dict.fromkeys(_DAY_METRICS, 60),
            "ctl": 41.2,
            "sources": {
                **dict.fromkeys(_DAY_METRICS, "Garmin Connect"),
                "ctl": "Lokal",
            },
        },
        "health": {"steps": 9000, "floors": 12, "source": "Garmin Connect"},
        "weather": {"date": day.isoformat(), "condition": "Regen " + "w" * 400},
        "checkin": {"notes": "n" * 200},
    }


def _pack_reads(task: str) -> Any:
    """Services of a long-trained athlete: 60 units of 4 templates with a long
    description and strength structure, 70 day rows, much other context."""
    units = [
        {
            "id": f"unit-{n}",
            "date": (_PACK_TODAY + timedelta(days=n)).isoformat(),
            "name": f"Einheit {n}",
            "template_id": f"tpl-{n % 4}",
            "description": f"MARK-DESC-{n % 4} " + "- 10m Z2 HR; " * 30,
            "strength_structure": {
                "exercises": [
                    {"name": f"MARK-STRUCT-{n % 4}-{k}", "sets": 3, "reps": 8}
                    for k in range(8)
                ]
            },
        }
        for n in range(60)
    ]
    context = {
        **{name: _filler(60) for name in _CONTEXT[task]},
        "local_planned_workouts": units,
        "daily_planning_context": [
            _day_row(_PACK_TODAY + timedelta(days=n)) for n in range(-42, 28)
        ],
        "recovery": {"sleep_hours": 7.4},
        "current_performance": _filler(100),
    }

    def execute(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "read_coach_context":  # the direct tool: one 40,000 budget
            sections = {key: context[key] for key in arguments["sections"]}
            return {
                "ok": True,
                "context": bounded_coach_context_sections_by_priority(sections, 40_000),
            }
        if name == "list_planned_workouts":
            return {"ok": True, "local": copy.deepcopy(units)}
        return {"ok": True, "block_review": {"compliance": {"planned": 4}}}

    def context_sections(sections: list[str]) -> tuple[list[str], dict[str, Any]]:
        return sections, {key: copy.deepcopy(context[key]) for key in sections}

    return SimpleNamespace(execute=execute, context_sections=context_sections)


def _built_pack(reads: Any, task: str) -> dict[str, Any]:
    return McpContextPacks(lambda: reads, lambda: _PACK_TODAY).build({"task": task})


_REVIEW_TODAY = date(2026, 9, 9)  # a Wednesday
# What each of the two packs promises beside its context sections.
_REVIEW_FACTS = {
    "progress_review": (
        "period",
        "block_review",
        "records_set",
        "threshold_changes",
        "power_meter_changes",
        "body",
        "control_runs",
        "energy",
        "tests",
    ),
    "adjust_week": ("week", "week_report", "plan_progress", "leg_strength"),
}


def _change(day: str, entity: str, entity_id: str, fields: list[str]) -> dict[str, Any]:
    return {
        "created_at": f"{day}T08:00:00+00:00",
        "entity_type": entity,
        "entity_id": entity_id,
        "action": "update",
        "source": "mcp:1",
        "diff": {"fields": {name: {"changed": True} for name in fields}},
    }


def _review_reads(bulk: int) -> Any:
    """Services of an athlete in the third week of a block; ``bulk`` notes of
    padding in every part make the pack outgrow its budget."""
    pad: dict[str, Any] = _filler(bulk) if bulk else {}
    calls: list[dict[str, Any]] = []
    starts = {28: "2026-08-10", 56: "2026-07-13"}
    day_rows: dict[str, dict[str, Any]] = {
        "2026-08-30": {"planned": [{"id": "u-old"}]},
        "2026-09-02": {"planned": []},
        "2026-09-07": {"planned": [{"id": "u-mon"}]},
        "2026-09-08": {"planned": [{"id": "u-tue"}]},
        "2026-09-09": {"planned": [{"id": "u-wed"}]},
        "2026-09-10": {"planned": []},
        "2026-09-11": {"planned": [], "no_training": True},
        "2026-09-12": {"planned": [], "short_only": True},
        "2026-09-14": {"planned": [{"id": "u-next"}]},
    }
    report_days = [
        {"date": f"2026-09-{n:02d}", "activities": [{"activity_id": "a1"}] * (n == 7)}
        for n in range(7, 14)
    ]
    sections: dict[str, Any] = {
        "records": {
            "all_time": {
                "status": "ok",
                "stale": False,
                "power": [
                    {"status": "ok", "date": "2025-05-01", "watts": 700},
                    {"status": "ok", "date": "2026-08-25", "watts": 330},
                    {"status": "unknown"},
                ],
                "running": {
                    "speed": [{"status": "ok", "date": "2026-09-01", "speed_mps": 4.1}],
                    "distance": [{"status": "unknown"}],
                },
                "activity_records": [
                    {"status": "ok", "date": "2026-07-01", "field": "distance_m"}
                ],
                **pad,
            }
        },
        "body_history": {"weight": {"latest_kg": 81.2}, **pad},
        "control_runs": {"routes": [{"route_id": "r1", "points": []}], **pad},
        "power_profiles": {
            "power_meter_changes": [
                {"sport": "ride", "date": "2026-08-30"},
                {"sport": "ride", "date": "2026-02-01"},
            ]
        },
        "report": {
            "start": "2026-09-07",
            "daily": report_days,
            "planning": {"sessions": 3, "completed": 1, "missed": 1},
            "checkins": [{"date": "2026-09-08", "illness": "Grippe"}],
            "zones": [{"pad": "z"}],
        },
        "progress": {"sports": {"ride": {"completed": 1}}, **pad},
    }
    changes = [
        _change("2026-09-05", "profile", "p", ["goals"]),
        _change("2026-08-22", "planned_unit", "u", ["name"]),
        _change("2026-08-21", "profile", "p", ["first_threshold_hr"]),
        _change(
            "2026-08-18", "first_threshold", "ride:2026-08-18", ["value", "origin"]
        ),
        _change("2026-07-20", "zone_configuration", "run:2026-07-20", ["threshold"]),
        _change("2026-06-01", "first_threshold", "run:2026-06-01", ["value"]),
    ]
    brief = {
        "last_tests": {"run": "2026-08-20", "ride": None},
        "strength": {"weeks": [{"week_start": "2026-09-07", "legs": 0}]},
        "lessons": [{"code": "x"}],
        **pad,
    }

    def execute(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        calls.append(arguments)
        if name == "get_training_report":
            section = arguments["sections"][0]
            if section == "block_review":
                block = {"compliance": {"planned": 12, "completed": 9}, **pad}
                return {
                    "ok": True,
                    "block_review": {**block, "start": starts[arguments["days"]]},
                }
            return {"ok": True, section: copy.deepcopy(sections[section])}
        if name == "list_change_history":
            return {"ok": True, "changes": copy.deepcopy(changes)}
        if name == "list_planned_workouts":
            local = [
                {"id": "u-wed", "date": "2026-09-09"},
                {"id": "u-next", "date": "2026-09-14"},
            ]
            return {"ok": True, "local": local}
        energy = {"deficit_kcal": 310, "availability_kcal_per_kg_ffm": 38}
        return {"ok": True, "energy": {**energy, "window_basis": [{"pad": "w"}] * 12}}

    def context_sections(names: list[str]) -> tuple[list[str], dict[str, Any]]:
        context: dict[str, Any] = {name: {"ok": True, **pad} for name in names}
        context["planning_brief"] = copy.deepcopy(brief)
        context["local_planned_workouts"] = []
        context["daily_planning_context"] = [
            {"date": day, **row} for day, row in day_rows.items()
        ]
        return names, {name: context[name] for name in names}

    return SimpleNamespace(
        execute=execute, context_sections=context_sections, calls=calls
    )


_RACE_FACTS = (
    "status",
    "selection",
    "competition",
    "season",
    "race_plan",
    "race_weather",
    "longest_session",
    "taper",
    "last_comparable_result",
    "predictions",
)


def _race(race_id: str, day: str, priority: str, distance: str, sport: str = "run"):
    return {
        "id": race_id,
        "name": f"Rennen {race_id}",
        "event_date": day,
        "sport": sport,
        "priority": priority,
        "distance": distance,
        "target": "1:45:00",
    }


def _run(day: str, seconds: int, sport: str = "run") -> dict[str, Any]:
    return {
        "sport": sport,
        "started_at_local": f"{day}T07:00:00",
        "moving_duration_s": seconds,
    }


# An athlete 18 days before an A half marathon (2026-09-27), today Wednesday
# 2026-09-09: two earlier halves, a 10 km and a ride.
_RACES = [
    _race("c-a", "2026-09-27", "A", "21097"),
    _race("c-b", "2026-10-18", "B", "10000"),
    _race("c-old", "2026-05-10", "A", "21100"),
    _race("c-older", "2026-02-01", "B", "21097"),
    _race("c-far", "2026-03-01", "B", "10000"),
    _race("c-ride", "2026-06-01", "A", "21100", sport="ride"),
]
# Run and ride time done before today and planned from it.
_RACE_COMPLETED = [
    _run("2026-08-10", 5000),  # before the window
    _run("2026-08-31", 7200),
    _run("2026-09-02", 3600),
    _run("2026-09-06", 9000),
    _run("2026-09-05", 4000, sport="strength"),  # not run or ride
]
_RACE_UNITS = [
    {"id": "u-1", "date": "2026-09-10", "type": "Run", "planned_duration_s": 3600},
    {"id": "u-2", "date": "2026-09-14", "type": "Run", "planned_duration_s": 5400},
    {"id": "u-3", "date": "2026-09-18", "type": "Run", "planned_duration_s": 3600},
    {"id": "u-4", "date": "2026-09-20", "type": "Strength", "planned_duration_s": 3000},
    {"id": "u-5", "date": "2026-09-23", "type": "Run", "planned_duration_s": 2700},
]
_RACE_PREPARATION = {
    "window_start": "2026-07-13",
    "window_end": "2026-09-09",
    "sport": "run",
    "target_context": {"distance_meters": 21097},
    "long_session_evidence": {
        "status": "observations",
        "duration_seconds": 9000,
        "distance_meters": 17000,
        "source": "Garmin recorded activities",
    },
    "long_sessions": [{"activity_id": "a-long", "duration_seconds": 9000}],
}
_RACE_GARMIN = {
    "run_5k_seconds": {"value": 1250, "unit": "s", "source": "Garmin Connect"},
    "run_marathon_seconds": {"value": None, "unit": "s", "source": None},
    "cycling_ftp_watts": {"value": 250, "unit": "W", "source": "Garmin Connect"},
}
_RACE_FITS = [
    {"sport": "ride", "environment": "indoor", "status": "withheld"},
    {
        "sport": "run",
        "environment": "outdoor",
        "status": "ok",
        "cs_mps": 3.9,
        "efforts": [{"duration_seconds": 180}],
        "sensitivity": {"inverse_time": {"cs_mps": 3.8}},
    },
]
_RACE_RESULTS = {
    "c-old": {"sport": "run", "duration_s": 6600, "source": "Garmin"},
    "c-older": {"sport": "run", "duration_s": 6900, "source": "Garmin"},
    "c-far": {"sport": "run", "duration_s": 2900, "source": "Garmin"},
    "c-ride": {"sport": "ride", "duration_s": 3000, "source": "Garmin"},
}


def _race_reads(bulk: int = 0, races: list[dict[str, Any]] | None = None) -> Any:
    """The race reads of that athlete; ``bulk`` notes of padding in every part
    make the pack outgrow its budget. The taper is 390 min (done and planned)
    before its 14 days of 195 min."""
    pad: dict[str, Any] = _filler(bulk) if bulk else {}
    calls: list[tuple[str, dict[str, Any]]] = []
    reads: dict[str, Any] = {
        "list_competitions": {"competitions": _RACES if races is None else races},
        "list_planned_workouts": {"local": _RACE_UNITS},
        "list_recent_activities": {"activities": _RACE_COMPLETED},
        "read_coach_context": {
            "context": {"current_performance": {"metrics": _RACE_GARMIN}}
        },
        "season": {
            "season": {
                "events": [
                    {"id": "c-a", "preparation": _RACE_PREPARATION},
                    {"id": "c-b"},
                ]
            }
        },
        "power_profiles": {
            "power_profiles": {
                "critical_power": {
                    "method": "critical-power-speed",
                    "method_version": 3,
                    "window_days": 28,
                    "fits": _RACE_FITS,
                    "scope": "Experimentelle Modellschätzung",
                }
            }
        },
    }

    def execute(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        calls.append((name, arguments))
        key = arguments["sections"][0] if name == "get_training_report" else name
        return {"ok": True, **copy.deepcopy(reads[key])}

    def context_sections(names: list[str]) -> tuple[list[str], dict[str, Any]]:
        return names, {name: {"ok": True, **pad} for name in names}

    plan = {
        "competition_id": "c-a",
        "method_version": 1,
        "duration": {"seconds": 6300, "source": "target"},
        "pacing": {
            "status": "ready",
            "sections": [{"from_km": 0.0, "to_km": 21.097, "pace_s_per_km": 298}],
            **pad,
        },
        "carbohydrates": {"during": {"g_per_hour": 60}},
        "weather": {"status": "ready", "day": {"temperature_max_c": 17}},
    }

    def race_plan(competition_id: str) -> dict[str, Any] | None:
        return copy.deepcopy(plan) if competition_id == "c-a" else None

    def race_results(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                **row,
                **(
                    {"result": _RACE_RESULTS[row["id"]]}
                    if row["id"] in _RACE_RESULTS
                    else {}
                ),
            }
            for row in rows
        ]

    return SimpleNamespace(
        execute=execute,
        context_sections=context_sections,
        calls=calls,
        race_plan=race_plan,
        race_results=race_results,
    )


def _race_packs(reads: Any) -> McpContextPacks:
    return McpContextPacks(
        lambda: reads, lambda: _REVIEW_TODAY, reads.race_plan, reads.race_results
    )


def _unavailable() -> Any:
    raise AppError(503, "Nicht lesbar.")


# Wednesday 2026-09-09 (_REVIEW_TODAY): every kind of open item once or twice.
_BRIEFING_UNRATED = {
    "2026-09-09": ["s-3"],
    "2026-09-08": ["s-2", "s-1"],
    "2026-09-04": ["s-0"],
    "2026-09-02": ["s-old"],  # beyond the 7 days
}
_BRIEFING_CHANGES = [
    {  # moved this week
        "entity_type": "planned_unit",
        "entity_id": "u-1",
        "action": "update",
        "created_at": "2026-09-08T08:00:00+00:00",
        "diff": {"fields": {"date": {"changed": True}}},
    },
    {  # the same unit again: one moved unit
        "entity_type": "planned_unit",
        "entity_id": "u-1",
        "action": "update",
        "created_at": "2026-09-09T08:00:00+00:00",
        "diff": {"fields": {"starts_at_local": {"changed": True}}},
    },
    {  # a rename, a creation, an earlier week and another entity: not moved
        "entity_type": "planned_unit",
        "entity_id": "u-2",
        "action": "update",
        "created_at": "2026-09-08T08:00:00+00:00",
        "diff": {"fields": {"name": {"changed": True}}},
    },
    {
        "entity_type": "planned_unit",
        "entity_id": "u-3",
        "action": "create",
        "created_at": "2026-09-08T08:00:00+00:00",
        "diff": {"fields": {"date": {"changed": True}}},
    },
    {
        "entity_type": "planned_unit",
        "entity_id": "u-4",
        "action": "update",
        "created_at": "2026-09-06T08:00:00+00:00",
        "diff": {"fields": {"date": {"changed": True}}},
    },
    {
        "entity_type": "competition",
        "entity_id": "c-1",
        "action": "update",
        "created_at": "2026-09-08T08:00:00+00:00",
        "diff": {"fields": {"event_date": {"changed": True}}},
    },
]
_BRIEFING_READS: dict[str, dict[str, Any]] = {
    "list_change_history": {"changes": _BRIEFING_CHANGES},
    "list_competitions": {
        "competitions": [
            {"id": "c-1", "name": "Giro", "sync_state": "conflict"},
            {"id": "c-2", "name": "Berlin", "sync_state": "synced"},
        ]
    },
    "list_incomplete_nutrition_products": {
        "products": [
            {"id": "p-1", "name": "Riegel", "missing_fields": ["fat_g"]},
            {"id": "p-2", "name": "Gel", "missing_fields": ["carbs_g", "kcal"]},
        ]
    },
    "read_nutrition": {
        "energy": {
            "window_basis": [
                {"end": "2026-08-30", "insufficient": "weighins"},
                {"end": "2026-09-06", "insufficient": "intake_days"},
                {"end": "2026-09-07", "insufficient": None},
                {"end": "2026-09-08", "insufficient": "weight_span"},
            ],
            "skinfold_missing": "skinfold_too_old",
        }
    },
}
_BRIEFING_UNITS = [
    {"id": "u-a", "date": "2026-09-10", "push_pending": {"garmin": True}},
    {"id": "u-b", "date": "2026-09-23", "push_pending": {"garmin": True}},  # day 15
    {"id": "u-c", "date": "2026-09-12", "push_pending": {"garmin": False}},
    {
        "id": "u-d",
        "date": "2026-09-22",  # the 14th day
        "push_pending": {"garmin": True},
        "push_blocked": {"garmin": "unmapped"},
    },
    {"id": "u-e", "date": "2026-09-11", "push_pending": {}},  # a ride
    {"id": "u-f", "date": "2026-09-14", "sync_status": "conflict"},
]


def _briefing_sources(**override: Any) -> BriefingSources:
    values: dict[str, Any] = {
        "unrated_sessions": lambda day: list(
            _BRIEFING_UNRATED.get(day.isoformat(), ())
        ),
        "week_plan": lambda: {"missed_units": [{"date": "2026-09-08", "name": "Lauf"}]},
        "threshold_offers": lambda: [
            {
                "key": "lt2:run",
                "sport": "run",
                "source": "garmin",
                "newest": "2026-09-08",
            },
            {"key": "lt1:run", "sport": "run", "source": "own", "newest": "2026-09-01"},
        ],
        "threshold_warnings": lambda: {
            "items": [
                {
                    "metric": "ftp",
                    "sport": "ride",
                    "dated_on": "2026-06-01",
                    "reason": "stale",
                },
                {
                    "metric": "lt2",
                    "sport": "run",
                    "dated_on": "2026-09-01",
                    "reason": "expired",
                },
            ]
        },
        "infection_hint": lambda: {"as_of": "2026-09-09", "status": "hint"},
        "sync_jobs": lambda: [  # newest first
            {"id": "j-1", "provider": "garmin", "type": "refresh", "status": "failed"},
            {
                "id": "j-2",
                "provider": "garmin",
                "type": "refresh",
                "status": "completed",
            },
            {
                "id": "j-3",
                "provider": "wahoo",
                "type": "refresh",
                "status": "completed",
            },
            {"id": "j-4", "provider": "wahoo", "type": "refresh", "status": "failed"},
            {
                "id": "j-5",
                "provider": "intervals",
                "type": "export",
                "status": "failed",
            },
        ],
        "planned_units": lambda: copy.deepcopy(_BRIEFING_UNITS),
        "equipment": lambda: {
            "items": [
                {
                    "id": "e-1",
                    "name": "Kette",
                    "status": "active",
                    "usage": {"maintenance_due": True},
                },
                {
                    "id": "e-2",
                    "name": "Schuh",
                    "status": "active",
                    "usage": {"maintenance_due": False},
                },
                {
                    "id": "e-3",
                    "name": "Alt",
                    "status": "retired",
                    "usage": {"maintenance_due": True},
                },
                {
                    "id": "e-4",
                    "name": "Rad",
                    "status": "active",
                    "usage": {"maintenance_due": None},
                },
            ]
        },
        **override,
    }
    return BriefingSources(**values)


def _briefing_reads(reads: dict[str, dict[str, Any]] | None = None) -> Any:
    """Local reads of a briefing; ``context_sections`` pads nothing."""
    table = _BRIEFING_READS if reads is None else reads
    calls: list[tuple[str, dict[str, Any]]] = []

    def execute(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        calls.append((name, arguments))
        return {"ok": True, **copy.deepcopy(table.get(name, {}))}

    def context_sections(names: list[str]) -> tuple[list[str], dict[str, Any]]:
        return names, {name: {"ok": True} for name in names}

    return SimpleNamespace(
        execute=execute, context_sections=context_sections, calls=calls
    )


def _briefing_pack(reads: Any, sources: BriefingSources | None) -> dict[str, Any]:
    packs = McpContextPacks(
        lambda: reads, lambda: _REVIEW_TODAY, briefing_sources=sources
    )
    return packs.build({"task": "briefing"})


class ResultSizeTests(unittest.TestCase):
    """Every MCP read result stays under the client's output cap (#4401)."""

    def test_large_parts_become_sections_with_pages(self) -> None:
        samples = list(range(20_000))
        result = {
            "ok": True,
            "analysis": {"drift_pct": 3.1},
            "streams": {"time_s": samples, "channels": {"heart_rate": samples}},
            "laps": [{"n": n, "note": "x" * 2_000} for n in range(40)],
        }
        bounded = mcp_surface.bounded_result("get_activity_details", result, None, None)
        self.assertLessEqual(_chars(bounded), mcp_surface.RESULT_CHARS)
        self.assertEqual(bounded["analysis"], {"drift_pct": 3.1})
        self.assertEqual(
            bounded["streams"],
            {"omitted": True, "section": "streams", "keys": ["channels", "time_s"]},
        )
        self.assertEqual(bounded["laps"]["section"], "laps")
        self.assertEqual(bounded["mcp_paging"]["omitted"], ["streams", "laps"])
        self.assertIn("section=<path>", bounded["mcp_paging"]["how"])
        streams = mcp_surface.bounded_result("x", result, "streams", None)
        self.assertEqual(streams["value"]["time_s"]["section"], "streams.time_s")
        first = mcp_surface.bounded_result(
            "x", result, "streams.channels.heart_rate", 1
        )
        self.assertLessEqual(_chars(first), mcp_surface.RESULT_CHARS)
        self.assertEqual(first["range"][0], 0)
        self.assertEqual(first["next_page"], 2)
        pages = [
            mcp_surface.bounded_result("x", result, "streams.channels.heart_rate", page)
            for page in range(1, first["pages"] + 1)
        ]
        self.assertEqual([item for page in pages for item in page["items"]], samples)
        self.assertIsNone(pages[-1]["next_page"])
        # A time page covers the same samples as the heart-rate page.
        self.assertEqual(
            mcp_surface.bounded_result("x", result, "streams.time_s", 2)["range"],
            pages[1]["range"],
        )
        # Items of very different size: no page passes the budget (Gitar, #4407).
        mixed = {"notes": [*(["x"] * 3_000), *(["y" * 9_000] * 12)]}
        first_mixed = mcp_surface.bounded_result("x", mixed, "notes", 1)
        mixed_pages = [
            mcp_surface.bounded_result("x", mixed, "notes", page)
            for page in range(1, first_mixed["pages"] + 1)
        ]
        for mixed_page in mixed_pages:
            self.assertLessEqual(_chars(mixed_page), mcp_surface.RESULT_CHARS)
        self.assertEqual(
            [item for page in mixed_pages for item in page["items"]], mixed["notes"]
        )
        small = {"ok": True, "entries": [{"id": "e1", "kcal": 400}]}
        self.assertIs(
            mcp_surface.bounded_result("read_profile", small, None, None), small
        )
        for section, page in (("nope", None), ("laps.99", None), ("laps", 99)):
            with self.subTest(section=section), self.assertRaises(AppError):
                mcp_surface.bounded_result("x", result, section, page)

    def test_a_nutrition_range_gives_every_day_total_in_one_result(self) -> None:
        # #4558: a range's entries filled the pages one day each; its day
        # totals come in one result and each day's entries by its section.
        entry = {"id": "e", "name": "Haferflocken mit Skyr " * 10, "kcal": 400}
        result: dict[str, Any] = {
            "ok": True,
            "templates": [],
            "summaries": [
                {"date": f"2026-11-{day:02d}", "total_kcal": 2400, "entry_count": 40}
                | {"entries": [entry] * 40}
                for day in range(1, 31)
            ],
        }
        bounded = mcp_surface.bounded_result("read_nutrition", result, None, None)
        self.assertLessEqual(_chars(bounded), mcp_surface.RESULT_CHARS)
        days = bounded["summaries"]
        self.assertEqual(30, len(days))
        self.assertEqual((2400, 40), (days[29]["total_kcal"], days[29]["entry_count"]))
        self.assertEqual(
            {"omitted": True, "section": "summaries.29.entries", "items": 40},
            days[29]["entries"],
        )
        self.assertEqual(30, len(bounded["mcp_paging"]["omitted"]))
        page = mcp_surface.bounded_result(
            "read_nutrition", result, "summaries.29.entries", 1
        )
        self.assertEqual([entry] * 40, page["items"])
        # One day's read and a range that fits keep their entries (Fable).
        day = {"ok": True, "entries": [entry] * 40}
        self.assertIs(
            day, mcp_surface.bounded_result("read_nutrition", day, None, None)
        )
        weekend = {**result, "summaries": result["summaries"][:2]}
        self.assertIs(
            weekend, mcp_surface.bounded_result("read_nutrition", weekend, None, None)
        )

    def test_a_session_analysis_reads_every_fact_under_the_cap(self) -> None:
        from mcp_long_run_seed import seed_long_run
        from support import (
            canonical_backfill_stopped,
            isolated_server,
            metric_export_stopped,
            reset_application_state,
        )

        import server

        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="mcp-size-")))
        self.enterContext(isolated_server(server, root))
        self.enterContext(canonical_backfill_stopped(server))
        self.enterContext(metric_export_stopped(server))
        reset_application_state(server)
        self.enterContext(
            patch.object(
                server.ATHLETE_CLOCK,
                "now",
                return_value=datetime(2026, 9, 7, 12, tzinfo=UTC),
            )
        )
        # A long run: 86 minutes of streams, laps, the comparison runs, a plan
        # unit with its cap, weather and the diary.
        seed_long_run(server)
        reads = server.APP.coach_read_tools.read_service
        surface = mcp_surface.McpCoachSurface(
            lambda: server.APP.coach_dialogue_tools,
            lambda: reads(),
            packs=lambda: McpContextPacks(
                lambda: reads(),
                lambda: datetime(2026, 9, 7, tzinfo=UTC).date(),
                wiring._race_plan_read(server.APP),
                wiring._race_results_read(server.APP),
                wiring.briefing_sources(server.APP),
            ),
        )
        calls: dict[str, dict[str, Any]] = {
            "read_coach_context": {
                "sections": ["durable_profile", "recovery", "current_performance"]
            },
            "get_activity_details": {
                "activity_id": None,
                "date": "2026-09-06",
                "sport": "run",
                "start_time": None,
            },
            "read_nutrition": {"date": "2026-09-06"},
            "get_training_report": {},
        }
        results = {
            name: surface.call("read", name, args) for name, args in calls.items()
        }
        for name, result in results.items():
            with self.subTest(tool=name):
                # About 2.8 characters per token for this JSON: under 15,000.
                self.assertLessEqual(_chars(result), mcp_surface.RESULT_CHARS)
        detail = results["get_activity_details"]
        self.assertEqual(detail["mcp_paging"]["omitted"], ["streams"])
        for key in (
            "analysis",
            "zones",
            "comparable_sessions",
            "fuelling_advice",
            "laps",
        ):
            self.assertNotIn(
                "omitted", detail[key] if isinstance(detail[key], dict) else {}
            )
        self.assertTrue(detail["comparable_sessions"])
        intake = results["read_nutrition"]["session_intake"]
        self.assertIn("carbs_g", intake[0]["during"])
        heart = next(iter(detail["streams"]["keys"]))
        page = surface.call(
            "read",
            "get_activity_details",
            {**calls["get_activity_details"], "section": f"streams.{heart}", "page": 1},
        )
        self.assertLessEqual(_chars(page), mcp_surface.RESULT_CHARS)
        # One pack per task: under the budget, complete, without streams.
        required = {
            "session_analysis": (
                "analysis",
                "zones",
                "comparable_sessions",
                "fuelling_advice",
                "session_report",
                "nutrition",
            ),
            "week_planning": ("week", "context"),
            "meals": ("diary", "energy", "last_7_days", "context"),
            "checkin": ("day", "context"),
            "progress_review": (*_REVIEW_FACTS["progress_review"], "context"),
            "adjust_week": (*_REVIEW_FACTS["adjust_week"], "context"),
            "race": (*_RACE_FACTS, "context"),
            "briefing": ("open_kinds", *KINDS, "context"),
        }
        for task, keys in required.items():
            with self.subTest(pack=task):
                pack = surface.call("read", "read_context_pack", {"task": task})
                # At most 20,000 estimated tokens (3 characters each, below
                # Claude Code's 25,000-token cap; athlete decision, #4401).
                chars = _chars(pack)
                tokens = -(-chars // 3)
                self.assertLessEqual(tokens, 20_000, f"{task}: {chars} chars")
                self.assertLessEqual(chars, mcp_surface.RESULT_CHARS)
                self.assertNotIn("mcp_paging", pack)
                self.assertEqual(pack["pack_version"], 1)
                self.assertTrue(set(keys) <= set(pack["facts"]), pack["facts"].keys())
                self.assertNotIn("streams", pack["facts"])
        session = surface.call(
            "read", "read_context_pack", {"task": "session_analysis"}
        )["facts"]
        self.assertIn("carbs_g", session["nutrition"]["session_intake"][0]["during"])
        planning = surface.call("read", "read_context_pack", {"task": "week_planning"})[
            "facts"
        ]
        self.assertEqual(
            (planning["week"]["start"], planning["week"]["end"]),
            ("2026-09-14", "2026-09-20"),
        )
        # The week's own units; the checkin pack refuses another day (#4408).
        this_week = surface.call(
            "read", "read_context_pack", {"task": "week_planning", "date": "2026-09-09"}
        )["facts"]["week"]
        self.assertEqual(this_week["start"], "2026-09-07")
        self.assertTrue(this_week["planned_units"])
        self.assertIn("planned", this_week["recent_block"]["compliance"])
        self.assertTrue(
            all(
                "2026-09-07" <= unit["date"] <= "2026-09-13"
                for unit in this_week["planned_units"]
            )
        )
        with self.assertRaises(AppError):
            surface.call(
                "read", "read_context_pack", {"task": "checkin", "date": "2026-09-01"}
            )
        checkin = surface.call("read", "read_context_pack", {"task": "checkin"})
        self.assertIn("activities", checkin["facts"]["context"])
        for key in ("planning_brief", "local_planned_workouts", "current_performance"):
            self.assertIn(key, planning["context"])
        with self.assertRaises(AppError):
            surface.call("read", "read_context_pack", {"task": "nope"})
        race = surface.call("read", "read_context_pack", {"task": "race"})["facts"]
        self.assertEqual("next_target", race["selection"])
        # The seeded A race: a ride 26 days out, without a distance.
        self.assertEqual("Münsterland Giro", race["competition"]["name"])
        self.assertEqual(3, race["season"]["weeks_to_go"])
        self.assertEqual("unavailable", race["race_plan"]["pacing"]["status"])
        self.assertEqual("not_for_sport", race["predictions"]["garmin"]["status"])
        self.assertEqual(
            {"ride"},
            {
                fit["sport"]
                for fit in race["predictions"]["critical_power_model"]["fits"]
            },
        )
        # The real sources answer every kind of the briefing.
        briefing = surface.call("read", "read_context_pack", {"task": "briefing"})
        self.assertNotIn(
            "unavailable", {briefing["facts"][kind]["status"] for kind in KINDS}
        )
        names = {tool["name"] for tool in surface.tools("read")}
        self.assertIn("read_context_pack", names)
        self.assertNotIn(
            "read_context_pack", {tool["name"] for tool in surface.tools("admin")}
        )

    def test_a_pack_has_every_section_or_names_what_it_left_out(self) -> None:
        # #4583: one 40,000-character read kept 4 of 11 sections unannounced.
        windows = {
            "checkin": (_PACK_TODAY - timedelta(days=7), _PACK_TODAY),
            "week_planning": (
                _PACK_TODAY - timedelta(days=14),
                _PACK_TODAY + timedelta(days=28),
            ),
        }
        for task, (first, last) in windows.items():
            with self.subTest(task=task):
                pack = _built_pack(_pack_reads(task), task)
                self.assertLessEqual(_chars(pack), mcp_surface.RESULT_CHARS - 1_000)
                context = pack["facts"]["context"]
                projection = pack["projection"]
                for section in _CONTEXT[task]:
                    self.assertTrue(
                        section in context or section in projection["omitted_sections"],
                        section,
                    )
                # Far more than the budget: cut, and said so.
                self.assertIs(projection["complete"], False)
                self.assertTrue(projection["truncated_sections"])
                self.assertNotIn("templates", projection["truncated_sections"])
                text = json.dumps(pack)
                for template in range(4):
                    self.assertEqual(1, text.count(f"MARK-DESC-{template} "))
                    self.assertEqual(1, text.count(f"MARK-STRUCT-{template}-0"))
                self.assertEqual(
                    {"description", "strength_structure"},
                    set(pack["facts"]["templates"]["tpl-0"]),
                )
                days = context["daily_planning_context"]
                self.assertTrue(days)
                self.assertTrue(
                    all(
                        first.isoformat() <= d["date"] <= last.isoformat() for d in days
                    )
                )
                self.assertNotIn("sources", days[0]["recovery"])
                self.assertNotIn("source", days[0]["health"])
                shared = pack["facts"]["daily_planning_sources"]
                self.assertEqual("Garmin Connect", shared["recovery"]["hrv"])
                self.assertEqual("Garmin Connect", shared["health"])
        # Context that fits comes complete, nothing named.
        reads = _pack_reads("checkin")
        small: dict[str, Any] = {
            key: {"ok": True}
            for key in _CONTEXT["checkin"]
            if key not in {"daily_planning_context", "local_planned_workouts"}
        }
        small["daily_planning_context"] = [_day_row(_PACK_TODAY)]
        small["local_planned_workouts"] = []
        reads.context_sections = lambda sections: (sections, copy.deepcopy(small))
        pack = _built_pack(reads, "checkin")
        self.assertEqual(
            {"complete": True, "omitted_sections": [], "truncated_sections": []},
            pack["projection"],
        )

    def test_the_meals_pack_leaves_out_what_the_diary_repeats(self) -> None:
        product = {"id": "p1", "name": "Haferflocken", "kcal": 372, "notes": "z" * 300}
        component = {
            "kind": "local_product",
            "name": "Haferflocken",
            "nutrition_basis": {"kind": "local_product", "product": product},
        }
        entry = {
            "id": "e1",
            "kcal": 400,
            "nutrition_basis": {"kind": "composite", "components": [component] * 4},
        }
        diary = {
            "ok": True,
            "entries": [entry] * 6,
            "products": [{**product, "id": f"p{n}"} for n in range(40)],
        }
        energy = {
            "own": {"total_kcal": 2600},
            "window_basis": [{"end": "2026-09-06", "pad": "w" * 500}] * 12,
        }

        def execute(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            if arguments.get("energy"):
                return {"ok": True, "energy": copy.deepcopy(energy)}
            if "start" in arguments:
                day = {"entries": diary["entries"]}
                return {"ok": True, "summaries": [copy.deepcopy(day)] * 7}
            return copy.deepcopy(diary)

        reads: Any = SimpleNamespace(
            execute=execute,
            context_sections=lambda sections: (sections, {k: {} for k in sections}),
        )
        pack = _built_pack(reads, "meals")
        facts = pack["facts"]
        self.assertLessEqual(_chars(pack), mcp_surface.RESULT_CHARS - 1_000)
        kept = facts["diary"]["entries"][0]["nutrition_basis"]["components"][0]
        self.assertEqual(
            {"id": "p1", "name": "Haferflocken"}, kept["nutrition_basis"]["product"]
        )
        self.assertEqual({"own": {"total_kcal": 2600}}, facts["energy"]["energy"])
        self.assertIn("window_basis", pack["more"])
        # The product list itself keeps its records.
        self.assertEqual(300, len(facts["diary"]["products"][0]["notes"]))
        self.assertNotIn("z" * 300, json.dumps(facts["last_7_days"]))

    def test_the_meals_pack_of_tomorrow_carries_its_expected_energy(self) -> None:
        # #4591: tomorrow asks the energy read for tomorrow (its expected part);
        # a later day still takes today's, a past day its own.
        energy_days = []

        def execute(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            if arguments.get("energy"):
                energy_days.append(arguments["date"])
                return {"ok": True, "energy": {"expected_total_kcal": 3120}}
            return {"ok": True, "entries": [], "summaries": []}

        reads: Any = SimpleNamespace(
            execute=execute,
            context_sections=lambda sections: (sections, {k: {} for k in sections}),
        )
        packs = McpContextPacks(lambda: reads, lambda: _PACK_TODAY)
        for offset in (1, 2, -3):
            pack = packs.build(
                {
                    "task": "meals",
                    "date": (_PACK_TODAY + timedelta(days=offset)).isoformat(),
                }
            )
            self.assertEqual(
                {"expected_total_kcal": 3120}, pack["facts"]["energy"]["energy"]
            )
        self.assertEqual(["2026-09-08", "2026-09-07", "2026-09-04"], energy_days)

    def test_the_review_and_week_packs_have_every_fact_and_name_a_cut(self) -> None:
        # #4586: a client that composed these reads missed a threshold change in
        # the middle of a block; one pack holds them all, in the budget.
        for task, fact_keys in _REVIEW_FACTS.items():
            for bulk in (0, 300):
                with self.subTest(task=task, bulk=bulk):
                    reads = _review_reads(bulk)
                    packs = McpContextPacks(
                        Mock(return_value=reads), lambda: _REVIEW_TODAY
                    )
                    pack = packs.build({"task": task})
                    self.assertLessEqual(_chars(pack), mcp_surface.RESULT_CHARS - 1_000)
                    cut = pack["projection"]["omitted_sections"]
                    for key in fact_keys:
                        self.assertTrue(key in pack["facts"] or key in cut, key)
                    for section in _CONTEXT[task]:
                        self.assertTrue(
                            section in pack["facts"]["context"] or section in cut,
                            section,
                        )
                    # Padded far beyond the budget: cut, and said so; else whole.
                    self.assertIs(pack["projection"]["complete"], not bulk)
                    self.assertEqual(
                        bool(bulk),
                        bool(cut or pack["projection"]["truncated_sections"]),
                    )

    def test_the_review_pack_holds_the_facts_of_its_period(self) -> None:
        reads = _review_reads(0)
        pack = McpContextPacks(lambda: reads, lambda: _REVIEW_TODAY).build(
            {"task": "progress_review", "days": 56}
        )
        facts = pack["facts"]
        self.assertTrue(pack["projection"]["complete"])
        # The 56 days ask the block review; its Monday is eight weeks back.
        self.assertIn({"sections": ["block_review"], "days": 56}, reads.calls)
        self.assertEqual({"start": "2026-07-13", "days": 56}, facts["period"])
        self.assertEqual(9, facts["block_review"]["compliance"]["completed"])
        # Only the records set from the period's start on.
        self.assertEqual(
            ["2026-08-25", "2026-09-01"],
            [e["date"] for e in facts["records_set"]["set_in_period"]],
        )
        # Thresholds and zones, with the profile's threshold fields; not the
        # goals, not a unit, not a change before the period.
        self.assertEqual(
            [
                ("2026-08-21", "profile", ["first_threshold_hr"]),
                ("2026-08-18", "first_threshold", ["origin", "value"]),
                ("2026-07-20", "zone_configuration", ["threshold"]),
            ],
            [
                (c["date"], c["entity_type"], c["fields"])
                for c in facts["threshold_changes"]
            ],
        )
        self.assertEqual("ride:2026-08-18", facts["threshold_changes"][1]["entity_id"])
        self.assertEqual(
            [{"sport": "ride", "date": "2026-08-30"}], facts["power_meter_changes"]
        )
        self.assertEqual(81.2, facts["body"]["weight"]["latest_kg"])
        self.assertIn({"sections": ["control_runs"]}, reads.calls)
        self.assertEqual("r1", facts["control_runs"]["routes"][0]["route_id"])
        energy = facts["energy"]["energy"]
        self.assertEqual(
            {"deficit_kcal": 310, "availability_kcal_per_kg_ffm": 38}, energy
        )
        self.assertIn({"energy": True, "date": "2026-09-08"}, reads.calls)
        # The tests come out of the planning brief, which keeps the rest.
        self.assertEqual({"run": "2026-08-20", "ride": None}, facts["tests"])
        self.assertNotIn("last_tests", facts["context"]["planning_brief"])
        self.assertIn("lessons", facts["context"]["planning_brief"])
        with self.assertRaises(AppError):
            McpContextPacks(lambda: reads, lambda: _REVIEW_TODAY).build(
                {"task": "progress_review", "days": 30}
            )

    def test_the_week_pack_holds_the_current_week_planned_and_done(self) -> None:
        reads = _review_reads(0)
        packs = McpContextPacks(lambda: reads, lambda: _REVIEW_TODAY)
        pack = packs.build({"task": "adjust_week", "date": "2026-09-13"})
        facts = pack["facts"]
        self.assertTrue(pack["projection"]["complete"])
        week = facts["week"]
        self.assertEqual(("2026-09-07", "2026-09-13"), (week["start"], week["end"]))
        # Of the future units, the one of this week.
        self.assertEqual(["u-wed"], [u["id"] for u in week["planned_units"]])
        # Thursday is free, Saturday limited, Sunday has no row at all; today
        # (Wednesday) is planned and Friday is blocked.
        self.assertEqual(
            [
                {"date": "2026-09-10", "markers": []},
                {"date": "2026-09-12", "markers": ["short_only"]},
                {"date": "2026-09-13", "markers": []},
            ],
            week["free_days"],
        )
        report = facts["week_report"]
        self.assertNotIn("zones", report)
        self.assertEqual(
            ["2026-09-07"],
            [d["date"] for d in report["daily"] if d["activities"]],
        )
        self.assertEqual(
            {"sessions": 3, "completed": 1, "missed": 1}, report["planning"]
        )
        self.assertEqual("Grippe", report["checkins"][0]["illness"])
        self.assertEqual({"ride": {"completed": 1}}, facts["plan_progress"]["sports"])
        self.assertIn({"sections": ["progress"], "days": 7}, reads.calls)
        # The leg-strength counts leave the brief for the facts.
        self.assertEqual(
            {"weeks": [{"week_start": "2026-09-07", "legs": 0}]}, facts["leg_strength"]
        )
        self.assertNotIn("strength", facts["context"]["planning_brief"])
        days = facts["context"]["daily_planning_context"]
        self.assertEqual("2026-09-02", days[0]["date"])
        self.assertEqual("2026-09-12", days[-1]["date"])
        # Another week is not this week's context.
        with self.assertRaises(AppError):
            packs.build({"task": "adjust_week", "date": "2026-09-14"})

    def test_the_race_pack_holds_every_fact_of_the_race(self) -> None:
        # #4587: race plan, weather, season, long session, taper, result and
        # predictions were eight reads over five screens.
        reads = _race_reads()
        pack = _race_packs(reads).build({"task": "race"})
        facts = pack["facts"]
        self.assertTrue(pack["projection"]["complete"])
        self.assertLessEqual(_chars(pack), mcp_surface.RESULT_CHARS - 1_000)
        for key in (*_RACE_FACTS, "context"):
            self.assertIn(key, facts)
        for section in _CONTEXT["race"]:
            self.assertIn(section, facts["context"])
        # No competition named: the next A race.
        self.assertEqual("next_target", facts["selection"])
        self.assertEqual("c-a", facts["competition"]["id"])
        # 18 days out: peak phase (15 to 42 days), 2 whole weeks to go.
        self.assertEqual(
            (18, 2, "peak"),
            tuple(facts["season"][k] for k in ("days_to_race", "weeks_to_go", "phase")),
        )
        self.assertEqual(
            298, facts["race_plan"]["pacing"]["sections"][0]["pace_s_per_km"]
        )
        self.assertEqual(
            {"g_per_hour": 60}, facts["race_plan"]["carbohydrates"]["during"]
        )
        self.assertNotIn("weather", facts["race_plan"])
        self.assertEqual("ready", facts["race_weather"]["status"])
        # The longest session: 9,000 s of a 6,300 s race, 17 km of 21.097 km.
        longest = facts["longest_session"]
        self.assertEqual(
            (9000, 6300, 1.43),
            tuple(
                longest[k]
                for k in ("longest_duration_s", "race_duration_s", "duration_share")
            ),
        )
        self.assertEqual(0.81, longest["distance_share"])
        self.assertEqual("a-long", longest["sessions"][0]["activity_id"])
        # Taper by hand: 7,200 + 3,600 + 9,000 s done and 3,600 s planned in
        # 08-30..09-12 = 390 min; 5,400 + 3,600 + 2,700 s in 09-13..09-26 = 195
        # min (the strength unit and the session before the window excluded).
        taper = facts["taper"]
        self.assertEqual(
            (390, 195, 50.0),
            tuple(
                taper[k] for k in ("previous_minutes", "final_minutes", "reduction_pct")
            ),
        )
        self.assertEqual(
            ("within", [40, 60], True, 4),
            (
                taper["position"],
                taper["target_reduction_pct"],
                taper["rule_applies"],
                taper["units_planned_in_final_window"],
            ),
        )
        self.assertIn(
            ("list_recent_activities", {"days": 11, "limit": 500}), reads.calls
        )
        # Of the earlier halves the newest; not the 10 km, not the ride.
        last = facts["last_comparable_result"]
        self.assertEqual("c-old", last["competition"]["id"])
        self.assertEqual(6600, last["result"]["duration_s"])
        # Two sources with their own labels, never one number: Garmin's run
        # values (not the ride's FTP) and the run fit without its efforts.
        predictions = facts["predictions"]
        self.assertEqual({"garmin", "critical_power_model"}, set(predictions))
        self.assertEqual("Garmin Connect", predictions["garmin"]["source"])
        self.assertEqual(
            ["run_5k_seconds", "run_marathon_seconds"],
            list(predictions["garmin"]["metrics"]),
        )
        self.assertEqual(
            "Garmin Connect",
            predictions["garmin"]["metrics"]["run_5k_seconds"]["source"],
        )
        model = predictions["critical_power_model"]
        self.assertIn("experimental", model["source"])
        self.assertEqual(
            [{"sport": "run", "environment": "outdoor", "status": "ok", "cs_mps": 3.9}],
            model["fits"],
        )

    def test_the_race_pack_chooses_the_competition_and_names_gaps(self) -> None:
        packs = _race_packs(_race_reads())
        named = packs.build({"task": "race", "competition_id": "c-b"})["facts"]
        self.assertEqual(
            ("requested", "c-b"), (named["selection"], named["competition"]["id"])
        )
        # A B race has no taper rule and no stored plan: both said so.
        self.assertFalse(named["taper"]["rule_applies"])
        self.assertEqual("unavailable", named["race_plan"]["status"])
        self.assertEqual("unavailable", named["race_weather"]["status"])
        # A race that is over has no taper to judge; its sport sets the predictions.
        past = packs.build({"task": "race", "competition_id": "c-ride"})["facts"]
        self.assertEqual("race_passed", past["taper"]["status"])
        self.assertEqual("not_for_sport", past["predictions"]["garmin"]["status"])
        self.assertEqual(
            ["ride"],
            [
                fit["sport"]
                for fit in past["predictions"]["critical_power_model"]["fits"]
            ],
        )
        # Without an A race the next event; without any, an answer that says so.
        only_b = [_race("c-b", "2026-10-18", "B", "10000")]
        facts = _race_packs(_race_reads(races=only_b)).build({"task": "race"})["facts"]
        self.assertEqual(
            ("next_event", "c-b"), (facts["selection"], facts["competition"]["id"])
        )
        none = _race_packs(_race_reads(races=[])).build({"task": "race"})
        self.assertEqual("no_competition", none["facts"]["status"])
        self.assertTrue(none["projection"]["complete"])
        with self.assertRaises(AppError) as unknown:
            packs.build({"task": "race", "competition_id": "nope"})
        self.assertEqual("unknown_competition", unknown.exception.reason)
        with self.assertRaises(AppError):
            packs.build({"task": "race", "competition_id": 7})
        with self.assertRaises(AppError):
            McpContextPacks(lambda: _race_reads(), lambda: _REVIEW_TODAY).build(
                {"task": "race"}
            )

    def test_a_race_pack_over_its_budget_names_what_it_cut(self) -> None:
        for bulk in (0, 300):
            with self.subTest(bulk=bulk):
                pack = _race_packs(_race_reads(bulk)).build({"task": "race"})
                self.assertLessEqual(_chars(pack), mcp_surface.RESULT_CHARS - 1_000)
                cut = pack["projection"]["omitted_sections"]
                for key in (*_RACE_FACTS, "context"):
                    self.assertTrue(key in pack["facts"] or key in cut, key)
                self.assertIs(pack["projection"]["complete"], not bulk)
                self.assertEqual(
                    bool(bulk),
                    bool(cut or pack["projection"]["truncated_sections"]),
                )

    def test_the_briefing_pack_names_every_kind_of_open_item(self) -> None:
        # #4585: with the morning check-in and the automatic analysis gone,
        # nothing told the athlete what is open; one read does.
        reads = _briefing_reads()
        pack = _briefing_pack(reads, _briefing_sources())
        facts = pack["facts"]
        self.assertTrue(pack["projection"]["complete"])
        self.assertLessEqual(_chars(pack), mcp_surface.RESULT_CHARS - 1_000)
        for key in ("open_kinds", *KINDS, "context"):
            self.assertIn(key, facts)
        # Every kind but the uncovered one is open, in the order of KINDS.
        self.assertEqual(
            [kind for kind in KINDS if kind != "session_analysis"], facts["open_kinds"]
        )
        self.assertEqual("not_covered", facts["session_analysis"]["status"])
        counts = {kind: facts[kind].get("count") for kind in KINDS}
        # By hand from the fixtures: 4 unrated sessions of the 7 days, 1 missed
        # unit, 1 moved unit (u-1 twice), 2 offers, 1 stale threshold, 1 hint,
        # 2 conflicts (a competition, a unit), 2 newest-failed jobs (Garmin and
        # Intervals), 2 units waiting for Garmin in 14 days, 2 products, 3
        # energy gaps (2 weigh-in windows, 1 stale skinfold) and 1 part due.
        self.assertEqual(
            {
                "sessions_without_feedback": 4,
                "session_analysis": None,
                "missed_units": 1,
                "moved_units": 1,
                "threshold_offers": 2,
                "stale_thresholds": 1,
                "infection_hint": 1,
                "sync_conflicts": 2,
                "failed_jobs": 2,
                "units_not_pushed": 2,
                "incomplete_products": 2,
                "energy_gaps": 3,
                "maintenance_due": 1,
            },
            counts,
        )
        self.assertEqual(
            ["s-3", "s-2", "s-1", "s-0"], facts["sessions_without_feedback"]["samples"]
        )
        self.assertEqual("u-1", facts["moved_units"]["samples"][0]["unit_id"])
        self.assertEqual(
            ["j-1", "j-5"], [job["id"] for job in facts["failed_jobs"]["samples"]]
        )
        self.assertEqual(
            [("u-a", None), ("u-d", "unmapped")],
            [(u["id"], u["blocked"]) for u in facts["units_not_pushed"]["samples"]],
        )
        self.assertEqual(
            ["competition", "planned_unit"],
            [row["kind"] for row in facts["sync_conflicts"]["samples"]],
        )
        self.assertEqual(
            ["weigh_ins", "weigh_ins", "skinfold"],
            [gap["gap"] for gap in facts["energy_gaps"]["samples"]],
        )
        self.assertEqual("e-1", facts["maintenance_due"]["samples"][0]["id"])
        # Each open kind points at the tool that reads more and the screen.
        for kind in facts["open_kinds"]:
            self.assertTrue(
                facts[kind]["read"] and facts[kind]["screen"].startswith("#")
            )
        self.assertIn(
            ("read_nutrition", {"energy": True, "date": "2026-09-08"}), reads.calls
        )
        # The "Offen" list links these: the sync state of a provider is shown
        # under Anbindungen, a unit's conflict in the calendar, a competition's
        # alone under Wettkämpfe.
        self.assertEqual("#more/connections", facts["failed_jobs"]["screen"])
        self.assertEqual("#plan/overview", facts["sync_conflicts"]["screen"])
        only = _briefing_pack(reads, _briefing_sources(planned_units=list))["facts"]
        self.assertEqual("#plan/season", only["sync_conflicts"]["screen"])

    def test_the_briefing_reads_every_kind_over_the_real_wiring(self) -> None:
        # The route of the "Offen" list asks the same owners as the pack: on an
        # empty athlete every kind answers and none says unavailable, and none
        # is open (no skinfold ever recorded is no gap).
        from support import (
            canonical_backfill_stopped,
            isolated_server,
            metric_export_stopped,
            reset_application_state,
        )

        import server

        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="briefing-")))
        self.enterContext(isolated_server(server, root))
        self.enterContext(canonical_backfill_stopped(server))
        self.enterContext(metric_export_stopped(server))
        reset_application_state(server)
        found = read_briefing(
            server.APP.coach_read_tools.read_service(),
            wiring.briefing_sources(server.APP),
            date(2026, 9, 7),
        )
        self.assertEqual("2026-09-07", found["as_of"])
        self.assertEqual([], found["open_kinds"])
        self.assertEqual(
            {
                kind: "not_covered" if kind == "session_analysis" else "ok"
                for kind in KINDS
            },
            {kind: item["status"] for kind, item in found["items"].items()},
        )
        # The real wiring records the read for the diagnostics (#4678).
        recorded = server.APP.briefing_counts.summary()
        self.assertEqual("2026-09-07", recorded["as_of"])
        self.assertEqual(set(KINDS), set(recorded["kinds"]))

    def test_the_briefing_records_counts_per_kind_without_samples(self) -> None:
        # #4678: the diagnostics' Offen counts come from the last read: status
        # and count per kind, the time, and no sample, id or reason text.
        counts = BriefingCounts(lambda: "2026-09-10T10:00:00+00:00")
        self.assertEqual(
            {"computed_at": None, "as_of": None, "kinds": {}}, counts.summary()
        )
        reads = _briefing_reads()
        _briefing_pack(reads, _briefing_sources(recorded=counts.record))
        found = counts.summary()
        self.assertEqual("2026-09-10T10:00:00+00:00", found["computed_at"])
        self.assertEqual(KINDS, tuple(found["kinds"]))
        # By hand from the fixtures (see the pack test): 4 unrated sessions of
        # the 7 days, 1 missed unit; the uncovered kind has no count.
        self.assertEqual(
            {"status": "ok", "count": 4}, found["kinds"]["sessions_without_feedback"]
        )
        self.assertEqual({"status": "ok", "count": 1}, found["kinds"]["missed_units"])
        self.assertEqual(
            {"status": "not_covered", "count": None}, found["kinds"]["session_analysis"]
        )
        for kind in found["kinds"].values():
            self.assertEqual({"status", "count"}, set(kind))

    def test_skinfold_gaps_count_only_once_a_skinfold_was_recorded(self) -> None:
        # Athlete decision (#4585): without a skinfold ever, only missing
        # weigh-ins are a gap; a recorded skinfold gone stale is one too.
        windows = [{"end": "2026-08-30", "insufficient": "weighins"}]

        def gaps(missing: str | None) -> list[str]:
            energy = {"window_basis": windows, "skinfold_missing": missing}
            facts = _briefing_pack(
                _briefing_reads({"read_nutrition": {"energy": energy}}),
                _briefing_sources(),
            )["facts"]
            return [gap["gap"] for gap in facts["energy_gaps"]["samples"]]

        self.assertEqual(["weigh_ins"], gaps("no_skinfold"))
        self.assertEqual(["weigh_ins"], gaps("no_weight"))
        self.assertEqual(["weigh_ins"], gaps(None))
        self.assertEqual(["weigh_ins", "skinfold"], gaps("skinfold_too_old"))

    def test_the_briefing_counts_nothing_as_zero_and_names_unreadable_sources(
        self,
    ) -> None:
        empty = _briefing_sources(
            unrated_sessions=lambda day: [],
            week_plan=dict,
            threshold_offers=list,
            threshold_warnings=lambda: None,
            infection_hint=lambda: None,
            sync_jobs=list,
            planned_units=list,
            equipment=dict,
        )
        facts = _briefing_pack(
            _briefing_reads({"read_nutrition": {"energy": {}}}), empty
        )["facts"]
        self.assertEqual([], facts["open_kinds"])
        for kind in KINDS:
            if kind != "session_analysis":
                self.assertEqual(
                    ("ok", 0, []),
                    tuple(facts[kind][key] for key in ("status", "count", "samples")),
                    kind,
                )
        # A source that cannot be read is unknown, never zero.
        broken = _briefing_sources(equipment=_unavailable, planned_units=_unavailable)
        facts = _briefing_pack(_briefing_reads(), broken)["facts"]
        self.assertEqual("unavailable", facts["maintenance_due"]["status"])
        self.assertEqual("unavailable", facts["units_not_pushed"]["status"])
        self.assertNotIn("maintenance_due", facts["open_kinds"])
        # Without the units the known competition conflict is a lower bound ("1+"),
        # still open, never a complete total.
        conflicts = facts["sync_conflicts"]
        self.assertEqual(
            (1, True, "unavailable", ["competition"]),
            (
                conflicts["count"],
                conflicts["at_least"],
                conflicts["units"],
                [row["kind"] for row in conflicts["samples"]],
            ),
        )
        self.assertIn("sync_conflicts", facts["open_kinds"])
        with self.assertRaises(AppError):
            _briefing_pack(_briefing_reads(), None)


if __name__ == "__main__":
    unittest.main()
