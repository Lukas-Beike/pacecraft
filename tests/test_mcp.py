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
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

from support import dispatch_route, make_config, temp_database

from backend.athlete.body_records import CurrentBody, body_fat_on
from backend.backup import restore_validation
from backend.backup.export import application_state
from backend.coach import mcp_surface
from backend.coach.context import CoachContextService
from backend.coach.mcp_credentials import (
    McpCredentialStore,
    McpWrongPeer,
    stored_scope_counts,
)
from backend.coach.mcp_packs import McpContextPacks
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
from backend.http_api.mcp import McpRoutes, default_gateways
from backend.http_api.rate_limit import RateLimiter
from backend.http_api.route_table import Access, Route
from backend.provider_credentials import CREDENTIAL_KV_KEYS, MCP_CREDENTIALS_KEY

PASSWORD = "fake-app-password-1234"
# The budgeted local writes of the former middle level, offered to Schreibend
# since the two levels (#4519).
_LOCAL_WRITES = {
    "calculate_food_nutrition",
    "fill_nutrition_product_gaps",
    "get_sync_job",
    "log_nutrition_template",
    "lookup_food",
    "manage_nutrition_products",
    "save_body_entry",
    "save_nutrition_entry",
    "save_nutrition_product",
    "save_nutrition_template",
    # The race fuelling plan of one race day (#4913).
    "save_race_fuelling_plan",
    # The gut tolerance of one fuelled session (#4925).
    "save_session_tolerance",
    # The athlete's mark of one diary day (#4922).
    "set_diary_day_mark",
    # The cook of one saved pot (#5000).
    "save_pot_cook",
    # Copied meals and week templates plan drafts (#5004).
    "copy_meals_as_drafts",
    "save_week_template",
    "apply_week_template",
    "save_skinfolds",
    "update_nutrition_entry",
}
# The former Vollzugriff's own tools (#4402), with the local writes above the
# whole of Schreibend.
_FULL = {
    # The two named delete tools (#4432).
    "delete_nutrition_entry",
    "delete_nutrition_template",
    # An own change or MCP turn, never a creation (#4597).
    "undo_training_change",
    "update_profile",
    "start_provider_refresh",
}
_LOCAL_READS = {
    "read_coach_context",
    "read_profile",
    "list_change_history",
    "read_nutrition",
    "list_incomplete_nutrition_products",
    "check_meal_plan",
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
            for name in ("save_nutrition_entry",)
        ]
        surface = mcp_surface.McpCoachSurface(
            lambda: dialogue, lambda: self.read_tools, lambda: writes
        )
        tool = next(
            item
            for item in surface.tools("full")
            if item["name"] == "save_nutrition_entry"
        )
        request = tool["inputSchema"]["properties"]["_request"]
        self.assertEqual(set(request["properties"]), {"target", "summary"})
        self.assertEqual(request["required"], ["target", "summary"])
        self.assertFalse(tool["annotations"]["readOnlyHint"])
        self.assertEqual(
            surface.call(
                "full",
                "save_nutrition_entry",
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
            "save_nutrition_entry",
            {"_request": {"target": "local"}, "payload": {"units": [{"name": "Run"}]}},
            "",
        )
        self.assertEqual(
            {item["name"] for item in surface.tools("read")},
            {mcp_surface.PLAYBOOK_TOOL},
        )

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
            self.assertEqual(entry["frontmatter"]["metadata"], {"version": "30"})
        # #4997: the skill meal-planning carries both parts, the kind serves the checks.
        planning = mcp_surface.read_skill_file("skill://meal-planning/SKILL.md")["text"]
        self.assertIn("6i.4 Meal plans (#4932)", planning)
        self.assertIn("6i.4g energy_availability", planning)
        self.assertIn("meal_planning_checks", mcp_surface.PLAYBOOK_KINDS)
        self.assertIn(
            "6i.4g energy_availability",
            mcp_surface.coaching_text("meal_planning_checks"),
        )
        # No orphaned follow-up of a dropped sentence, no empty rule number
        # (Gitar on #4411).
        core = mcp_surface.coaching_text("coach")
        self.assertNotIn("very next Coach Chat", core)
        self.assertEqual(re.findall(r"(?m)^\d+[a-z]?\.\s+\d+[a-z]?\.\s", core), [])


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
        server_info = result["_meta"]["io.modelcontextprotocol/serverInfo"]
        self.assertEqual(
            (server_info["name"], server_info["title"]), ("pacecraft", "Fuelcraft")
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
            {"meal-logging", "meal-planning"},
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
                "params": {"name": "nutrition", "arguments": "x"},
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

    def test_the_meals_pack_fits_a_skinfold_body_fat(self) -> None:
        # #4901: the newest skinfold's day reached the pack as a date object and
        # the size count failed; the body section dates are ISO strings.
        fat = body_fat_on({date(2026, 9, 5): 14.2}, {}, _PACK_TODAY)
        service = CoachContextService(
            profile=dict,
            current_body=lambda: CurrentBody(81.04, fat),
            products=lambda limit: [],
            mcp_written=list,
            today=lambda: _PACK_TODAY,
            # #4928: the skinfold sum rides in the body section.
            skinfold_sum=lambda: {"mm": 41.5, "change_mm": -3.0, "band_mm": 2.0},
        )

        def execute(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            return {"ok": True, "entries": [], "summaries": []}

        reads: Any = SimpleNamespace(
            execute=execute,
            context_sections=lambda sections: (
                sections,
                service.build(frozenset(sections)),
            ),
        )
        pack = _built_pack(reads, "meals")
        stored = pack["facts"]["context"]["body"]["body_fat"]
        self.assertEqual(("skinfold", 14.2), (stored["source"], stored["body_fat_pct"]))
        self.assertEqual("2026-09-05", stored["measured_on"])
        self.assertEqual(41.5, pack["facts"]["context"]["body"]["skinfold_sum"]["mm"])

    def test_the_product_section_marks_what_is_not_to_be_suggested(self) -> None:
        # #4993: a plan never proposes a product marked "nicht vorschlagen".
        rows: list[dict[str, Any]] = [
            {"id": "p1", "name": "Leberwurst", "not_suggest": True},
            {"id": "p2", "name": "Skyr"},
        ]
        service = CoachContextService(
            profile=dict,
            current_body=lambda: CurrentBody(81.0, None),
            products=lambda limit: rows,
            mcp_written=list,
            today=lambda: _PACK_TODAY,
        )
        items = service.build(frozenset({"nutrition_products"}))["nutrition_products"][
            "items"
        ]
        self.assertEqual(
            [("p1", True), ("p2", None)],
            [(item["id"], item.get("not_suggest")) for item in items],
        )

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


if __name__ == "__main__":
    unittest.main()
