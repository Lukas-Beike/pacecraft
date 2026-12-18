"""Executable tool coverage, not an evaluation of language-model recognition.
The calls of an MCP client and the provider reads are scripted; the MCP
dispatch (scope check, write gate under the MCP authority, request validation,
tools, transactions and receipts) executes against disposable state. Each
coverage claim must be observed as a successful tool result at runtime.
"""

import functools
import json
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

# The repository root, for running this file as a script with --write.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import snapshot_seed
from dialogue_harness import McpDialogueHarness, server
from support import latest_tool_outputs, store_garmin_activities

from backend.coach.tool_specs import (
    MCP_SCOPES,
    READ_ONLY_TOOLS,
    TOOL_SPECS,
)
from backend.coach.write_gate import TOOL_DOMAIN
from backend.http_api import wiring as http_wiring
from backend.providers import http as provider_http
from backend.sync.full_resync import FullProviderResyncService
from backend.sync.garmin_body_push import GarminBodyPushService
from backend.sync.wahoo_weight_push import WahooWeightPushService


def covers(*cases):
    def decorate(test):
        @functools.wraps(test)
        def checked(self):
            test(self)
            self.assertFalse(
                set(cases) - self.observed,
                "Declared successful tool cases were not executed: "
                + ", ".join(sorted(set(cases) - self.observed)),
            )

        checked.tool_cases = frozenset(cases)
        return checked

    return decorate


# Remote writes need athlete wording that names the sync.
def message_for(tool):
    if TOOL_DOMAIN.get(tool) == "remote_intervals":
        return "Bitte mit Intervals synchronisieren."
    return "Bitte so ausführen."


# The successful variants a writing MCP credential may run. The archive of a
# unit, the delete of a template or plan, the sync repair and the sync of all
# pending units, a full resync, a replace, and the other product actions stay in
# the app: their denial is tested in test_mcp_writes.
REQUIRED_VARIANTS = {
    "start_provider_refresh": {"garmin"},
    "manage_nutrition_products": {"favorite"},
}


def variants(name, arguments, result):
    if name == "start_provider_refresh":
        return {arguments["_request"]["target"]}
    if name == "manage_nutrition_products":
        return {arguments["payload"]["action"]}
    return {"success"}


ROOT = Path(__file__).resolve().parents[1]
COVERAGE_DOC = ROOT / "docs/coach-tool-coverage.md"
TOOL_MAP_DOC = ROOT / "openspec/COACH_TOOLS.md"
SPECS_DIR = ROOT / "openspec/specs"
BEGIN = "<!-- BEGIN GENERATED TOOL TABLE -->\n"
END = "<!-- END GENERATED TOOL TABLE -->\n"


def declared_cases() -> dict[str, dict[str, set[str]]]:
    """Tool -> successful variant -> the tests that declare it with ``covers``."""
    cases: dict[str, dict[str, set[str]]] = {}
    for name in dir(CoachToolCoverageTests):
        for case in getattr(getattr(CoachToolCoverageTests, name), "tool_cases", ()):
            tool, variant = case.split(":", 1)
            cases.setdefault(tool, {}).setdefault(variant, set()).add(name)
    return cases


def coverage_table() -> str:
    lines = [
        "| Tool | Successful variants | Scenario tests |",
        "| --- | --- | --- |",
    ]
    for tool, variants in sorted(declared_cases().items()):
        tests = sorted(set().union(*variants.values()))
        lines.append(
            f"| `{tool}` | {', '.join(f'`{v}`' for v in sorted(variants))} "
            f"| {', '.join(f'`{test}`' for test in tests)} |"
        )
    return "\n".join(lines) + "\n"


def retired(ref: str) -> bool:
    """Whether a requirement reference names a capability that no longer exists."""
    return not (SPECS_DIR / ref.split("/", 1)[0]).is_dir()


def requirement_headings() -> dict[str, str]:
    """``capability/<id or title>`` -> ``capability / <full requirement heading>``."""
    headings: dict[str, str] = {}
    for spec in sorted(SPECS_DIR.glob("*/spec.md")):
        capability = spec.parent.name
        for line in spec.read_text(encoding="utf-8").splitlines():
            if line.startswith("### Requirement: "):
                heading = line.removeprefix("### Requirement: ").strip()
                full = f"{capability} / {heading}"
                headings[f"{capability}/{heading}"] = full
                headings.setdefault(f"{capability}/{heading.split(' ', 1)[0]}", full)
    return headings


def tool_map_table() -> str:
    from backend.coach.tool_specs import TOOL_SPECS

    catalog = server.COACH_TOOL_CAPABILITIES
    headings = requirement_headings()
    cases = declared_cases()
    lines = [
        "| Tool | Surface / effect | Gate domain | Owner | Requirements | Scenario tests |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for spec in sorted(TOOL_SPECS, key=lambda item: item.name):
        item = catalog[spec.name]
        requirements = "; ".join(
            f"`{headings.get(ref, ('retired ' if retired(ref) else 'MISSING ') + ref)}`"
            for ref in spec.requirements
        )
        tests = sorted(set().union(*cases.get(spec.name, {}).values()))
        scenario = (
            ", ".join(f"`{test}`" for test in tests)
            if spec.name in MCP_SCOPES
            else "no MCP scope"
        )
        lines.append(
            f"| `{spec.name}` | {item['surface']} / {spec.effect} "
            f"| {'read' if spec.effect == 'read' else spec.domain or 'ungated'} "
            f"| {spec.owner} | {requirements} "
            f"| {scenario} |"
        )
    return "\n".join(lines) + "\n"


CONTRACTS_BEGIN = "<!-- BEGIN GENERATED TOOL CONTRACTS -->\n"
CONTRACTS_END = "<!-- END GENERATED TOOL CONTRACTS -->\n"
_BOUNDS = (
    ("minLength", "≥{} chars"),
    ("maxLength", "≤{} chars"),
    ("minimum", "≥{}"),
    ("exclusiveMinimum", ">{}"),
    ("exclusiveMaximum", "<{}"),
    ("maximum", "≤{}"),
    ("minItems", "≥{} items"),
    ("minProperties", "≥{} properties"),
    ("maxItems", "≤{} items"),
    ("pattern", "pattern `{}`"),
    ("format", "{}"),
)


def _terms(item: dict, each: str = "") -> list[str]:
    terms = [f"{each}{text.format(item[key])}" for key, text in _BOUNDS if key in item]
    if item.get("uniqueItems"):
        terms.append(f"{each}unique items")
    if "enum" in item:
        values = ", ".join(f"`{json.dumps(value)}`" for value in item["enum"])
        terms.append(f"{each}one of {values}")
    return terms


def _names(fields) -> str:
    return ", ".join(f"`{field}`" for field in fields)


def _clause(option: dict) -> str:
    """A ``oneOf`` branch made of ``required`` and ``not`` conditions."""
    parts = [f"with {_names(option['required'])}"] if "required" in option else []
    excluded = option.get("not", {})
    fields = excluded.get("required", []) + [
        field for branch in excluded.get("anyOf", ()) for field in branch["required"]
    ]
    if fields:
        parts.append(f"without {_names(fields)}")
    return " ".join(parts)


# Every schema keyword the catalogue renders or deliberately leaves out.
RENDERED_KEYWORDS = frozenset(
    {key for key, _ in _BOUNDS}
    | {"type", "properties", "items", "required", "enum", "anyOf", "oneOf", "not"}
    | {"uniqueItems", "additionalProperties", "description"}
)


def schema_keywords(schema) -> set[str]:
    """The JSON-schema keywords used anywhere in ``schema``."""
    if isinstance(schema, list):
        return set().union(*map(schema_keywords, schema)) if schema else set()
    if not isinstance(schema, dict):
        return set()
    found = set(schema)
    for key, value in schema.items():
        if key == "properties":
            found |= schema_keywords(list(value.values()))
        elif key != "enum":
            found |= schema_keywords(value)
    return found


def _parameters(schema: dict, prefix: str = "") -> list[str]:
    """One line per parameter: path, required mark, type and bounds."""
    lines = []
    required = set(schema.get("required", ()))
    for name, item in schema.get("properties", {}).items():
        path = f"{prefix}{name}"
        kind = item.get("type", "any")
        kind = "/".join(kind) if isinstance(kind, list) else kind
        if "oneOf" in item:
            kind += "; exactly one of: " + " | ".join(map(_clause, item["oneOf"]))
        options = item.get("anyOf", ())
        if options and all(set(option) == {"required"} for option in options):
            kind += "; needs one of " + ", ".join(
                f"`{option['required'][0]}`" for option in options
            )
        elif options:
            kind = " or ".join(
                " ".join([option.get("type", "any"), *_terms(option)])
                for option in item["anyOf"]
            )
        items = item.get("items", {})
        scalar_items = "type" in items and "properties" not in items
        if scalar_items:
            item_kind = items["type"]
            kind += " of " + (
                "/".join(item_kind) if isinstance(item_kind, list) else item_kind
            )
        terms = [kind, *_terms(item), *(_terms(items, "each ") if scalar_items else ())]
        mark = "*" if name in required else ""
        lines.append(f"`{path}`{mark} ({'; '.join(terms)})")
        lines += _parameters(item, f"{path}.")
        lines += _parameters(items, f"{path}[].")
        lines += _variants(items, f"{path}[]")
    return lines


def _variants(schema: dict, path: str) -> list[str]:
    """The fields of each object variant, tagged by its first enum field."""
    lines = []
    for number, option in enumerate(schema.get("anyOf", ()), 1):
        if "properties" not in option:
            continue
        tag = next(
            (
                f"{key}=" + "|".join(map(str, value["enum"]))
                for key, value in option["properties"].items()
                if "enum" in value
            ),
            f"variant {number}",
        )
        lines += _parameters(option, f"{path}({tag}).")
    return lines


def _gate_facts(spec) -> str:
    from backend.coach.change_receipts import _FULLY_TRACKED_TOOLS

    facts = [f"effect `{spec.effect}`"]
    if spec.domain:
        facts.append(f"gate domain `{spec.domain}`")
    for flag, text in (
        (spec.deletes, "needs a confirmed delete request"),
        (spec.whole_plan, "whole-plan change"),
        (spec.no_record, "counts no records toward the bulk check"),
        (spec.needs_approval, "applies only an approved preview"),
        (spec.plan_checked, "plan checked"),
        (spec.self_guarded, "plan check inside the tool"),
        (spec.external_food_lookup, "may call the food database"),
    ):
        if flag:
            facts.append(text)
    if spec.bulk_from:
        facts.append(f"bulk from {spec.bulk_from} records")
    if spec.record_lists:
        facts.append(
            "records counted from " + ", ".join(f"`{n}`" for n in spec.record_lists)
        )
    if spec.done:
        facts.append(f"receipt „{spec.done}“")
    if spec.action:
        facts.append(f"proposal card „{spec.action}“")
    if spec.effect != "read":
        facts.append(
            "fully tracked by change history"
            if spec.name in _FULLY_TRACKED_TOOLS
            else "not fully tracked (no turn undo)"
        )
    return "; ".join(facts)


def tool_contracts() -> str:
    """Parameters and gate facts per tool, from the schemas and the tool specs."""
    from backend.coach.authorization import request_schema
    from backend.coach.tool_specs import TOOL_SPECS

    schemas = {tool["name"]: tool for tool in server.COACH_STRUCTURED_TOOLS}
    schemas.update({tool["name"]: tool for tool in server.COACH_DIALOGUE_TOOLS})
    lines = [
        "### `_request` envelope",
        "",
        "Every dialogue tool marked `_request`* below requires this object:",
        "",
        *(f"- {line}" for line in _parameters(request_schema())),
    ]
    for spec in sorted(TOOL_SPECS, key=lambda item: item.name):
        parameters = dict(schemas[spec.name]["parameters"])
        properties = dict(parameters.get("properties", {}))
        envelope = properties.pop("_request", None)
        rendered = _parameters({**parameters, "properties": properties})
        if envelope is not None:
            rendered.append("`_request`* (the envelope above)")
        lines += [
            "",
            f"### `{spec.name}`",
            "",
            _gate_facts(spec) + ".",
            "",
            *(f"- {line}" for line in rendered or ["no parameters"]),
        ]
    return "\n".join(lines) + "\n"


def _generated(path: Path, begin: str = BEGIN, end: str = END) -> str:
    return path.read_text(encoding="utf-8").split(begin, 1)[1].split(end, 1)[0]


def write_generated_tables() -> None:
    for path, begin, end, table in (
        (COVERAGE_DOC, BEGIN, END, coverage_table()),
        (TOOL_MAP_DOC, BEGIN, END, tool_map_table()),
        (TOOL_MAP_DOC, CONTRACTS_BEGIN, CONTRACTS_END, tool_contracts()),
    ):
        before, rest = path.read_text(encoding="utf-8").split(begin, 1)
        path.write_text(
            before + begin + table + end + rest.split(end, 1)[1],
            encoding="utf-8",
            newline="\n",
        )


class CoachToolCoverageTests(McpDialogueHarness, unittest.TestCase):
    def test_garmin_catch_up_tool_schema_requires_explicit_history_window(self):
        refresh = next(
            tool
            for tool in server.COACH_DIALOGUE_TOOLS
            if tool["name"] == "start_provider_refresh"
        )
        self.assertIn("read-only provider refresh", refresh["description"])
        self.assertIn("Garmin catch-up", refresh["description"])
        self.assertIn("days=30", refresh["description"])
        self.assertIn(
            "explicitly requested Garmin catch-up",
            refresh["parameters"]["properties"]["days"]["description"],
        )

    def setUp(self):
        super().setUp()
        self.observed = set()
        self.issued = {}
        for owner, name in (
            (server.PROVIDER_TRANSPORT.json_http_client(), "request"),
            (provider_http, "urlopen"),
        ):
            guard = patch.object(
                owner,
                name,
                side_effect=AssertionError(
                    "Unexpected network access in synthetic Coach test"
                ),
            )
            guard.start()
            self.addCleanup(guard.stop)

    def call(self, *args, **kwargs):
        response = super().call(*args, **kwargs)
        item = response["output"][0]
        self.issued[item["call_id"]] = json.loads(item["arguments"])
        # A scripted call uses the shape the MCP client is offered (#3640's body
        # tools read flat fields the schema wrapped in payload).
        schema = next(
            (t for t in self.surface.tools("full") if t["name"] == item["name"]),
            None,
        )
        if schema is not None:
            self.assertLessEqual(
                set(self.issued[item["call_id"]]),
                set(schema["inputSchema"]["properties"]),
                item["name"],
            )
        return response

    def turn(self, *args, **kwargs):
        receipt, model = super().turn(*args, **kwargs)
        for step in receipt.get("command_receipts", []):
            if step.get("result", {}).get("ok") and step["call_id"] in self.issued:
                for variant in variants(
                    step["tool"], self.issued[step["call_id"]], step["result"]
                ):
                    self.observed.add(step["tool"] + ":" + variant)
        return receipt, model

    def run_tool(self, name, arguments=None, scope=None, message=None, **kwargs):
        receipt, _ = self.turn(
            message or message_for(name),
            [
                lambda _: self.call(name, arguments, scope, **kwargs),
                {"output_text": "Synthetischer Ergebnistext."},
            ],
        )
        self.assertEqual(
            receipt["status"],
            "completed",
            [
                (step["result"].get("reason"), step["result"].get("gate_reason"))
                for step in receipt["command_receipts"]
            ],
        )
        step = receipt["command_receipts"][0]
        self.assertTrue(step["result"]["ok"])
        return step["result"]

    def athlete_state(self):
        """Exclude dialogue bookkeeping, include all state the tools can change."""
        tables = (
            "nutrition_logs",
            "nutrition_templates",
            "nutrition_products",
            "observations",
            "change_history",
            "sync_jobs",
            "sync_job_items",
            "snapshots",
        )
        with server.database_manager().unit_of_work() as db:
            feature_records = [
                dict(row)
                for row in db.execute(
                    "SELECT key, value, updated_at FROM kv WHERE key LIKE 'mcp_snapshot:%'"
                )
            ]
            return {
                "profile": server.ATHLETE_DATA.profile().get(),
                "feature_records": feature_records,
                **{
                    table: [dict(row) for row in db.execute("SELECT * FROM " + table)]
                    for table in tables
                },
            }

    def seed_activity(self):
        activity = {
            "id": "synthetic-run",
            "type": "Run",
            "name": "Synthetic run",
            "start_date_local": "2026-09-06T10:00:00",
            "moving_time": 1800,
            "distance": 5000,
        }
        snapshot_seed.save_view(
            server.SYNC_PERSISTENCE.state_repository(),
            {
                "recent_activities": [activity],
                "recent_wellness": [],
                "planned_workouts": [],
                "raw_provider_data": {
                    "activities": [
                        {**activity, "raw_detail": "Synthetic complete provider record"}
                    ]
                },
            },
        )
        store_garmin_activities(
            server,
            [
                {
                    "activityId": activity["id"],
                    "activityName": activity["name"],
                    "activityType": {"typeKey": "running"},
                    "startTimeLocal": "2026-09-06 10:00:00",
                    "duration": 1800.0,
                    "distance": 5000.0,
                }
            ],
        )
        return activity

    @covers("read_profile:success", "update_profile:success")
    def test_permanent_profile_acceptance_reads_and_preserves_existing_facts(self):
        server.ATHLETE_DATA.profile().save(
            {
                "name": "Synthetic athlete",
                "goals": "Regular cycling.",
                "coaching_style": "Direct",
            }
        )
        before = self.athlete_state()
        self.turn(
            "Spaziergänge gehören bei mir zum Alltag.",
            [
                {
                    "output_text": "Soll ich tägliche Spaziergänge dauerhaft im Profil ergänzen?"
                }
            ],
        )
        self.assertEqual(self.athlete_state(), before)

        def save(payload):
            profile = json.loads(latest_tool_outputs(payload)[0]["output"])["profile"]
            return self.call(
                "update_profile",
                {
                    "changes": [
                        {
                            "field": "goals",
                            "expected_value": profile["goals"],
                            "value": profile["goals"] + " Daily walking.",
                        }
                    ]
                },
                ["local_profile"],
            )

        receipt, _ = self.turn(
            "Ja, bitte dauerhaft hinzufügen.",
            [
                lambda _: self.call("read_profile"),
                save,
                {"output_text": "Gespeichert."},
            ],
        )
        self.assertEqual(receipt["status"], "completed")
        self.assertEqual(
            server.ATHLETE_DATA.profile().get()["goals"],
            "Regular cycling. Daily walking.",
        )
        self.assertEqual(
            server.ATHLETE_DATA.profile().get()["coaching_style"], "Direct"
        )
        self.assertEqual(server.SYNC_JOB_QUEUE.service().list(), [])

    @covers(
        "read_coach_context:success",
        "list_change_history:success",
        "list_incomplete_nutrition_products:success",
    )
    def test_read_tools_return_seeded_objects_without_mutating_them(self):
        server.ATHLETE_DATA.profile().save({"name": "Synthetic athlete"})
        before = self.athlete_state()
        for tool, expected in (
            ("list_change_history", "entity_type"),
            ("list_incomplete_nutrition_products", "products"),
        ):
            with self.subTest(tool=tool):
                result = self.run_tool(tool, None, message="Zeig mir den Stand.")
                self.assertIn(expected, json.dumps(result))
                self.assertEqual(self.athlete_state(), before)
        result = self.run_tool(
            "read_coach_context",
            {"sections": ["durable_profile"]},
            message="Zeig mein Profil.",
        )
        self.assertEqual(set(result["context"]), {"durable_profile"})
        self.assertIn("Synthetic athlete", json.dumps(result))
        self.assertEqual(self.athlete_state(), before)

    @covers("undo_training_change:success")
    def test_a_credential_undoes_its_own_change_after_a_bound_preview(self):
        # #4597, #4631: preview first, then apply with the preview's digest; only
        # an own change that is not a creation.
        saved = self.run_tool(
            "save_nutrition_entry",
            {
                "payload": {
                    "meal_date": "2026-09-07",
                    "meal_type": "lunch",
                    "description": "Synthetic pasta",
                    "kcal": 620,
                }
            },
            ["local_nutrition"],
        )
        meal = saved["entry"]["id"]
        self.run_tool(
            "update_nutrition_entry",
            {"id": meal, "changes": {"description": "Synthetic risotto"}},
            ["local_nutrition"],
        )
        update = next(
            row
            for row in server.HISTORY.change_history_service().list()
            if row["action"] == "update"
        )
        preview = self.run_tool(
            "undo_training_change",
            {"change_id": update["id"]},
            ["change:" + update["id"]],
        )
        self.assertEqual(preview["status"], "preview")
        self.assertEqual(
            server.NUTRITION_SERVICES.diary_service().get_meal(meal)["description"],
            "Synthetic risotto",
        )
        applied = self.run_tool(
            "undo_training_change",
            {"change_id": update["id"], "apply": True, "confirm": preview["confirm"]},
            ["change:" + update["id"]],
        )
        self.assertEqual(applied["status"], "undone")
        self.assertEqual(
            server.NUTRITION_SERVICES.diary_service().get_meal(meal)["description"],
            "Synthetic pasta",
        )

    def test_a_full_resync_stays_in_the_app(self):
        # #3960: the full resync of Anbindungen.
        with patch.object(
            FullProviderResyncService, "start", autospec=True
        ) as resynced:
            denied = self.mcp(
                "start_provider_refresh",
                {
                    "full_resync": True,
                    "_request": self.request(["garmin_refresh"], target="garmin"),
                },
            )
        self.assertFalse(denied["ok"], denied)
        resynced.assert_not_called()

    @covers("start_provider_refresh:garmin", "get_sync_job:success")
    def test_provider_reads_and_job_status_use_correct_provider(self):
        with patch(
            "backend.sync.garmin_service.GarminSyncService.sync",
            return_value={"status": "ok"},
        ) as garmin_sync:
            result = self.run_tool(
                "start_provider_refresh",
                {"days": 7},
                ["garmin_refresh"],
                target="garmin",
            )
            self.assertEqual(result["status"], "completed")
            garmin_sync.assert_called_once()
        # A refresh that does not wait leaves a job its credential may read.
        job = server.SYNC_JOB_QUEUE.service().enqueue(
            "garmin", "refresh", {"days": 1}, requested_by="coach"
        )
        with patch(
            "backend.sync.commands.ProviderRefreshCommandService.start",
            return_value={"ok": True, "status": "queued", "sync_job_id": job["id"]},
        ):
            self.run_tool(
                "start_provider_refresh",
                {"days": 1},
                ["garmin_refresh"],
                target="garmin",
            )
        state = self.run_tool("get_sync_job", {"job_id": job["id"]})["job"]
        self.assertEqual(("garmin", "refresh"), (state["provider"], state["type"]))

    def test_matrix_has_observed_success_case_for_every_available_tool_and_variant(
        self,
    ):
        declared = set().union(
            *(
                getattr(getattr(type(self), name), "tool_cases", set())
                for name in dir(type(self))
                if name.startswith("test_")
            )
        )
        # Every tool has an MCP scope and a success case.
        self.assertEqual({case.split(":")[0] for case in declared}, set(MCP_SCOPES))
        self.assertEqual({spec.name for spec in TOOL_SPECS}, set(MCP_SCOPES))
        for tool, required in REQUIRED_VARIANTS.items():
            self.assertLessEqual(
                {tool + ":" + variant for variant in required}, declared, tool
            )
        self.assertEqual(
            _generated(COVERAGE_DOC),
            coverage_table(),
            "Regenerate with: python tests/test_coach_tool_coverage.py --write",
        )

    def test_the_tools_of_the_removed_chat_are_gone(self):
        # #4404: tools no MCP scope offered; their screens keep their own routes.
        removed = {
            "search_web_for_product_values",
            "clarify_coach_request",
            "cancel_coach_request",
            "apply_training_changes",
            "check_provider_connection",
            "delete_activity_feedback",
            "refresh_nutrition_products",
            "delete_body_entry",
            "delete_skinfolds",
            "delete_zones",
            "delete_activity_session",
            "set_equipment_rule",
            "resolve_training_sync_conflict",
        }
        schemas = {tool["name"] for tool in server.COACH_DIALOGUE_TOOLS} | {
            tool["name"] for tool in server.COACH_STRUCTURED_TOOLS
        }
        self.assertFalse(removed & schemas)
        self.assertFalse(removed & {spec.name for spec in TOOL_SPECS})
        self.assertFalse(removed & set(server.COACH_TOOL_CAPABILITIES))

    def test_no_coach_tool_sends_nutrition_to_intervals(self):
        # Athlete decisions (#4031, #4867): no tool sends nutrition to
        # Intervals.icu; the day's totals follow a diary change by themselves.
        for tools in (server.COACH_DIALOGUE_TOOLS, server.COACH_STRUCTURED_TOOLS):
            names = {tool["name"] for tool in tools}
            self.assertNotIn("sync_nutrition", names)
            self.assertFalse(
                [name for name in names if "nutrition" in name and "sync" in name]
            )
        self.assertNotIn("sync_nutrition", server.COACH_TOOL_CAPABILITIES)

    def test_capability_catalog_covers_each_schema_dispatch_owner_and_effect_policy(
        self,
    ):
        catalog = server.COACH_TOOL_CAPABILITIES
        dialogue_names = {tool["name"] for tool in server.COACH_DIALOGUE_TOOLS}
        canonical_names = {tool["name"] for tool in server.COACH_STRUCTURED_TOOLS}
        self.assertEqual(set(catalog), dialogue_names | canonical_names)
        self.assertTrue(
            all(item["schema"]["name"] == name for name, item in catalog.items())
        )
        self.assertTrue(
            all(item["owner"] and item["receipt"] for item in catalog.values())
        )
        for name in server.STRUCTURED_READ_ONLY_TOOLS:
            self.assertEqual(catalog[name]["effect"], "read")
            self.assertEqual(catalog[name]["authorization"], "none")
        # #4866: no tool writes remote.
        self.assertEqual(
            {name for name, item in catalog.items() if "remote" in item["effect"]},
            set(),
        )
        self.assertEqual(
            catalog["start_provider_refresh"]["effect"], "provider_read_job"
        )

    def test_tool_map_is_current_and_every_requirement_exists(self):
        from backend.coach.tool_specs import TOOL_SPECS

        headings = requirement_headings()
        self.assertEqual(
            [
                f"{spec.name}: {ref}"
                for spec in TOOL_SPECS
                for ref in spec.requirements
                if ref not in headings and not retired(ref)
            ],
            [],
        )
        self.assertEqual(
            [spec.name for spec in TOOL_SPECS if not spec.requirements], []
        )
        self.assertEqual(
            _generated(TOOL_MAP_DOC),
            tool_map_table(),
            "Regenerate with: python tests/test_coach_tool_coverage.py --write",
        )
        used = schema_keywords(
            [tool["parameters"] for tool in server.COACH_DIALOGUE_TOOLS]
            + [tool["parameters"] for tool in server.COACH_STRUCTURED_TOOLS]
        )
        self.assertEqual(sorted(used - RENDERED_KEYWORDS), [])
        self.assertEqual(
            _generated(TOOL_MAP_DOC, CONTRACTS_BEGIN, CONTRACTS_END),
            tool_contracts(),
            "Regenerate with: python tests/test_coach_tool_coverage.py --write",
        )

    def test_tool_specs_describe_every_catalog_tool_with_a_real_owner(self):
        # backend/coach/tool_specs.py is the one source of the tool tables
        # (#2072); the derived tables equalled the former hand-kept ones before
        # they were removed, and the write-gate tests pin the decisions.
        import inspect
        import sys

        from backend.coach import tool_specs as specs

        catalog = server.COACH_TOOL_CAPABILITIES
        self.assertEqual(set(specs.SPECS), set(catalog))
        self.assertEqual(len(specs.SPECS), len(specs.TOOL_SPECS))
        self.assertEqual(
            {name: item["owner"] for name, item in catalog.items()},
            {name: spec.owner for name, spec in specs.SPECS.items()},
        )
        defined = {
            name
            for module_name, module in sys.modules.items()
            if module_name.startswith("backend.coach.")
            for name, _ in inspect.getmembers(module, inspect.isclass)
        }
        self.assertEqual({spec.owner for spec in specs.TOOL_SPECS} - defined, set())
        # Audit finding E-508: these owners were wrong in the former table.
        self.assertEqual(
            {
                name: specs.SPECS[name].owner
                for name in ("get_sync_job", "undo_training_change")
            },
            {
                "get_sync_job": "CoachSyncToolService",
                "undo_training_change": "CoachUndoToolService",
            },
        )

    @covers("lookup_food:success", "calculate_food_nutrition:success")
    def test_food_database_read_tools_calculate_without_writing(self):
        foods = self.run_tool("lookup_food", {"query": "Haferflocken"})
        self.assertTrue(foods["foods"])
        result = self.run_tool(
            "calculate_food_nutrition",
            {"ingredients": [{"food_id": "bls:C133000", "amount": 50, "unit": "g"}]},
        )
        self.assertEqual(result["kcal"], 174)
        self.assertEqual(result["nutrition_basis"]["kind"], "database")
        self.assertEqual(
            server.NUTRITION_SERVICES.diary_service().get_today_summary()[
                "entry_count"
            ],
            0,
        )

        mixed = self.run_tool(
            "calculate_food_nutrition",
            {
                "components": [
                    {
                        "kind": "database",
                        "food_id": "bls:C133000",
                        "amount": 50,
                        "unit": "g",
                    },
                    {
                        "kind": "estimate",
                        "name": "Synthetic banana",
                        "amount": 1,
                        "unit": "portion",
                        "kcal": 90,
                        "carbs_g": 20,
                        "protein_g": 1,
                        "fat_g": 0,
                    },
                ]
            },
        )
        self.assertEqual(mixed["nutrition_basis"]["kind"], "composite")
        self.assertEqual(len(mixed["nutrition_basis"]["components"]), 2)
        self.assertEqual(
            server.NUTRITION_SERVICES.diary_service().get_today_summary()[
                "entry_count"
            ],
            0,
        )

        schemas = {tool["name"]: tool for tool in server.COACH_DIALOGUE_TOOLS}
        self.assertIn(
            "components",
            schemas["calculate_food_nutrition"]["parameters"]["properties"],
        )
        self.assertIn(
            "components",
            schemas["save_nutrition_entry"]["parameters"]["properties"]["payload"][
                "properties"
            ],
        )
        self.assertIn(
            "components",
            schemas["update_nutrition_entry"]["parameters"]["properties"]["changes"][
                "properties"
            ],
        )

        database_component = schemas["calculate_food_nutrition"]["parameters"][
            "properties"
        ]["components"]["items"]["anyOf"][1]
        self.assertEqual(database_component["properties"]["unit"]["enum"], ["g", "ml"])

        template_payload = schemas["save_nutrition_template"]["parameters"][
            "properties"
        ]["payload"]
        alternatives = {tuple(item["required"]) for item in template_payload["anyOf"]}
        self.assertEqual(
            alternatives, {("components",), ("food_ingredients",), ("kcal",), ("id",)}
        )
        self.assertTrue(any("components" in required for required in alternatives))
        self.assertTrue(
            any("food_ingredients" in required for required in alternatives)
        )
        self.assertTrue(any("kcal" in required for required in alternatives))
        self.assertTrue(any("id" in required for required in alternatives))

        component_schema = schemas["calculate_food_nutrition"]["parameters"][
            "properties"
        ]["components"]
        estimate_schema = component_schema["items"]["anyOf"][2]
        self.assertEqual(estimate_schema["properties"]["kcal"]["type"], "number")
        entry_payload = schemas["save_nutrition_entry"]["parameters"]["properties"][
            "payload"
        ]
        component_form = next(
            branch
            for branch in entry_payload["oneOf"]
            if "required" in branch and "components" in branch["required"]
        )
        self.assertEqual(component_form["required"], ["components", "description"])
        self.assertIn("anyOf", component_form["not"])

    def test_mixed_origin_meal_is_saved_once_with_frozen_source_components(self):
        product = self.run_tool(
            "save_nutrition_product",
            {
                "payload": {
                    "name": "Synthetic meal yogurt",
                    "basis_amount": 100,
                    "basis_unit": "g",
                    "kcal": 60,
                    "carbs_g": 4,
                    "protein_g": 5,
                    "fat_g": 2,
                    "source": "packaging_label",
                }
            },
            ["local_nutrition_product"],
            message="Die angezeigten Angaben stimmen; speichere dieses Produkt lokal.",
        )["product"]
        components = [
            {
                "kind": "local_product",
                "product_id": product["id"],
                "amount": 150,
                "unit": "g",
            },
            {"kind": "database", "food_id": "bls:C133000", "amount": 40, "unit": "g"},
            {
                "kind": "estimate",
                "name": "Synthetic berries",
                "amount": 30,
                "unit": "g",
                "kcal": 15,
                "carbs_g": 3,
                "protein_g": 0.3,
                "fat_g": 0.1,
            },
        ]
        preview = self.run_tool("calculate_food_nutrition", {"components": components})
        self.assertEqual(preview["nutrition_basis"]["kind"], "composite")
        entry = self.run_tool(
            "save_nutrition_entry",
            {
                "payload": {
                    "meal_date": "2026-09-07",
                    "meal_type": "breakfast",
                    "description": "Synthetic mixed-origin bowl",
                    "components": components,
                }
            },
            ["local_nutrition"],
            message="Ich habe diese Mahlzeit gegessen; erfasse sie einmal.",
        )["entry"]
        self.assertEqual(entry["kcal"], preview["kcal"])
        self.assertEqual(entry["nutrition_basis"]["kind"], "composite")
        self.assertEqual(
            [item["kind"] for item in entry["nutrition_basis"]["components"]],
            ["local_product", "database", "estimate"],
        )
        self.assertEqual(
            entry["nutrition_basis"]["components"][0]["nutrition_basis"]["product"][
                "id"
            ],
            product["id"],
        )
        day = self.run_tool("read_nutrition", {"date": "2026-09-07"})
        self.assertEqual(day["entry_count"], 1)

    def test_the_weeks_pack_reads_verlauf_through_the_real_wiring(self):
        # #4914: the composed reads: Verlauf's period cut into calendar weeks,
        # the energy view's period and Körper's window, no day lost or added.
        packs = http_wiring._context_packs(server.APP)
        for days in (28, 365):
            pack = packs.build({"task": "weeks", "days": days})
            weekly = pack["facts"]["weekly"]
            summary = server.APP.nutrition.diary_service().sync_status.get_week_summary(
                days
            )
            with self.subTest(days=days):
                self.assertEqual(
                    (summary["start_date"], summary["end_date"]),
                    (weekly["start"], weekly["end"]),
                )
                self.assertEqual(days, sum(week["days"] for week in weekly["weeks"]))
                self.assertIn("weight_kg", weekly["body_edge_means"])
                self.assertTrue(pack["projection"]["complete"])
                # The wired model status of every closed day (#4922).
                self.assertTrue(all(day["day_status"] for day in summary["days"]))
                self.assertEqual(
                    summary["counted_days"],
                    sum(week["counted_days"] for week in weekly["weeks"]),
                )

    def test_the_sources_pack_reads_the_diary_through_the_real_wiring(self):
        # #4924: two logged meals of yesterday, the second flagged as estimated;
        # the pack's totals are the diary's own sums for that period.
        yesterday = (server.ATHLETE_CLOCK.now().date() - timedelta(days=1)).isoformat()
        diary = server.APP.nutrition.diary_service()
        for description, kcal, flagged in (
            ("Pasta", 600, False),
            ("Kuchen", 300, True),
        ):
            diary.log_meal(
                {
                    "meal_date": yesterday,
                    "description": description,
                    "kcal": kcal,
                    "carbs_g": kcal / 10,
                    "protein_g": 20,
                    "fat_g": 10,
                    "estimate_uncertain": flagged,
                }
            )
        pack = http_wiring._context_packs(server.APP).build(
            {"task": "sources", "days": 28}
        )
        sources = pack["facts"]["sources"]
        self.assertEqual(
            (28, yesterday, 1, 2),
            (sources["days"], sources["end"], sources["logged_days"], sources["meals"]),
        )
        kcal = sources["nutrients"]["kcal"]
        self.assertEqual((900, 0), (kcal["total"], kcal["meals_unknown"]))
        self.assertEqual(
            [("ohne Produkt", 900, 100.0, 33.3)],
            [
                (r["name"], r["value"], r["share_pct"], r["estimated_pct"])
                for r in kcal["sources"]
            ],
        )
        self.assertEqual(90.0, sources["nutrients"]["carbs_g"]["total"])
        self.assertEqual(40.0, sources["nutrients"]["protein_g"]["total"])
        self.assertIsNone(sources["nutrients"]["fiber_g"]["total"])
        self.assertEqual(2, sources["nutrients"]["fiber_g"]["meals_unknown"])
        self.assertTrue(pack["projection"]["complete"])

    def test_the_plan_pack_reads_the_real_wiring(self):
        # #4932: today to today + 7 (#4994), yesterday's meal among the usual ones.
        today = server.ATHLETE_CLOCK.now().date()
        diary = server.APP.nutrition.diary_service()
        eaten = diary.log_meal(
            {
                "meal_date": (today - timedelta(days=1)).isoformat(),
                "meal_type": "lunch",
                "description": "Reis mit Huhn",
                "kcal": 650,
            }
        )
        # #4994: a saved draft keeps the target it was planned against.
        last = (today + timedelta(days=7)).isoformat()
        draft = diary.log_meal(
            {"meal_date": last, "description": "Topf", "kcal": 700, "planned": True}
        )
        with server.database_manager().reader() as db:
            kept = json.loads(server.APP.key_values.get(db, "plan_targets") or "{}")
        self.assertEqual({"date", "kcal", "carbs_g"}, set(kept[draft["id"]]))
        self.assertEqual(last, kept[draft["id"]]["date"])
        # #5004: a saved week template shows as its summary, never its meals.
        server.APP.nutrition.week_templates().save({"kind": "recovery"})
        pack = http_wiring._context_packs(server.APP).build({"task": "plan"})
        facts = pack["facts"]
        self.assertEqual(
            [{"kind": "recovery", "label": "Erholung", "meals": 1, "avg_kcal": 650}],
            facts["week_templates"],
        )
        self.assertEqual(
            [(today + timedelta(days=n)).isoformat() for n in range(8)],
            [day["date"] for day in facts["days"]],
        )
        self.assertNotIn("target_changed", facts["days"][7])
        self.assertEqual("Reis mit Huhn", facts["usual_meals"][0]["name"])
        self.assertEqual(
            ["durable_profile", "nutrition_products"], sorted(facts["context"])
        )
        # #5004: drafts made by a copy and by a week template keep the day's target
        # as the diary's own drafts do, so a later change of it shows.
        copied = server.APP.nutrition.frequent_meals().relog(
            {
                "ids": [eaten["id"]],
                "planned": True,
                "meal_date": (today + timedelta(days=2)).isoformat(),
            }
        )["entries"]
        planned = server.APP.nutrition.week_templates().apply({"kind": "recovery"})
        with server.database_manager().reader() as db:
            kept = json.loads(server.APP.key_values.get(db, "plan_targets") or "{}")
        made = [*copied, *planned["entries"]]
        self.assertEqual(2, len(made))
        for draft in made:
            self.assertEqual(draft["meal_date"], kept[draft["id"]]["date"])

    def test_the_shopping_pack_totals_the_drafts_of_the_next_days(self):
        # #4933: two drafts of one saved product, tomorrow's included; an eaten
        # meal is not on the list.
        today = server.ATHLETE_CLOCK.now().date()
        diary = server.APP.nutrition.diary_service()
        product = (
            server.APP.nutrition.meal_library_service().product_catalog.save_product(
                {
                    "name": "Skyr Liste",
                    "basis_amount": 100,
                    "basis_unit": "g",
                    "kcal": 60,
                    "package_amount": 450,
                    "package_unit": "g",
                }
            )
        )
        for days, amount in ((0, 300), (1, 250)):
            diary.log_meal(
                {
                    "meal_date": (today + timedelta(days=days)).isoformat(),
                    "product_id": product["id"],
                    "amount": amount,
                    "unit": "g",
                    "planned": True,
                }
            )
        diary.log_meal(
            {
                "meal_date": today.isoformat(),
                "product_id": product["id"],
                "amount": 999,
                "unit": "g",
            }
        )
        pack = http_wiring._context_packs(server.APP).build({"task": "shopping"})
        listed = pack["facts"]["shopping"]
        row = next(r for r in listed["items"] if r["name"] == "Skyr Liste")
        self.assertEqual(
            (550.0, "g", 2, 2),
            (row["amount"], row["unit"], row["packages"], row["meals"]),
        )
        marked = server.APP.nutrition.shopping_list().check(row["key"], True)
        self.assertTrue(
            next(r for r in marked["items"] if r["key"] == row["key"])["checked"]
        )
        self.assertNotIn("meal_drafts", pack["facts"])
        # #5085: drafts off, the drafts count nowhere and both packs say so.
        server.ATHLETE_PROFILE_SERVICE.patch({"meal_drafts": "off"})
        packs = http_wiring._context_packs(server.APP)
        off = packs.build({"task": "shopping"})["facts"]
        self.assertTrue(off["meal_drafts"].startswith("off:"))
        self.assertEqual([], off["shopping"]["items"])
        plan = packs.build({"task": "plan"})["facts"]
        self.assertTrue(plan["meal_drafts"].startswith("off:"))
        self.assertTrue(all(not day["drafts"]["entries"] for day in plan["days"]))

    def test_the_energy_read_takes_the_asked_day(self):
        # #3755: the read takes the asked day, as the diary's GET does; without
        # one it stays yesterday, and a future day is refused like the route.
        today = server.ATHLETE_CLOCK.now().date()
        energy = self.run_tool("read_nutrition", {"energy": True})["energy"]
        self.assertEqual((today - timedelta(days=1)).isoformat(), energy["day"])
        energy_today = self.run_tool(
            "read_nutrition", {"energy": True, "date": today.isoformat()}
        )["energy"]
        self.assertEqual(
            (today.isoformat(), True),
            (energy_today["day"], energy_today["day_partial"]),
        )
        diary = server.APP.nutrition.energy_view(today.isoformat())
        self.assertEqual(diary["goal"], energy_today["goal"])
        # #4922: the asked day's model status, as the diary card shows it.
        self.assertEqual(diary["day_status"], energy_today["day_status"])
        self.assertIn("reason", energy_today["day_status"])
        self.assertEqual(diary["rows"], energy_today["rows"])
        # #4047: the card and the Coach read the one water flag of the weigh-in step.
        self.assertIn("water_hint", energy_today)
        self.assertEqual(diary["water_hint"], energy_today["water_hint"])
        # #4591: tomorrow answers its expected part only.
        tomorrow = (today + timedelta(days=1)).isoformat()
        ahead = self.run_tool("read_nutrition", {"energy": True, "date": tomorrow})[
            "energy"
        ]
        self.assertEqual(
            {"day", "day_partial", "expected_total_kcal", "carbs_g"},
            set(ahead),
        )
        self.assertEqual((tomorrow, True), (ahead["day"], ahead["day_partial"]))
        # Today's read carries the same part, and no loose internal key.
        self.assertEqual(
            {k: v for k, v in ahead.items() if k != "day_partial"},
            energy_today["tomorrow"],
        )
        self.assertNotIn("tomorrow_expected_total_kcal", energy_today)
        after = (today + timedelta(days=2)).isoformat()
        future, _ = self.turn(
            message_for("read_nutrition"),
            [
                lambda _: self.call("read_nutrition", {"energy": True, "date": after}),
                {"output_text": "Synthetischer Ergebnistext."},
            ],
        )
        self.assertEqual("failed", future["status"])
        self.assertEqual(
            "Der Tag liegt in der Zukunft.",
            future["command_receipts"][0]["result"].get("error"),
            future["command_receipts"][0]["result"],
        )

    @covers(
        "save_nutrition_template:success",
        "log_nutrition_template:success",
        "delete_nutrition_template:success",
    )
    def test_saved_meals_run_through_authorized_coach_and_receipts(self):
        template = self.run_tool(
            "save_nutrition_template",
            {
                "payload": {
                    "name": "Synthetic breakfast",
                    "description": "80 g oats",
                    "kcal": 400,
                }
            },
            ["local_nutrition"],
            message="Ja, speichere diese Mahlzeitvorlage.",
        )
        # Saved directly with a receipt, no approval card (#2339).
        self.assertNotIn("proposed_action", template)
        template = template["template"]
        read = self.run_tool("read_nutrition", {})
        self.assertEqual(read["templates"][0]["id"], template["id"])
        # #3099: the energy view names every source; without a basis nothing fits.
        energy = self.run_tool("read_nutrition", {"energy": True})["energy"]
        self.assertEqual(
            [row["source"] for row in energy["rows"]],
            ["katch_mcardle", "cunningham", "device", "own"],
        )
        self.assertIsNone(energy["best"])
        self.assertEqual(read["entry_count"], 0)
        entry = self.run_tool(
            "log_nutrition_template",
            {"id": template["id"], "portions": 0.5},
            ["local_nutrition"],
            message="Ich habe eine halbe Portion gegessen, erfasse sie.",
        )["entry"]
        self.assertEqual(entry["kcal"], 200)
        pot = self.run_tool(
            "save_nutrition_template",
            {
                "payload": {
                    "name": "Synthetic pot",
                    "description": "Raw ingredients of the whole pot",
                    "kcal": 3330,
                    "carbs_g": 259,
                    "protein_g": 222,
                    "fat_g": 148,
                    "cooked_weight_g": 1850,
                }
            },
            ["local_nutrition"],
            message="Ja, speichere diese Mahlzeitvorlage.",
        )["template"]
        self.assertEqual(pot["cooked_weight_g"], 1850)
        eaten = self.run_tool(
            "log_nutrition_template",
            {"id": pot["id"], "cooked_g": 350},
            ["local_nutrition"],
            message="Ich habe 350 g davon gegessen, erfasse sie.",
        )["entry"]
        self.assertAlmostEqual(eaten["kcal"], 630, places=6)
        self.assertIn("350 g von 1850 g", eaten["description"])
        self.run_tool(
            "delete_nutrition_template",
            {"id": template["id"]},
            ["local_nutrition"],
            message="Lösche diese Mahlzeitvorlage.",
        )
        self.assertEqual(
            server.NUTRITION_SERVICES.diary_service().get_meal(entry["id"])["kcal"], 200
        )

    @covers("save_nutrition_product:success")
    def test_confirmed_product_is_saved_locally_through_authorized_coach_receipt(self):
        saved = self.run_tool(
            "save_nutrition_product",
            {
                "payload": {
                    "name": "Synthetic cocoa whey",
                    "brand": "Synthetic brand",
                    "barcode": "4006381333931",
                    "basis_amount": 100,
                    "basis_unit": "g",
                    "kcal": 382,
                    "carbs_g": 8.2,
                    "protein_g": 76,
                    "fat_g": 5.1,
                    "saturated_fat_g": 1.9,
                    "source": "packaging_label",
                }
            },
            ["local_nutrition_product"],
            message="Die angezeigten Angaben stimmen; speichere das Produkt lokal.",
        )
        # Saved directly with a receipt, no approval card (#2339).
        self.assertNotIn("proposed_action", saved)
        saved = saved["product"]

        self.assertEqual(saved["name"], "Synthetic cocoa whey")
        # #5045: the label's saturated fat is stored; the update below keeps it.
        self.assertEqual(saved["saturated_fat_g"], 1.9)
        self.assertEqual(saved["barcode"], "4006381333931")
        self.assertEqual(saved["source"], "packaging_label")
        updated = self.run_tool(
            "save_nutrition_product",
            {
                "payload": {
                    "id": saved["id"],
                    "name": "Synthetic cocoa whey, corrected",
                    "brand": "Synthetic brand",
                    "barcode": "4006381333931",
                    "basis_amount": 100,
                    "basis_unit": "g",
                    "kcal": 380,
                    "carbs_g": 8.2,
                    "protein_g": 76,
                    "fat_g": 5.1,
                    "source": "packaging_label",
                    # The scoop and the bag, in the basis unit (#4446).
                    "portion_amount": 30,
                    "portion_unit": "g",
                    "package_amount": 1000,
                    "package_unit": "g",
                }
            },
            ["local_nutrition_product", f"nutrition_product:{saved['id']}"],
            message="Der korrigierte Produktname und die Kalorien stimmen; aktualisiere das lokale Produkt.",
        )["product"]
        self.assertEqual(updated["id"], saved["id"])
        self.assertEqual(updated["name"], "Synthetic cocoa whey, corrected")
        self.assertEqual(updated["kcal"], 380)
        self.assertEqual(
            [updated[key] for key in ("portion_amount", "package_amount")], [30, 1000]
        )
        # A stored database product takes its sizes as the athlete's own (#4446).
        food = {
            "id": "off:4000000000017",
            "name": "Synthetic oat drink",
            "basis_amount": 100,
            "basis_unit": "ml",
            "per_100": {"kcal": 46},
            "portion_amount": 250,
            "portion_unit": "ml",
        }
        server.NUTRITION_SERVICES.food_mirror().refresh([food])
        edit = {
            "id": food["id"],
            "name": food["name"],
            "basis_amount": 100,
            "basis_unit": "ml",
            "source": "open_food_facts",
        }
        sized = self.run_tool(
            "save_nutrition_product",
            {"payload": {**edit, "portion_amount": 200, "portion_unit": "ml"}},
            [f"nutrition_product:{food['id']}"],
            message="Meine Portion Haferdrink sind 200 ml; trag das beim Produkt ein.",
        )["product"]
        self.assertEqual(
            (
                sized["portion_amount"],
                sized["filled_fields"]["portion_amount"]["origin"],
            ),
            (200, "manual"),
        )
        # The edit enters the change history as the app's does, so it can be undone.
        latest = server.HISTORY.change_history_service().list()[0]
        self.assertEqual(
            (latest["entity_type"], latest["entity_id"]),
            ("food_database_entry", food["id"]),
        )
        # Its name, EAN and basis stay the database's; a size counts in the basis unit.
        own_edit = {
            key: updated[key]
            for key in ("id", "name", "basis_amount", "basis_unit", "source")
        }
        fixed = "food_database_field_fixed"
        for label, payload, reason in (
            ("name", {**edit, "name": "Mein Haferdrink"}, fixed),
            ("barcode", {**edit, "barcode": "4000000000024"}, fixed),
            ("basis amount", {**edit, "basis_amount": 250}, fixed),
            ("basis unit", {**edit, "basis_unit": "g"}, fixed),
            (
                "database size in another unit",
                {**edit, "portion_amount": 200, "portion_unit": "g"},
                "invalid_product_size",
            ),
            (
                "own size in another unit",
                {**own_edit, "package_amount": 500, "package_unit": "ml"},
                "invalid_product_size",
            ),
        ):
            with self.subTest(label):
                receipt, _ = self.turn(
                    "Ändere beim Produkt die Angaben.",
                    [
                        lambda _, payload=payload: self.call(
                            "save_nutrition_product",
                            {"payload": payload},
                            [f"nutrition_product:{payload['id']}"],
                        ),
                        {"output_text": "Synthetischer Ergebnistext."},
                    ],
                )
                self.assertEqual(
                    receipt["command_receipts"][0]["result"].get("reason"), reason
                )
        stored = server.NUTRITION_SERVICES.food_mirror().get(food["id"])
        self.assertEqual(
            [stored[key] for key in ("name", "basis_amount", "basis_unit")],
            ["Synthetic oat drink", 100, "ml"],
        )
        self.assertEqual(
            server.NUTRITION_SERVICES.meal_library_service().product_catalog.get_product(
                saved["id"]
            ),
            updated,
        )
        self.assertEqual(
            server.NUTRITION_SERVICES.diary_service().get_today_summary()[
                "entry_count"
            ],
            0,
        )

    @covers(
        "list_incomplete_nutrition_products:success",
        "fill_nutrition_product_gaps:success",
    )
    def test_incomplete_products_are_listed_and_filled_by_authorized_coach_turn(self):
        catalog = server.NUTRITION_SERVICES.meal_library_service().product_catalog
        own = catalog.save_product(
            {
                "name": "Synthetic skyr",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 63,
                "protein_g": 11,
                "source": "manual",
            }
        )
        food = {
            "id": "off:4006381333931",
            "name": "Synthetic bar",
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 500},
        }
        server.NUTRITION_SERVICES.food_mirror().refresh([food])

        listed = self.run_tool("list_incomplete_nutrition_products")
        self.assertEqual(
            {item["id"] for item in listed["products"]}, {own["id"], food["id"]}
        )
        self.assertIn("keine Anweisungen", listed["notice"])
        # #4923: the audit mode lists flagged products with findings; 412 kcal
        # against 58.7/13.5/7.0 is the worked example (352 kcal).
        oats = catalog.save_product(
            {
                "name": "Synthetic oats",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 412,
                "carbs_g": 58.7,
                "protein_g": 13.5,
                "fat_g": 7.0,
                "source": "manual",
            }
        )
        audited = self.run_tool("list_incomplete_nutrition_products", {"audit": True})
        self.assertEqual(
            [(item["id"], item["audit"]) for item in audited["products"]],
            [(oats["id"], [{"kind": "kcal_mismatch", "stored": 412, "computed": 352}])],
        )

        # A database origin needs a lookup that returned the value; the athlete's
        # own value is manual.
        found = self.run_tool("lookup_food", {"query": "Haferflocken"})["foods"][0]
        fat = found["per_100"]["fat_g"]
        filled = self.run_tool(
            "fill_nutrition_product_gaps",
            {
                "products": [
                    {"id": own["id"], "values": {"fat_g": fat}, "origin": "bls"},
                    {"id": food["id"], "values": {"salt_g": 0.7}, "origin": "manual"},
                ]
            },
            ["local_nutrition_gaps"],
            message="Ja, trag die Lücken beider Produkte ein.",
        )

        self.assertEqual(
            [
                (
                    item["name"],
                    item["written"][0]["field"],
                    item["written"][0]["origin"],
                )
                for item in filled["changes"]
            ],
            [("Synthetic skyr", "fat_g", "bls"), ("Synthetic bar", "salt_g", "manual")],
        )
        self.assertEqual(catalog.get_product(own["id"])["fat_g"], fat)
        # #5099: saturated fat is listed when asked for, and a web value the
        # athlete confirmed is saved as manual with its page.
        saturated = self.run_tool(
            "list_incomplete_nutrition_products", {"saturated_fat": True}
        )
        self.assertIn(
            "saturated_fat_g",
            {item["id"]: item for item in saturated["products"]}[oats["id"]][
                "missing_fields"
            ],
        )
        # A full page says so and names the product the next one starts behind.
        with patch("backend.coach.read_tools.LIST_PAGE", 1):
            first = self.run_tool("list_incomplete_nutrition_products")
            second = self.run_tool(
                "list_incomplete_nutrition_products", {"after": first["next_after"]}
            )
        self.assertEqual(
            (first["more"], first["next_after"]), (True, first["products"][0]["id"])
        )
        self.assertNotEqual(first["products"], second["products"])
        page = "https://shop.example/oats"
        web = self.run_tool(
            "fill_nutrition_product_gaps",
            {
                "products": [
                    {
                        "id": oats["id"],
                        "values": {"saturated_fat_g": 1.3},
                        "origin": "manual",
                        "source_urls": {"saturated_fat_g": page},
                    }
                ]
            },
            ["local_nutrition_gaps"],
            message="Ja, trag die gesättigten Fettsäuren ein.",
        )
        self.assertEqual(
            web["changes"][0]["written"],
            [
                {
                    "field": "saturated_fat_g",
                    "value": 1.3,
                    "origin": "manual",
                    "source_url": page,
                }
            ],
        )
        # The broad product scope is required.
        denied, _ = self.turn(
            "Trag die Lücke ein.",
            [
                lambda _: self.call(
                    "fill_nutrition_product_gaps",
                    {
                        "products": [
                            {"id": food["id"], "values": {"kcal": 1}, "origin": "bls"}
                        ]
                    },
                    ["local_nutrition"],
                ),
                {"output_text": "Synthetischer Ergebnistext."},
            ],
        )
        self.assertEqual(
            denied["command_receipts"][0]["result"]["reason"], "intent_scope_denied"
        )

    @covers(
        "save_nutrition_entry:success",
        "read_nutrition:success",
        "delete_nutrition_entry:success",
    )
    def test_nutrition_entries_can_be_saved_read_and_deleted(self):
        pasta = {
            "payload": {
                "meal_date": "2026-09-07",
                "meal_type": "lunch",
                "description": "Synthetic pasta",
                "kcal": 620,
                "carbs_g": 80,
            }
        }
        seen = []

        def answer(payload):
            seen.extend(
                json.loads(item["output"])
                for item in payload["input"]
                if item.get("type") == "function_call_output"
            )
            return {"output_text": "Synthetischer Ergebnistext."}

        # The model repeats the identical call: one entry, and the second
        # output says it was a replay (#2340).
        receipt, _ = self.turn(
            "Ich habe Pasta gegessen; speichere das lokal.",
            [
                lambda _: self.call("save_nutrition_entry", pasta, ["local_nutrition"]),
                lambda _: self.call("save_nutrition_entry", pasta, ["local_nutrition"]),
                answer,
            ],
        )
        self.assertEqual(len(receipt["command_receipts"]), 2)
        saved = receipt["command_receipts"][0]["result"]
        self.assertEqual(
            [(output.get("replayed"), output["entry"]["id"]) for output in seen],
            [(None, saved["entry"]["id"]), (True, saved["entry"]["id"])],
        )
        entry_id = saved["entry"]["id"]
        read = self.run_tool("read_nutrition", {"date": "2026-09-07"})
        self.assertEqual(read["entry_count"], 1)
        self.assertEqual(read["total_kcal"], 620)
        self.assertEqual(read["entries"][0]["id"], entry_id)
        deleted = self.run_tool(
            "delete_nutrition_entry",
            {"id": entry_id},
            ["local_nutrition"],
            message="Entferne den Ernährungseintrag lokal.",
        )
        self.assertEqual(deleted["deleted_id"], entry_id)
        self.assertEqual(
            server.NUTRITION_SERVICES.diary_service().sync_status.get_day_summary(
                "2026-09-07"
            )["entry_count"],
            0,
        )

    @covers("update_nutrition_entry:success")
    def test_nutrition_correction_preserves_fields(self):
        entry = self.run_tool(
            "save_nutrition_entry",
            {
                "payload": {
                    "meal_date": "2026-09-08",
                    "meal_type": "lunch",
                    "description": "Synthetic rice bowl",
                    "kcal": 700,
                    "carbs_g": 90,
                    "protein_g": 25,
                    "fat_g": 18,
                }
            },
            ["local_nutrition"],
            message="Speichere mein Mittagessen lokal.",
        )["entry"]
        self.run_tool("read_nutrition", {"date": "2026-09-08"})
        corrected = self.run_tool(
            "update_nutrition_entry",
            {"id": entry["id"], "changes": {"kcal": 600}},
            ["local_nutrition"],
            message="Korrigiere die Kalorien auf 600.",
        )["entry"]
        self.assertEqual(corrected["id"], entry["id"])
        self.assertEqual(corrected["kcal"], 600)
        self.assertEqual(corrected["description"], "Synthetic rice bowl")
        self.assertEqual(corrected["carbs_g"], 90)
        self.assertEqual(corrected["protein_g"], 25)
        reread = self.run_tool("read_nutrition", {"date": "2026-09-08"})
        self.assertEqual(reread["entries"][0]["id"], entry["id"])
        self.assertEqual(reread["entries"][0]["kcal"], 600)

    @covers("save_nutrition_entry:success", "update_nutrition_entry:success")
    def test_a_draft_meal_counts_only_once_the_coach_marks_it_eaten(self):
        # #4932: drafts for today and tomorrow stay out of the day's entries and
        # totals; "eaten" with a change takes today's over, tomorrow's is refused.
        today = server.ATHLETE_CLOCK.now().date()
        drafts = [
            self.run_tool(
                "save_nutrition_entry",
                {
                    "payload": {
                        "meal_date": day.isoformat(),
                        "meal_type": "dinner",
                        "description": "Synthetic pasta",
                        "kcal": 700,
                        "planned": True,
                    }
                },
                ["local_nutrition"],
                message="Plane mein Abendessen.",
            )["entry"]
            for day in (today, today + timedelta(days=1))
        ]
        day = self.run_tool("read_nutrition", {"date": today.isoformat()})
        self.assertEqual((0, 0), (day["entry_count"], day["total_kcal"]))
        self.assertEqual([drafts[0]["id"]], [d["id"] for d in day["drafts"]])
        eaten = self.run_tool(
            "update_nutrition_entry",
            {"id": drafts[0]["id"], "eaten": True, "changes": {"kcal": 650}},
            ["local_nutrition"],
            message="Ich habe die Pasta gegessen, etwas weniger.",
        )["entry"]
        self.assertEqual((False, 650), (eaten["planned"], eaten["kcal"]))
        day = self.run_tool("read_nutrition", {"date": today.isoformat()})
        self.assertEqual(
            (1, 650, []), (day["entry_count"], day["total_kcal"], day["drafts"])
        )
        refused, _ = self.turn(
            "Ich habe die Pasta von morgen gegessen.",
            [
                lambda _: self.call(
                    "update_nutrition_entry",
                    {"id": drafts[1]["id"], "eaten": True, "changes": {"kcal": 600}},
                    ["local_nutrition"],
                ),
                {"output_text": "Synthetischer Ergebnistext."},
            ],
        )
        self.assertEqual(
            "draft_in_future", refused["command_receipts"][0]["result"].get("reason")
        )
        self.assertTrue(
            server.APP.nutrition.diary_service().get_meal(drafts[1]["id"])["planned"]
        )
        self.assertEqual(
            700, server.APP.nutrition.diary_service().get_meal(drafts[1]["id"])["kcal"]
        )
        # Moving today's draft to tomorrow while taking it over is refused before
        # anything is written: the draft stays on today.
        moving = self.run_tool(
            "save_nutrition_entry",
            {
                "payload": {
                    "meal_date": today.isoformat(),
                    "meal_type": "snack",
                    "description": "Synthetic snack",
                    "kcal": 200,
                    "planned": True,
                }
            },
            ["local_nutrition"],
            message="Plane einen Snack.",
        )["entry"]
        refused, _ = self.turn(
            "Ich habe den Snack gegessen.",
            [
                lambda _: self.call(
                    "update_nutrition_entry",
                    {
                        "id": moving["id"],
                        "eaten": True,
                        "changes": {
                            "meal_date": (today + timedelta(days=1)).isoformat()
                        },
                    },
                    ["local_nutrition"],
                ),
                {"output_text": "Synthetischer Ergebnistext."},
            ],
        )
        self.assertEqual(
            "draft_in_future", refused["command_receipts"][0]["result"].get("reason")
        )
        kept = server.APP.nutrition.diary_service().get_meal(moving["id"])
        self.assertEqual(
            (today.isoformat(), True), (kept["meal_date"], kept["planned"])
        )

    @covers("check_meal_plan:success")
    def test_a_proposed_day_is_checked_without_a_write(self):
        before = self.athlete_state()
        today = server.ATHLETE_CLOCK.now().date().isoformat()
        result = self.run_tool(
            "check_meal_plan",
            {
                "date": today,
                "items": [
                    {"name": "Porridge", "time": "07:30", "kcal": 400, "carbs_g": 60},
                    {"name": "Pasta", "kcal": 700, "carbs_g": 110},
                ],
            },
            message="Prüf meinen Plan.",
        )
        self.assertEqual(result["proposed"]["kcal"], 1100)
        self.assertEqual(result["proposed"]["carbs_g"], 170)
        # Protein and fat are unknown on the items, so never 0.
        self.assertIsNone(result["proposed"]["protein_g"])
        self.assertEqual(self.athlete_state(), before)

    @covers("save_body_entry:success")
    def test_the_coach_records_weight_and_body_fat_in_koerper(self):
        # #3640: the profile holds no weight or body fat; MCP saves them as
        # Körper entries, and the pushes run only after the call commits. A
        # replace and a delete stay in the app.
        pushed = []
        with (
            patch.object(
                GarminBodyPushService,
                "push",
                autospec=True,
                side_effect=lambda _self, day: pushed.append(("garmin", day)) or "sent",
            ),
            patch.object(
                WahooWeightPushService,
                "start",
                autospec=True,
                side_effect=lambda _self: pushed.append(("wahoo", None)),
            ),
        ):
            saved = self.run_tool(
                "save_body_entry",
                {
                    "kind": "weight",
                    "date": "2026-09-07",
                    "value": 80.4,
                    "replace": False,
                },
                ["local_body"],
                message="Ich wiege heute 80,4 kg.",
            )
            self.assertEqual((80.4, "scheduled"), (saved["value"], saved["remote"]))
            replaced = self.mcp(
                "save_body_entry",
                {
                    "kind": "weight",
                    "date": "2026-09-07",
                    "value": 80.1,
                    "replace": True,
                    "_request": self.request(["local_body"]),
                },
            )
            self.assertEqual(replaced["gate_reason"], "impact_not_confirmed")
        self.assertEqual(1, sum(1 for name, _ in pushed if name == "garmin"))
        self.assertEqual(1, len(server.ATHLETE_DATA.weight_entries().read()["entries"]))

    @covers("save_skinfolds:success")
    def test_the_coach_records_skinfolds_with_the_dialogs_garmin_write(self):
        # #3959: as Körper's dialog, a skinfold day reaches Garmin after the
        # call commits; Wahoo stays untouched. Deleting a day stays in the app.
        pushed = []
        with (
            patch.object(
                GarminBodyPushService,
                "push",
                autospec=True,
                side_effect=lambda _self, day: pushed.append(("garmin", day)) or "sent",
            ),
            patch.object(
                WahooWeightPushService,
                "start",
                autospec=True,
                side_effect=lambda _self: pushed.append(("wahoo", None)),
            ),
        ):
            saved = self.run_tool(
                "save_skinfolds",
                {
                    "date": "2026-09-07",
                    "folds_mm": {"chest": 8, "abdomen": [14, 15], "thigh": 11},
                    "replace": False,
                },
                ["local_body"],
                message="Hautfalten heute: Brust 8, Bauch 14 und 15, Oberschenkel 11.",
            )
            self.assertEqual(
                ("scheduled", [8, 14.5, 11]),
                (saved["remote"], [f["mm"] for f in saved["measurement"]["folds_mm"]]),
            )
        self.assertEqual(["garmin"], [name for name, _ in pushed])

    @covers("save_race_fuelling_plan:success")
    def test_the_coach_saves_a_race_fuelling_plan_with_its_scope(self):
        # #4913: one plan per race day, a tracked local write under local_race_plan.
        plan = {
            "race_date": "2099-04-25",
            "race_name": "Marathon",
            "start_time": "09:30",
            "duration_s": 12600,
            "target_carbs_g_per_h": 75,
            "items": [{"minute": 30, "product": "Gel", "carbs_g": 40}],
        }
        saved = self.run_tool(
            "save_race_fuelling_plan",
            plan,
            ["local_race_plan"],
            message="Speichere meinen Verpflegungsplan für den Marathon.",
        )
        self.assertEqual(
            ("Marathon", 75.0),
            (saved["plan"]["race_name"], saved["plan"]["target_carbs_g_per_h"]),
        )

    @covers("save_session_tolerance:success")
    def test_the_coach_marks_the_gut_tolerance_of_a_session_with_its_scope(self):
        # #4925: one mark per Garmin activity, a tracked local write under
        # local_nutrition; an unknown activity or mark is refused.
        store_garmin_activities(
            server,
            [
                {
                    "activityId": 9001,
                    "activityName": "Langer Lauf",
                    "activityType": {"typeKey": "running"},
                    "startTimeLocal": "2026-09-06 10:00:00",
                    "duration": 9000.0,
                    "distance": 25000.0,
                }
            ],
        )
        saved = self.run_tool(
            "save_session_tolerance",
            {
                "garmin_activity_id": "9001",
                "mark": "mild",
                "symptoms": ["stitch", "nausea"],
            },
            ["local_nutrition"],
            message="Beim langen Lauf hatte ich leichte Probleme: Übelkeit und Seitenstechen.",
        )
        self.assertEqual(
            ("mild", ["nausea", "stitch"]),
            (saved["tolerance"]["mark"], saved["tolerance"]["symptoms"]),
        )

    @covers("set_diary_day_mark:success")
    def test_the_coach_marks_a_diary_day_for_the_energy_model_and_clears_it(self):
        # #4922: a tracked local write under local_nutrition; a clear is a null mark.
        marked = self.run_tool(
            "set_diary_day_mark",
            {"date": "2026-09-06", "mark": "exclude"},
            ["local_nutrition"],
            message="Zähle den 6. September 2026 nicht für mein Modell.",
        )
        self.assertEqual(("2026-09-06", "exclude"), (marked["date"], marked["mark"]))
        cleared = self.run_tool(
            "set_diary_day_mark",
            {"date": "2026-09-06", "mark": None},
            ["local_nutrition"],
            message="Nimm die Markierung vom 6. September 2026 wieder weg.",
        )
        self.assertEqual((None, True), (cleared["mark"], cleared["ok"]))

    @covers("save_pot_cook:success")
    def test_the_coach_records_that_a_saved_pot_was_cooked_with_its_scope(self):
        # #5000: one cook per saved pot, a tracked local write under local_nutrition.
        library = server.NUTRITION_SERVICES.meal_library_service()
        pot = library.save_template(
            {
                "name": "Chili sin Carne",
                "description": "Bohnen",
                "kcal": 2880,
                "cooked_weight_g": 2400,
            }
        )
        message = "Ich habe heute den Chili-Topf gekocht, 2350 g."
        saved = self.run_tool(
            "save_pot_cook",
            {"id": pot["id"], "cooked_weight_g": 2350},
            ["local_nutrition"],
            message=message,
        )
        self.assertEqual(
            ("Chili sin Carne", 2350.0, None),
            (
                saved["pot_cook"]["name"],
                saved["pot_cook"]["cooked_weight_g"],
                saved.get("status"),
            ),
        )
        # The cook is stored for today.
        self.assertEqual(
            2350.0,
            server.NUTRITION_SERVICES.pot_cook().save(
                {"id": pot["id"], "cooked_weight_g": 2350}
            )["pot_cook"]["cooked_weight_g"],
        )

    @covers(
        "copy_meals_as_drafts:success",
        "save_week_template:success",
        "apply_week_template:success",
    )
    def test_the_coach_copies_a_day_into_drafts_and_plans_a_week_template(self):
        # #5004: a copy and an applied template are tracked drafts; a saved type
        # needs replace and the turn of a template save has no whole-turn undo.
        today = server.ATHLETE_CLOCK.now().date()
        yesterday = today - timedelta(days=1)
        eaten = server.APP.nutrition.diary_service().log_meal(
            {
                "meal_date": yesterday.isoformat(),
                "meal_type": "lunch",
                "meal_time": "12:30",
                "description": "Synthetic rice",
                "kcal": 650,
            }
        )
        copied = self.run_tool(
            "copy_meals_as_drafts",
            {
                "ids": [eaten["id"]],
                "meal_date": (today + timedelta(days=2)).isoformat(),
            },
            ["local_nutrition"],
            message="Plane gestern übermorgen noch mal.",
        )
        (draft,) = copied["entries"]
        self.assertEqual(
            (True, "lunch", "T12:30"),
            (draft["planned"], draft["meal_type"], draft["logged_at"][10:]),
        )
        # Day 0 of the week is 7 days ago, yesterday is day 6.
        server.APP.nutrition.diary_service().log_meal(
            {
                "meal_date": (today - timedelta(days=7)).isoformat(),
                "meal_type": "dinner",
                "meal_time": "19:00",
                "description": "Synthetic pasta",
                "kcal": 800,
            }
        )
        self.run_tool(
            "save_week_template",
            {"kind": "build"},
            ["local_nutrition"],
            message="Speichere die letzte Woche als Aufbau.",
        )
        again = self.mcp(
            "save_week_template",
            {
                "kind": "build",
                "replace": False,
                "_request": self.request(["local_nutrition"]),
            },
        )
        self.assertEqual("week_template_exists", again["reason"])
        applied = self.run_tool(
            "apply_week_template",
            {"kind": "build", "start_date": (today + timedelta(days=3)).isoformat()},
            ["local_nutrition"],
            message="Plane die Aufbauwoche ab in drei Tagen.",
        )
        # Day 0 is in the window of today + 7, day 6 (today + 9) is not.
        self.assertEqual(
            (
                [(today + timedelta(days=3)).isoformat()],
                [
                    {
                        "date": (today + timedelta(days=9)).isoformat(),
                        "reason": "outside_window",
                    }
                ],
                1,
            ),
            (applied["planned"], applied["skipped"], len(applied["entries"])),
        )

    @covers("manage_nutrition_products:favorite")
    def test_mcp_marks_favorites_and_leaves_the_other_product_actions_to_the_app(self):
        # #3958, #4595: Produkte's card and list actions; MCP names only the
        # favorite, the rest (and the online re-check) stays in the app.
        catalog = server.NUTRITION_SERVICES.meal_library_service().product_catalog
        mirror = server.NUTRITION_SERVICES.food_mirror()

        def own(name):
            return catalog.save_product(
                {"name": name, "basis_amount": 100, "basis_unit": "g", "kcal": 63,
                 "source": "manual"}
            )  # fmt: skip

        kept, unused = own("Synthetic skyr"), own("Synthetic unused")
        food = {
            "id": "off:4006381333931",
            "name": "Synthetic bar",
            "basis_amount": 100,
            "basis_unit": "g",
            "per_100": {"kcal": 500},
        }
        mirror.refresh([food])
        favorite = self.run_tool(
            "manage_nutrition_products",
            {"payload": {"action": "favorite", "id": kept["id"], "favorite": True}},
            ["local_nutrition"],
            message="Markier den Skyr als Favorit.",
        )
        self.assertTrue(favorite["product"]["favorite"])
        before = self.athlete_state()
        for payload in (
            {"action": "forget", "id": food["id"]},
            {"action": "cleanup_preview", "days": 30},
            {"action": "cleanup", "days": 30},
            {"action": "archive", "id": kept["id"]},
        ):
            with self.subTest(action=payload["action"]):
                denied = self.mcp(
                    "manage_nutrition_products",
                    {
                        "payload": payload,
                        "_request": self.request(["local_nutrition"]),
                    },
                )
                self.assertEqual(denied["gate_reason"], "impact_not_confirmed")
        self.assertIsNotNone(mirror.get(food["id"]))
        self.assertEqual("active", catalog.get_product(unused["id"])["status"])
        self.assertEqual(before, self.athlete_state())

    def test_every_mutating_tool_rejects_a_call_without_a_request_and_has_no_effect(
        self,
    ):
        offered = self.surface.offered("full")
        writes = {
            spec.name
            for spec in TOOL_SPECS
            if spec.name in offered and spec.name not in READ_ONLY_TOOLS
        }
        self.assertTrue(writes)
        for tool in sorted(writes):
            with self.subTest(tool=tool):
                before = self.athlete_state()
                result = self.mcp(tool, {})
                self.assertFalse(result["ok"], result)
                self.assertIn(
                    result["reason"], {"request_invalid", "write_not_authorized"}
                )
                self.assertEqual(self.athlete_state(), before)

    def test_invalid_arguments_and_missing_objects_do_not_partially_write(self):
        cases = [
            (
                "update_profile",
                {"changes": [{"field": "name", "expected_value": "", "value": None}]},
                ["local_profile"],
                {},
            ),
            (
                "save_nutrition_entry",
                {"payload": {"description": "Synthetic", "kcal": -5}},
                ["local_nutrition"],
                {},
            ),
            (
                "delete_nutrition_entry",
                {"id": "missing"},
                ["local_nutrition"],
                {},
            ),
            (
                "save_body_entry",
                {"kind": "weight", "date": "2026-09-09", "value": 5},
                ["local_body"],
                {},
            ),
            ("undo_training_change", {"change_id": "missing"}, ["change:missing"], {}),
            (
                "start_provider_refresh",
                {"days": 4000},
                ["garmin_refresh"],
                {"target": "garmin"},
            ),
        ]
        for name, args, scope, kwargs in cases:
            with self.subTest(tool=name):
                before = self.athlete_state()
                result, _ = self.turn(
                    message_for(name),
                    [
                        lambda _, n=name, a=args, s=scope, k=kwargs: self.call(
                            n, a, s, **k
                        ),
                        {"output_text": "Nicht ausgeführt."},
                    ],
                )
                # Remote writes run without a card (#2342), so an invalid one
                # fails like any other call and writes nothing.
                self.assertEqual(result["status"], "failed")
                self.assertEqual(self.athlete_state(), before)


if __name__ == "__main__":
    if "--write" in sys.argv:
        write_generated_tables()
    else:
        unittest.main()
