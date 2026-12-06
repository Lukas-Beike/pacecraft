"""Executable tool coverage, not an evaluation of language-model recognition.
Model responses and provider reads are scripted; the real chat loop, request
validation, tools, transactions and receipts execute against disposable state.
Each coverage claim must be observed as a successful tool receipt at runtime.
"""

import functools
import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

# The repository root, for running this file as a script with --write.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import snapshot_seed
from support import latest_tool_outputs, mark_tables_serving, store_garmin_activities
from test_coach_dialogue import DialogueHarness, server
from test_feedback_session_identity import ZONE, ingest_wahoo, wahoo_row

from backend.activities.hr_cap import effective_caps
from backend.activities.route_store import save_index
from backend.canonical.vocabulary import DfaQuality
from backend.coach.outcomes import coach_effect_label
from backend.coach.receipt_compaction import compact_receipt
from backend.coach.tool_specs import PROFILE_MUTATING_TOOLS
from backend.coach.training_patch import CoachTrainingPatchService
from backend.coach.write_gate import CLASSIFIER_DOMAINS, TOOL_DOMAIN
from backend.errors import AppError
from backend.nutrition.product_refresh import ProductRefreshRunner
from backend.performance.first_threshold_estimate import FirstThresholdEstimate
from backend.performance.first_threshold_service import FirstThresholdService
from backend.performance.second_threshold_service import SecondThresholdService
from backend.planning import library as planning_library
from backend.planning.planned_units import plan_push_payload_hash
from backend.providers import http as provider_http
from backend.providers import openai_requests
from backend.providers.connection_checks import ProviderConnectionChecks
from backend.providers.open_food_facts import OpenFoodFactsClient
from backend.providers.openai_responses_adapter import model_turn, request_payload
from backend.sync import canonical_ingest
from backend.sync.adaptive import IllnessPauseSyncService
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


REQUIRED_VARIANTS = {
    "manage_training_templates": {"create", "update", "archive", "restore", "delete"},
    "apply_training_patch": {
        "create",
        "update",
        "move",
        "archive",
        "restore",
        "delete",
    },
    "save_competition": {"create", "update"},
    "update_training_plan": {"update", "archive", "delete"},
    "start_provider_refresh": {"garmin", "wahoo", "calendar", "weather"},
    "start_intervals_plan_sync": {"selected", "created", "all_pending"},
    "resolve_training_sync_conflict": {
        "keep_local",
        "adopt_remote",
        "retry_push",
        "retry_read",
    },
    "apply_adaptive_replan": {"local", "intervals"},
    "push_strength_to_garmin": {"push", "remove"},
    "save_zones": {"save", "adopt_first_threshold", "adopt_lt2"},
    "assign_activity_equipment": {"activity", "planned_unit"},
    "set_equipment_rule": {"set", "preview", "apply"},
    "manage_nutrition_products": {
        "favorite",
        "archive",
        "forget",
        "cleanup_preview",
        "cleanup",
    },
    "refresh_nutrition_products": {"one", "all"},
}


def variants(name, arguments, result):
    if name == "manage_training_templates":
        return {item.get("action", "create") for item in arguments["templates"]}
    if name == "apply_training_patch":
        result = {item["action"] for item in arguments.get("changes", [])}
        if arguments.get("workouts"):
            result.add("create")
        if any(item.get("date") for item in arguments.get("changes", [])):
            result.add("move")
        return result
    if name == "save_competition":
        return {"update" if arguments["payload"].get("competition_id") else "create"}
    if name == "update_training_plan":
        payload = arguments["payload"]
        return {
            "archive"
            if payload.get("status") == "archived"
            else payload.get("action", "update")
        }
    if name == "start_provider_refresh":
        return {arguments["_request"]["target"]}
    if name == "start_intervals_plan_sync":
        return {arguments["_request"]["sync_scope"]}
    if name == "resolve_training_sync_conflict":
        if arguments.get("local_id"):
            return {arguments["strategy"]}
        return {
            "retry_push"
            if result["job"]["type"] in {"plan_push", "competition_push"}
            else "retry_read"
        }
    if name == "apply_adaptive_replan":
        return {"intervals" if arguments.get("sync_illness_to_intervals") else "local"}
    if name == "save_zones":
        return {arguments["action"]}
    if name == "assign_activity_equipment":
        return {
            "planned_unit" if "planned_unit_id" in arguments["payload"] else "activity"
        }
    if name == "set_equipment_rule":
        return {arguments["payload"]["action"]}
    if name == "manage_nutrition_products":
        return {arguments["payload"]["action"]}
    if name == "refresh_nutrition_products":
        return {"all" if arguments["payload"].get("all") else "one"}
    if name == "push_strength_to_garmin":
        return {
            "remove" if entry.get("remove") else "push"
            for entry in arguments["entries"]
        }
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
            f"`{headings.get(ref, 'MISSING ' + ref)}`" for ref in spec.requirements
        )
        tests = sorted(set().union(*cases.get(spec.name, {}).values()))
        lines.append(
            f"| `{spec.name}` | {item['surface']} / {spec.effect} "
            f"| {'read' if spec.effect == 'read' else spec.domain or 'ungated'} "
            f"| {spec.owner} | {requirements} "
            f"| {', '.join(f'`{test}`' for test in tests)} |"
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


class CoachToolCoverageTests(DialogueHarness, unittest.TestCase):
    @covers("get_training_report:success")
    def test_training_report_returns_same_local_facts_without_mutation(self):
        self.seed_activity()
        before = self.athlete_state()
        result = self.run_tool(
            "get_training_report", {"start": "2026-09-01", "days": 7, "sport": "run"}
        )
        self.assertEqual(1, result["report"]["totals"]["sessions"])
        self.assertEqual(before, self.athlete_state())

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
        # Every covered call stands for an explicit athlete request, so the write
        # gate's classifier confirms deletes and bulk changes.
        self.gate_verdict = {
            "requests": [
                {"domain": domain, "delete": True, "bulk": True}
                for domain in sorted(CLASSIFIER_DOMAINS)
            ],
            "accepts_proposal": True,
        }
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
        # A scripted call uses the shape the model is offered (#3640's body
        # tools read flat fields the schema wrapped in payload).
        schema = next(
            (t for t in server.COACH_DIALOGUE_TOOLS if t["name"] == item["name"]),
            None,
        )
        if schema is not None:
            self.assertLessEqual(
                set(self.issued[item["call_id"]]),
                set(schema["parameters"]["properties"]),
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
            [step["result"].get("reason") for step in receipt["command_receipts"]],
        )
        step = receipt["command_receipts"][0]
        self.assertTrue(step["result"]["ok"])
        return step["result"]

    def athlete_state(self):
        """Exclude dialogue bookkeeping, include all state the tools can change."""
        tables = (
            "planned_units",
            "workout_library",
            "training_plans",
            "competitions",
            "competition_sync_tombstones",
            "athlete_checkins",
            "activity_feedback",
            "plan_adjustments",
            "change_history",
            "sync_jobs",
            "sync_job_items",
            "coach_plan_artifacts",
            "coach_action_proposals",
            "planning_state",
            "snapshots",
        )
        with server.database_manager().unit_of_work() as db:
            feature_records = [
                dict(row)
                for row in db.execute(
                    "SELECT key, value, updated_at FROM kv WHERE key LIKE 'fueling:%' "
                    "OR key LIKE 'equipment:%' OR key LIKE 'equipment_assignment:%' "
                    "OR key LIKE 'equipment_maintenance:%' OR key LIKE 'checkin_tags:%' OR key LIKE 'checkin_day_status:%'"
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
                "training_background": "Regular cycling.",
                "equipment": "Indoor bike",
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
                            "field": "training_background",
                            "expected_value": profile["training_background"],
                            "value": profile["training_background"] + " Daily walking.",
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
            server.ATHLETE_DATA.profile().get()["training_background"],
            "Regular cycling. Daily walking.",
        )
        self.assertEqual(
            server.ATHLETE_DATA.profile().get()["equipment"], "Indoor bike"
        )
        self.assertEqual(server.SYNC_JOB_QUEUE.service().list(), [])

    @covers(
        "read_coach_context:success",
        "read_training_state:success",
        "list_planned_workouts:success",
        "list_workout_library:success",
        "list_training_plans:success",
        "list_competitions:success",
        "list_change_history:success",
        "list_recent_activities:success",
        "get_activity_details:success",
        "read_threshold_estimates:success",
    )
    def test_read_tools_return_seeded_objects_without_mutating_them(self):
        planned = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout()], plan_name="Synthetic plan"
        )[0]
        server.PLANNING_DATA.workout_library().create_template(
            {
                "name": "Synthetic template",
                "sport": "Run",
                "description": "- 30m 60% Easy",
                "duration_minutes": 30,
            }
        )
        server.PLANNING_DATA.competition().save(
            {
                "name": "Synthetic race",
                "event_date": "2026-10-03",
                "sport": "Run",
                "priority": "A",
            }
        )
        self.seed_activity()
        before = self.athlete_state()
        for tool, expected in (
            ("read_training_state", planned["id"]),
            ("list_planned_workouts", planned["id"]),
            ("list_workout_library", "Synthetic template"),
            ("list_training_plans", "Synthetic plan"),
            ("list_competitions", "Synthetic race"),
            ("list_change_history", "entity_type"),
            ("list_recent_activities", "synthetic-run"),
            ("get_activity_details", "Synthetic run"),
            ("read_threshold_estimates", "steady_sessions"),
        ):
            with self.subTest(tool=tool):
                arguments = (
                    {"activity_id": "synthetic-run"}
                    if tool == "get_activity_details"
                    else None
                )
                message = (
                    "Analysiere bitte diese konkrete Einheit im Detail."
                    if tool == "get_activity_details"
                    else "Zeig mir den aktuellen Stand."
                )
                result = self.run_tool(tool, arguments, message=message)
                self.assertIn(expected, json.dumps(result))
                self.assertEqual(self.athlete_state(), before)
        result = self.run_tool(
            "read_coach_context",
            {"sections": ["recovery"]},
            message="Zeig Garmin-Kontext.",
        )
        self.assertEqual(set(result["context"]), {"recovery"})
        self.assertEqual(self.athlete_state(), before)

    def test_planned_units_come_only_from_the_library_templates(self):
        # Athlete rule (#2379): no ad-hoc unit; a variant only scales load and
        # the receipt says so; an older unit without a template still moves.
        press = {"name": "Bankdrücken", "sets": 3, "reps": 8, "kg": 50}
        row = {"name": "Rudern", "sets": 3, "reps": 10, "kg": 40}
        upper = {
            "date": "2026-09-09",
            "name": "Oberkörper kurz",
            "sport": "WeightTraining",
            "description": "Bankdrücken, Rudern",
            "duration_minutes": 30,
            "target": "AUTO",
            "rationale": "Synthetic training goal",
            "session_focus": "upper",
            "strength_intensity": "moderate",
            "strength_structure": [press, row],
        }
        period = {"start": "2026-09-09", "end": "2026-09-10"}

        def plan(workout):
            return lambda _: self.call(
                "apply_training_patch",
                {
                    "changes": [],
                    "workouts": [workout],
                    "expected_revision": self.state()["planning_revision"],
                },
                ["local_plan"],
                period=period,
            )

        adhoc, _ = self.turn(
            "Plane mir morgen Oberkörper kurz.",
            [plan(upper), {"output_text": "Keine Vorlage."}],
        )
        self.assertEqual(adhoc["status"], "failed")
        failure = adhoc["command_receipts"][0]["result"]
        self.assertEqual(
            [item["code"] for item in failure["findings"]], ["template_missing"]
        )
        self.assertIn("manage_training_templates", failure["findings"][0]["message"])
        self.assertEqual(server.PLANNING_DATA.planned_unit().list(), [])

        # No fitting template: the Coach creates it first, then plans from it.
        self.run_tool(
            "manage_training_templates",
            {
                "templates": [
                    {
                        "action": "create",
                        **{
                            k: v
                            for k, v in upper.items()
                            if k not in {"date", "rationale"}
                        },
                    }
                ]
            },
            ["local_template"],
            message="Ja, lege die Vorlage Oberkörper kurz an.",
        )
        template = next(
            item
            for item in server.PLANNING_DATA.workout_library().list()
            if item["name"] == "Oberkörper kurz"
        )
        self.run_tool(
            "apply_training_patch",
            {
                "changes": [],
                "workouts": [{**upper, "template_id": template["id"]}],
                "expected_revision": self.state()["planning_revision"],
            },
            ["local_plan"],
            period=period,
        )
        planned = server.PLANNING_DATA.planned_unit().list()[0]
        self.assertEqual(planned["template_id"], template["id"])
        self.assertEqual(
            [item["name"] for item in planned["strength_structure"]],
            ["Bankdrücken", "Rudern"],
        )

        # A lighter variant keeps the exercises and names the scaling.
        lighter = {
            **upper,
            "date": "2026-09-10",
            "template_id": template["id"],
            "strength_structure": [{**press, "kg": 40}, row],
        }
        variant = self.run_tool(
            "apply_training_patch",
            {
                "changes": [],
                "workouts": [lighter],
                "expected_revision": self.state()["planning_revision"],
            },
            ["local_plan"],
            period=period,
        )
        self.assertEqual(
            [note["code"] for note in variant["plan_check_notes"]], ["template_scaled"]
        )
        swapped, _ = self.turn(
            "Plane die Variante mit Klimmzügen.",
            [
                plan(
                    {
                        **lighter,
                        "strength_structure": [press, {**row, "name": "Klimmzug"}],
                    }
                ),
                {"output_text": "Andere Übungen."},
            ],
        )
        self.assertEqual(
            [
                item["code"]
                for item in swapped["command_receipts"][0]["result"]["findings"]
            ],
            ["template_mismatch"],
        )

        # An older unit without a template still moves.
        # Stored before the rule, as the planning service does without a template.
        older = server.PLANNING_DATA.planned_unit().create(
            {
                "date": "2026-09-11",
                "name": "Alter Lauf",
                "sport": "Run",
                "description": "- 40m Z2 HR Older free run",
                "duration_minutes": 40,
                "target": "HR",
                "session_focus": "easy",
                "hr_cap": effective_caps(None)["easy"],
            }
        )
        self.assertNotIn(
            "template_id",
            next(
                u
                for u in server.PLANNING_DATA.planned_unit().list()
                if u["id"] == older["id"]
            ),
        )
        state = self.state()
        self.run_tool(
            "apply_training_patch",
            {
                "changes": [
                    {
                        "local_id": older["id"],
                        "action": "update",
                        "date": "2026-09-12",
                        # A move names no template; null keeps the stored link.
                        "template_id": None,
                        "expected_payload_hash": next(
                            u["expected_payload_hash"]
                            for u in state["planned_units"]
                            if u["local_id"] == older["id"]
                        ),
                    }
                ],
                "expected_revision": state["planning_revision"],
            },
            ["planned_unit:" + older["id"]],
            period={"start": "2026-09-11", "end": "2026-09-12"},
        )

    @covers(
        "manage_training_templates:create",
        "manage_training_templates:update",
        "manage_training_templates:archive",
        "manage_training_templates:restore",
        "manage_training_templates:delete",
        "apply_workout_library_plan:success",
    )
    def test_template_lifecycle_and_scheduling_preserve_the_scheduled_copy(self):
        self.run_tool(
            "manage_training_templates",
            {
                "templates": [
                    {
                        "action": "create",
                        "name": "Synthetic easy run",
                        "sport": "Run",
                        "description": "- 30m 60% Synthetic easy instructions",
                        "duration_minutes": 30,
                        "session_focus": "easy",
                        "hr_cap": effective_caps(None)["easy"],
                    }
                ]
            },
            ["local_template"],
            message="Speichere das als wiederverwendbare Vorlage.",
        )
        template = server.PLANNING_DATA.workout_library().list()[0]
        local_id = template["id"]
        self.assertFalse(template.get("date"))
        self.run_tool(
            "manage_training_templates",
            {
                "templates": [
                    {
                        "action": "update",
                        "local_id": local_id,
                        "duration_minutes": 40,
                        "description": "- 40m 60%",
                    }
                ]
            },
            ["library_workout:" + local_id],
        )
        self.assertEqual(
            server.PLANNING_DATA.workout_library().list()[0]["duration_minutes"], 40
        )
        self.run_tool(
            "apply_workout_library_plan",
            {"entries": [{"library_workout_id": local_id, "date": "2026-09-09"}]},
            ["library_workout:" + local_id],
            period={"start": "2026-09-09", "end": "2026-09-09"},
            message="Plane diese Vorlage am Mittwoch ein.",
        )
        planned_before = self.state()["planned_units"]
        self.assertEqual(len(planned_before), 1)
        self.assertEqual(planned_before[0]["date"], "2026-09-09")
        # The template's focus travels with the scheduled unit.
        self.assertEqual(
            server.PLANNING_DATA.planned_unit().list()[0]["session_focus"], "easy"
        )
        for action in ("archive", "restore", "delete"):
            self.run_tool(
                "manage_training_templates",
                {"templates": [{"action": action, "local_id": local_id}]},
                ["library_workout:" + local_id],
            )
            templates = server.PLANNING_DATA.workout_library().list(
                include_archived=True
            )
            template = [item for item in templates if item["id"] == local_id]
            if action == "delete":
                self.assertEqual(template, [])
            else:
                self.assertEqual(template[0]["archived"], action == "archive")
            self.assertEqual(self.state()["planned_units"], planned_before)
        self.assertEqual(server.SYNC_JOB_QUEUE.service().list(), [])

    @covers(
        "apply_training_patch:create",
        "apply_training_patch:update",
        "apply_training_patch:move",
        "apply_training_patch:archive",
        "apply_training_patch:restore",
        "apply_training_patch:delete",
    )
    def test_planned_unit_lifecycle_keeps_identity_until_deleted(self):
        period = {"start": "2026-09-09", "end": "2026-09-11"}
        self.run_tool(
            "apply_training_patch",
            {
                "workouts": [self.workout()],
                "expected_revision": self.state()["planning_revision"],
            },
            ["local_plan"],
            period=period,
        )
        local_id = self.state()["planned_units"][0]["local_id"]
        for action, extra in (
            ("update", {"name": "Synthetic renamed", "date": "2026-09-11"}),
            ("archive", {}),
            ("restore", {}),
            ("delete", {}),
        ):
            with server.database_manager().unit_of_work() as db:
                row = db.execute(
                    "SELECT payload FROM planned_units WHERE local_id=?", (local_id,)
                ).fetchone()
            self.run_tool(
                "apply_training_patch",
                {
                    "changes": [
                        {
                            "local_id": local_id,
                            "action": action,
                            **extra,
                            "expected_payload_hash": planning_library.library_payload_hash(
                                row["payload"]
                            ),
                        }
                    ],
                    "expected_revision": self.state()["planning_revision"],
                },
                ["planned_unit:" + local_id],
                period=period,
            )
            units = self.state()["planned_units"]
            if action in {"archive", "delete"}:
                self.assertEqual(units, [])
            else:
                self.assertEqual(
                    [(u["local_id"], u["date"], u["name"]) for u in units],
                    [(local_id, "2026-09-11", "Synthetic renamed")],
                )
        self.assertEqual(server.SYNC_JOB_QUEUE.service().list(), [])

    @covers(
        "stage_training_plan:success",
        "commit_training_plan:success",
        "update_training_plan:update",
        "update_training_plan:archive",
        "update_training_plan:delete",
    )
    def test_requested_draft_commit_and_metadata_lifecycle(self):
        period = {"start": "2026-09-09", "end": "2026-09-09"}
        draft = self.run_tool(
            "stage_training_plan",
            {
                "payload": {
                    "plan_name": "Synthetic draft",
                    "goal": "Easy week",
                    "workouts": [self.workout()],
                }
            },
            ["local_plan"],
            period=period,
            message="Erstelle zunächst nur einen Plan als Entwurf.",
        )
        self.assertEqual(self.state()["planned_units"], [])
        source = [
            m["id"]
            for m in server.APP.coach_conversation.message_service().list()
            if m["role"] == "user"
        ][-1]

        def commit(_):
            response = self.call(
                "commit_training_plan",
                {"artifact_id": draft["artifact_id"]},
                ["artifact:" + draft["artifact_id"]],
                period=period,
            )
            args = json.loads(response["output"][0]["arguments"])
            args["_request"]["source_message_ids"].append(source)
            response["output"][0]["arguments"] = json.dumps(args)
            return response

        result, _ = self.turn(
            "Ja, diesen Entwurf speichern.", [commit, {"output_text": "Gespeichert."}]
        )
        self.assertEqual(result["status"], "completed")
        plan_id = server.PLANNING_DATA.training_plan().list()[0]["id"]
        units = self.state()["planned_units"]
        for payload in (
            {"name": "Synthetic renamed plan"},
            {"status": "archived"},
            {"action": "delete"},
        ):
            self.run_tool(
                "update_training_plan",
                {"payload": {"plan_id": plan_id, **payload}},
                ["training_plan:" + plan_id],
            )
            current = self.state()["planned_units"]
            if payload.get("action") == "delete":
                # The units stay scheduled; only their plan reference, and so their hash, goes (#4584).
                units = [{**u, "expected_payload_hash": None} for u in units]
                current = [{**u, "expected_payload_hash": None} for u in current]
            self.assertEqual(current, units)
            if "name" in payload:
                self.assertEqual(
                    server.PLANNING_DATA.training_plan().list()[0]["name"],
                    payload["name"],
                )
            elif "status" in payload:
                self.assertEqual(
                    server.PLANNING_DATA.training_plan().list()[0]["status"], "archived"
                )
        self.assertEqual(server.PLANNING_DATA.training_plan().list(), [])

    @covers("replace_training_plan:success")
    def test_replacement_changes_only_requested_period(self):
        units = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout(), self.workout("2026-10-05", "Synthetic later")]
        )
        self.run_tool(
            "replace_training_plan",
            {
                "payload": {
                    "plan_name": "Synthetic replacement",
                    "goal": "Easy",
                    "workouts": [
                        self.workout("2026-09-11", "Synthetic replacement workout")
                    ],
                },
                "expected_revision": self.state()["planning_revision"],
            },
            ["local_plan"],
            period={"start": "2026-09-07", "end": "2026-09-13"},
            message="Plane nur diese Woche neu.",
        )
        result = self.state()["planned_units"]
        self.assertEqual([u["date"] for u in result], ["2026-09-11", "2026-10-05"])
        self.assertEqual(result[-1]["local_id"], units[-1]["id"])
        self.assertEqual(server.SYNC_JOB_QUEUE.service().list(), [])

    @covers(
        "save_checkin:success",
        "save_activity_feedback:success",
        "delete_activity_feedback:success",
    )
    def test_daily_feedback_and_activity_feedback_are_separate_from_profile(self):
        self.seed_activity()
        profile = server.ATHLETE_DATA.profile().get()
        self.run_tool(
            "save_checkin",
            {"payload": {"soreness": 6, "notes": "Synthetic heavy legs"}},
            ["local_checkin"],
            message="Heute sind die Beine schwer.",
        )
        self.assertEqual(server.ATHLETE_DATA.checkin().list()[0]["soreness"], 6)
        self.run_tool(
            "save_activity_feedback",
            {
                "payload": {
                    "activity_id": "synthetic-run",
                    "activity_name": "Synthetic run",
                    "activity_date": "2026-09-06",
                    "notes": "Synthetic easy finish",
                }
            },
            ["activity_feedback"],
            message="Notiere als Feedback zum gestrigen Lauf: entspanntes Ende.",
        )
        self.assertEqual(
            server.ATHLETE_DATA.activity_feedback().list()[0]["notes"],
            "Synthetic easy finish",
        )
        self.run_tool(
            "delete_activity_feedback",
            {"activity_id": "synthetic-run"},
            ["activity_feedback"],
            message="Entferne dieses Feedback wieder.",
        )
        self.assertEqual(server.ATHLETE_DATA.activity_feedback().list(), [])
        self.assertEqual(server.ATHLETE_DATA.checkin().list()[0]["soreness"], 6)
        self.assertEqual(server.ATHLETE_DATA.profile().get(), profile)

    @covers(
        "save_competition:create",
        "save_competition:update",
        "delete_competition:success",
        "sync_competitions:success",
    )
    def test_competition_lifecycle_syncs_only_after_explicit_followup(self):
        self.run_tool(
            "save_competition",
            {
                "payload": {
                    "name": "Synthetic race",
                    "event_date": "2026-10-03",
                    "sport": "Run",
                    "priority": "A",
                }
            },
            ["local_competitions"],
        )
        competition_id = server.PLANNING_DATA.competition().list()[0]["id"]
        self.run_tool(
            "save_competition",
            {"payload": {"competition_id": competition_id, "event_date": "2026-10-04"}},
            ["competition:" + competition_id],
            message="Den Wettkampf bitte einen Tag später.",
        )
        self.assertEqual(
            server.PLANNING_DATA.competition().list()[0]["event_date"], "2026-10-04"
        )
        self.assertEqual(server.SYNC_JOB_QUEUE.service().list(), [])
        self.run_tool(
            "sync_competitions",
            {},
            ["local_competitions", "intervals_sync"],
            target="intervals",
            remote_write=True,
            message="Übertrage die Wettkämpfe zu Intervals.",
        )
        self.assertEqual(
            [
                (job["provider"], job["type"])
                for job in server.SYNC_JOB_QUEUE.service().list()
            ],
            [("intervals", "competition_push")],
        )
        self.run_tool(
            "delete_competition",
            {"competition_id": competition_id},
            ["competition:" + competition_id],
            message="Entferne diesen Wettkampf lokal.",
        )
        self.assertEqual(server.PLANNING_DATA.competition().list(), [])
        self.assertEqual(len(server.SYNC_JOB_QUEUE.service().list()), 1)

    @covers(
        "start_intervals_plan_sync:created",
        "start_intervals_plan_sync:selected",
        "start_intervals_plan_sync:all_pending",
    )
    def test_new_plan_sync_and_later_selected_sync_use_real_ids(self):
        period = {"start": "2026-09-09", "end": "2026-09-09"}
        result, _ = self.turn(
            "Mittwoch locker trainieren und anschließend zu Intervals übertragen.",
            [
                lambda _: self.call(
                    "apply_training_patch",
                    {
                        "workouts": [self.workout(sport="VirtualRide")],
                        "expected_revision": self.state()["planning_revision"],
                    },
                    ["local_plan"],
                    period=period,
                ),
                lambda _: self.call(
                    "start_intervals_plan_sync",
                    {},
                    ["intervals_sync"],
                    target="intervals",
                    remote_write=True,
                    sync_scope="created",
                ),
                {"output_text": "Lokal gespeichert, Übertragung beauftragt."},
            ],
        )
        self.assertEqual(result["status"], "completed")
        local_id = self.state()["planned_units"][0]["local_id"]
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [
                self.workout(
                    "2026-09-13", "Synthetic preserved Sunday", sport="VirtualRide"
                )
            ]
        )
        entry = next(
            e
            for e in server.SYNC_COMMANDS.authority().pending_plan_push_entries()
            if e["library_workout_id"] == local_id
        )
        selected = self.run_tool(
            "start_intervals_plan_sync",
            {"entries": [entry]},
            ["planned_unit:" + local_id, "intervals_sync"],
            target="intervals",
            remote_write=True,
            sync_scope="selected",
            message="Nur diese Einheit erneut zu Intervals übertragen.",
        )
        self.assertEqual(selected["entries"], 1)
        with server.database_manager().unit_of_work() as db:
            job = db.execute(
                "SELECT payload FROM sync_jobs WHERE id=?",
                (selected["sync_job_ids"][0],),
            ).fetchone()
        self.assertEqual(
            [e["library_workout_id"] for e in json.loads(job["payload"])["entries"]],
            [local_id],
        )
        all_pending = self.run_tool(
            "start_intervals_plan_sync",
            {},
            ["local_plan", "intervals_sync"],
            target="intervals",
            remote_write=True,
            sync_scope="all_pending",
            message="Jetzt alle offenen Einheiten zu Intervals übertragen.",
        )
        self.assertEqual(all_pending["entries"], 2)

    @covers(
        "resolve_training_sync_conflict:keep_local",
        "resolve_training_sync_conflict:adopt_remote",
        "resolve_training_sync_conflict:retry_push",
        "resolve_training_sync_conflict:retry_read",
    )
    def test_conflict_choices_and_failed_job_retries(self):
        # Planned units no longer reach a conflict (#2147); competitions do.
        competition_id = server.PLANNING_DATA.competition().save(
            {
                "name": "Synthetic race",
                "event_date": "2026-10-03",
                "sport": "Run",
                "priority": "A",
            }
        )["competition"]["id"]
        remote = {
            "id": "81",
            "external_id": "remote-race",
            "name": "Remote race",
            "starts_at_local": "2026-10-03T09:00:00",
            "type": "Run",
            "category": "RACE_A",
        }
        for strategy, state in (
            ("keep_local", "local_override"),
            ("adopt_remote", "synced"),
        ):
            with server.database_manager().unit_of_work() as db:
                db.execute(
                    "UPDATE competitions SET sync_state='conflict', sync_conflict=? WHERE id=?",
                    (json.dumps({"remote": remote}), competition_id),
                )
            self.run_tool(
                "resolve_training_sync_conflict",
                {"local_id": competition_id, "strategy": strategy},
                ["competition:" + competition_id],
            )
            with server.database_manager().unit_of_work() as db:
                stored = db.execute(
                    "SELECT sync_state FROM competitions WHERE id=?", (competition_id,)
                ).fetchone()
            self.assertEqual(stored["sync_state"], state)
        for provider, kind, remote in (
            ("intervals", "competition_push", True),
            ("garmin", "refresh", False),
        ):
            job = server.SYNC_JOB_QUEUE.service().enqueue(
                provider,
                kind,
                {
                    "reason": "Synthetic",
                    **({"approval_manifest": []} if remote else {"days": 7}),
                },
                requested_by="coach",
            )
            with server.database_manager().unit_of_work() as db:
                db.execute(
                    "UPDATE sync_jobs SET status='failed' WHERE id=?", (job["id"],)
                )
            self.run_tool(
                "resolve_training_sync_conflict",
                {"job_id": job["id"]},
                [
                    "sync_job:" + job["id"],
                    "intervals_sync" if remote else "garmin_refresh",
                ],
                target=provider,
                remote_write=remote,
            )
            self.assertEqual(
                server.SYNC_JOB_QUEUE.service().state(job["id"])["status"], "queued"
            )

    @covers("preview_adaptive_replan:success", "apply_adaptive_replan:local")
    def test_adaptive_preview_requires_later_acceptance_before_changing_workout(self):
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [
                {
                    **self.workout(server.ATHLETE_CLOCK.now().date().isoformat()),
                    "duration_minutes": 90,
                }
            ]
        )
        server.ATHLETE_DATA.checkin().save({"soreness": 8, "available_minutes": 30})
        before = self.state()["planned_units"]
        preview = self.run_tool(
            "preview_adaptive_replan",
            {},
            ["adaptive_replan"],
            message="Was würdest du wegen meiner müden Beine anpassen?",
        )
        self.assertTrue(preview["changes"])
        self.assertEqual(self.state()["planned_units"], before)
        applied = self.run_tool(
            "apply_adaptive_replan",
            {"adjustment_id": preview["id"]},
            ["adaptive_replan:" + preview["id"]],
            message="Ja, diese vorgeschlagene Anpassung übernehmen.",
        )
        self.assertEqual(applied["updated"], 1)
        # A strength unit keeps its exercises and weights and gets the light
        # intensity (athlete decision on #2379); the 30 available minutes still
        # shorten it.
        stored = server.PLANNING_DATA.planned_unit().list()[0]
        self.assertEqual(
            (stored["duration_minutes"], stored["strength_intensity"]), (30, "light")
        )
        self.assertEqual(server.SYNC_JOB_QUEUE.service().list(), [])

    def apply_after_preview(self, message, preview):
        """Run one turn in which the Coach tries to apply the given preview."""
        seen = []

        def apply(_):
            return self.call(
                "apply_adaptive_replan",
                {"adjustment_id": preview["id"]},
                ["adaptive_replan:" + preview["id"]],
            )

        def answer(payload):
            seen.append(json.loads(latest_tool_outputs(payload)[0]["output"]))
            return {"output_text": "Soll ich die Anpassung übernehmen?"}

        self.turn(message, [apply, answer])
        return seen[0]

    def test_acknowledgement_after_a_preview_does_not_apply_it(self):
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [{**self.workout(), "duration_minutes": 90}]
        )
        server.ATHLETE_DATA.checkin().save({"available_minutes": 30})
        preview = self.run_tool("preview_adaptive_replan", {}, ["adaptive_replan"])
        before = self.state()["planned_units"]
        self.gate_verdict = {"requests": []}

        output = self.apply_after_preview("danke", preview)

        self.assertEqual(output["status"], "not_performed")
        self.assertEqual(output["gate_reason"], "approval_not_confirmed")
        self.assertEqual(self.state()["planned_units"], before)
        latest = server.PLANNING_WORKFLOWS.adaptive_replan_preview_service()
        self.assertEqual(latest.latest_preview()["status"], "preview")

    def test_confirming_message_after_another_message_cannot_apply_an_old_preview(
        self,
    ):
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [{**self.workout(), "duration_minutes": 90}]
        )
        server.ATHLETE_DATA.checkin().save({"available_minutes": 30})
        preview = self.run_tool("preview_adaptive_replan", {}, ["adaptive_replan"])
        before = self.state()["planned_units"]
        self.gate_verdict = {"requests": []}
        self.turn("Wie war mein Schlaf?", [{"output_text": "Gut."}])
        self.gate_verdict = {
            "requests": [{"domain": "planning", "delete": False, "bulk": False}],
            "accepts_proposal": True,
        }

        output = self.apply_after_preview("Ja, übernimm die Anpassung.", preview)

        self.assertFalse(output["ok"])
        self.assertEqual(output["reason"], "adaptive_approval_required")
        self.assertEqual(self.state()["planned_units"], before)

    @covers("apply_adaptive_replan:intervals")
    def test_illness_sync_requires_explicit_remote_acceptance_after_preview(self):
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save([self.workout()])
        server.ATHLETE_DATA.checkin().save({"illness": "Synthetic cold"})
        preview = self.run_tool("preview_adaptive_replan", {}, ["adaptive_replan"])
        before = self.state()["planned_units"]
        arguments = {"adjustment_id": preview["id"], "sync_illness_to_intervals": True}
        with patch.object(
            IllnessPauseSyncService, "sync", return_value={"status": "ok", "synced": 3}
        ) as remote:
            seen = []

            def preview_again(payload):
                seen.append(json.loads(latest_tool_outputs(payload)[0]["output"]))
                return self.call("preview_adaptive_replan", {}, ["adaptive_replan"])

            self.turn(
                "Nur lokal übernehmen.",
                [
                    lambda _: self.call(
                        "apply_adaptive_replan",
                        arguments,
                        ["adaptive_replan:" + preview["id"], "intervals_sync"],
                        target="intervals",
                        remote_write=True,
                    ),
                    preview_again,
                    {"output_text": "Nicht übertragen."},
                ],
            )
            self.assertEqual(seen[0]["gate_reason"], "remote_not_requested")
            self.assertEqual(self.state()["planned_units"], before)
            remote.assert_not_called()
            # A refused approval cannot be redeemed by a later message, so the
            # Coach previews again and the athlete approves that preview.
            preview = server.PLANNING_WORKFLOWS.adaptive_replan_preview_service().latest_preview()
            arguments = {
                "adjustment_id": preview["id"],
                "sync_illness_to_intervals": True,
            }
            result = self.run_tool(
                "apply_adaptive_replan",
                arguments,
                ["adaptive_replan:" + preview["id"], "intervals_sync"],
                target="intervals",
                remote_write=True,
                message="Diese Pause übernehmen und zu Intervals übertragen.",
            )
            remote.assert_called_once()
        self.assertEqual(result["updated"], 1)
        self.assertGreater(result["updated_checkins"], 0)
        self.assertEqual(result["intervals_sync"]["status"], "ok")

    def test_save_checkin_clear_fields_removes_only_listed_values_through_coach(self):
        self.run_tool(
            "save_checkin",
            {
                "payload": {
                    "soreness": 6,
                    "available_minutes": 45,
                    "day_form": "Synthetic form",
                    "illness": "Synthetic cold",
                    "pain": "Synthetic knee",
                    "notes": "Synthetic keep",
                }
            },
            ["local_checkin"],
            message="Heute sind die Beine schwer und ich habe Erkältung und Knieschmerzen.",
        )
        self.run_tool(
            "save_checkin",
            {"payload": {"clear_fields": ["illness", "pain", "available_minutes"]}},
            ["local_checkin"],
            message="Die Erkältung und die Knieschmerzen sind weg, und die Zeit ist wieder offen.",
        )
        saved = server.ATHLETE_DATA.checkin().list()[0]
        self.assertIsNone(saved["available_minutes"])
        self.assertEqual(saved["illness"], "")
        self.assertEqual(saved["pain"], "")
        self.assertEqual(saved["soreness"], 6)
        self.assertEqual(saved["day_form"], "Synthetic form")
        self.assertEqual(saved["notes"], "Synthetic keep")

    @covers("undo_training_change:success")
    def test_undo_is_a_bound_preview_until_explicit_confirmation(self):
        server.PLANNING_DATA.workout_library().create_template(
            {
                "name": "Synthetic undo template",
                "description": "- 30m 60% Easy",
                "duration_minutes": 30,
            }
        )
        change = server.HISTORY.change_history_service().list()[0]
        before = server.PLANNING_DATA.workout_library().list()
        result = self.run_tool(
            "undo_training_change",
            {"change_id": change["id"]},
            ["change:" + change["id"]],
            message="Das möchte ich rückgängig machen.",
        )
        self.assertEqual(result["proposed_action"]["status"], "preview")
        self.assertEqual(server.PLANNING_DATA.workout_library().list(), before)

    @staticmethod
    def seed_duplicate_pair():
        """Ingest a Wahoo ride and its Garmin copy into the canonical tables."""
        mark_tables_serving(server)
        garmin = {
            "synced_at": "2026-09-06T12:00:00+00:00",
            "activities": [
                {
                    "activityId": 7101,
                    "activityType": {"typeKey": "cycling"},
                    "startTimeLocal": "2026-09-06 10:00:00",
                    "duration": 3600.0,
                    "distance": 30000.0,
                }
            ],
        }
        with server.database_manager().unit_of_work() as db:
            ingest_wahoo(
                db,
                [
                    wahoo_row(
                        "7001", starts="2026-09-06T08:00:00.000Z", distance="30000"
                    )
                ],
            )
            canonical_ingest.ingest_garmin_payload(db, garmin, zone=ZONE)

    @covers(
        "confirm_activity_session:success",
        "split_activity_session:success",
        "merge_activity_sessions:success",
        "rename_activity_route:success",
        "delete_activity_session:success",
    )
    def test_session_tools_correct_the_bundle_and_leave_a_change_receipt(self):
        self.seed_duplicate_pair()
        sessions = server.ATHLETE_DATA.session_corrections()
        with server.database_manager().read_snapshot() as db:
            first = db.execute(
                "SELECT activity_id FROM activity_sessions WHERE state='active'"
            ).fetchone()["activity_id"]
        bundle = sessions.bundle(first)
        self.assertEqual(len(bundle["members"]), 2)
        confirmed = self.run_tool(
            "confirm_activity_session",
            {"payload": {"activity_id": first}},
            ["local_activity_session"],
            message="Bestätige diese Aktivität.",
        )
        self.assertEqual(confirmed["status"], "confirmed")
        member = next(
            m["session_id"] for m in bundle["members"] if m["session_id"] != first
        )
        split = self.run_tool(
            "split_activity_session",
            {"payload": {"activity_id": first, "member_id": member}},
            ["local_activity_session"],
            message="Trenne diese Aufzeichnung ab.",
        )
        self.assertEqual(split["status"], "split")
        self.assertIsNotNone(split["change"])
        merged = self.run_tool(
            "merge_activity_sessions",
            {"payload": {"activity_id": first, "other_id": member}},
            ["local_activity_session"],
            message="Führe die beiden Aktivitäten zusammen.",
        )
        self.assertEqual(merged["status"], "merged")
        self.assertEqual(len(sessions.bundle(first)["members"]), 2)
        # #3957: a recognised route is renamed and the session deleted locally.
        with server.database_manager().unit_of_work() as db:
            save_index(
                server.KEY_VALUE_REPOSITORY,
                db,
                {
                    "next": 2,
                    "routes": {"r1": {"name": None, "ref": ""}},
                    "sessions": {},
                },
            )
        renamed = self.run_tool(
            "rename_activity_route",
            {"payload": {"route_id": "r1", "name": "  Deichrunde "}},
            ["local_activity_session"],
            message="Nenn die Strecke Deichrunde.",
        )
        self.assertEqual(("r1", "Deichrunde"), (renamed["route_id"], renamed["label"]))
        deleted = self.run_tool(
            "delete_activity_session",
            {"payload": {"activity_id": first}},
            ["local_activity_session"],
            message="Lösch diese Aktivität.",
        )
        self.assertEqual("deleted", deleted["status"])
        with server.database_manager().read_snapshot() as db:
            self.assertEqual(
                [],
                db.execute(
                    "SELECT activity_id FROM activity_sessions WHERE state='active'"
                ).fetchall(),
            )

    @covers("clarify_coach_request:success", "cancel_coach_request:success")
    def test_clarification_and_cancellation_preserve_athlete_data(self):
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout(), self.workout("2026-09-11")]
        )
        before = self.athlete_state()

        def ask(_):
            return self.call(
                "clarify_coach_request",
                {
                    "source_message_ids": self.request([])["source_message_ids"],
                    "summary": "Eine der beiden Einheiten verschieben",
                    "question": "Die Einheit am Mittwoch oder Freitag?",
                },
            )

        result, _ = self.turn(
            "Diese Einheit bitte verschieben.",
            [ask, {"output_text": "Welche Einheit?"}],
        )
        self.assertTrue(result["awaiting_clarification"])
        self.assertIsNotNone(
            json.loads(server.key_value_service().get("coach_pending_request"))
        )
        result, _ = self.turn(
            "Lass es unverändert.",
            [
                lambda _: self.call("cancel_coach_request"),
                {"output_text": "Abgebrochen."},
            ],
        )
        self.assertEqual(result["status"], "cancelled")
        self.assertIsNone(
            json.loads(server.key_value_service().get("coach_pending_request"))
        )
        self.assertEqual(self.athlete_state(), before)

    @covers("check_provider_connection:success")
    def test_the_coach_checks_connections_and_starts_a_full_resync(self):
        # #3960: the read-only check and the full resync of Anbindungen; the
        # provider request and the background run are stubbed at their owners.
        with (
            patch.object(
                ProviderConnectionChecks,
                "check",
                autospec=True,
                return_value={"status": "success", "checked_at": "now"},
            ) as checked,
            patch.object(
                FullProviderResyncService,
                "start",
                autospec=True,
                return_value={"status": "started", "source": "garmin",
                              "operation_id": "op-1"},
            ) as resynced,
        ):  # fmt: skip
            before = self.athlete_state()
            status = self.run_tool(
                "check_provider_connection",
                {"provider": "wahoo"},
                [],
                message="Funktioniert die Wahoo-Verbindung?",
            )
            self.assertEqual(
                ("wahoo", "success"), (status["provider"], status["status"])
            )
            self.assertEqual("wahoo", checked.call_args.args[1])
            # It contacts the provider: a read-only turn the athlete did not
            # start is not offered it.
            self.assertNotIn(
                "check_provider_connection", server.STRUCTURED_READ_ONLY_TOOLS
            )
            self.assertEqual(before, self.athlete_state())
            started = self.run_tool(
                "start_provider_refresh",
                {"full_resync": True},
                ["garmin_refresh"],
                target="garmin",
                message="Mach einen vollständigen Garmin-Resync.",
            )
        self.assertEqual(
            ("started", "op-1"), (started["status"], started["operation_id"])
        )
        self.assertEqual("garmin", resynced.call_args.args[1])

    @covers(
        "start_provider_refresh:garmin",
        "start_provider_refresh:wahoo",
        "start_provider_refresh:calendar",
        "start_provider_refresh:weather",
        "get_sync_job:success",
    )
    def test_provider_reads_and_job_status_use_correct_provider(self):
        with (
            patch(
                "backend.sync.garmin_service.GarminSyncService.sync",
                return_value={"status": "ok"},
            ) as garmin_sync,
            patch(
                "backend.performance.morning_battery_service."
                "MorningBodyBatteryService.refresh"
            ),
        ):
            result = self.run_tool(
                "start_provider_refresh",
                {"days": 7},
                ["garmin_refresh"],
                target="garmin",
            )
            self.assertEqual(result["status"], "completed")
            garmin_sync.assert_called_once()
        with patch(
            "backend.sync.wahoo_sync.WahooSyncService.sync",
            return_value={"status": "ok"},
        ) as wahoo_sync:
            result = self.run_tool(
                "start_provider_refresh", {}, ["wahoo_refresh"], target="wahoo"
            )
            self.assertEqual(result["status"], "completed")
            wahoo_sync.assert_called_once()
        for provider in ("calendar", "weather"):
            result = self.run_tool(
                "start_provider_refresh",
                {},
                [provider + "_refresh"],
                target=provider,
            )
            job = self.run_tool("get_sync_job", {"job_id": result["sync_job_id"]})[
                "job"
            ]
            self.assertEqual(
                (job["provider"], job["type"], job["status"]),
                (provider, "refresh", "queued"),
            )
        self.assertTrue(
            all(
                job["type"] not in {"plan_push", "competition_push"}
                for job in server.SYNC_JOB_QUEUE.service().list()
            )
        )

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
        tools = {tool["name"] for tool in server.COACH_DIALOGUE_TOOLS}
        self.assertEqual({case.split(":")[0] for case in declared}, tools)
        for tool, required in REQUIRED_VARIANTS.items():
            self.assertLessEqual(
                {tool + ":" + variant for variant in required}, declared, tool
            )
        self.assertEqual(
            _generated(COVERAGE_DOC),
            coverage_table(),
            "Regenerate with: python tests/test_coach_tool_coverage.py --write",
        )

    def test_no_coach_tool_sends_nutrition_to_intervals(self):
        # Athlete decision (#4031): nutrition is never sent to Intervals.icu, so
        # a request to transfer it has no tool to call.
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
        for name in (
            "start_intervals_plan_sync",
            "sync_competitions",
        ):
            self.assertEqual(catalog[name]["effect"], "remote_write")
            self.assertEqual(
                catalog[name]["authorization"], "request_scope+athlete_approval"
            )
        self.assertEqual(
            catalog["apply_adaptive_replan"]["effect"], "conditional_remote_write"
        )
        self.assertEqual(
            catalog["resolve_training_sync_conflict"]["effect"],
            "conditional_remote_write",
        )
        self.assertEqual(
            catalog["start_provider_refresh"]["effect"], "provider_read_job"
        )
        self.assertEqual(catalog["apply_training_patch"]["surface"], "dialogue_only")
        self.assertIn("apply_training_changes", server.COACH_CANONICAL_TOOL_NAMES)
        self.assertEqual(catalog["apply_training_changes"]["surface"], "canonical_only")

    def test_tool_map_is_current_and_every_requirement_exists(self):
        from backend.coach.tool_specs import TOOL_SPECS

        headings = requirement_headings()
        self.assertEqual(
            [
                f"{spec.name}: {ref}"
                for spec in TOOL_SPECS
                for ref in spec.requirements
                if ref not in headings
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
                for name in (
                    "apply_training_patch",
                    "replace_training_plan",
                    "apply_training_changes",
                    "get_sync_job",
                    "clarify_coach_request",
                    "cancel_coach_request",
                )
            },
            {
                "apply_training_patch": "CoachTrainingPatchService",
                "replace_training_plan": "CoachPlanningChangeToolService",
                "apply_training_changes": "CoachPlanningChangeToolService",
                "get_sync_job": "CoachSyncToolService",
                "clarify_coach_request": "CoachClarificationService",
                "cancel_coach_request": "CoachStructuredToolExecutionService",
            },
        )

    def test_planning_tool_schemas_accept_local_start_times(self):
        tools = {tool["name"]: tool for tool in server.COACH_STRUCTURED_TOOLS}
        for name in ("stage_training_plan", "replace_training_plan"):
            workout_schema = tools[name]["parameters"]["properties"]["payload"][
                "properties"
            ]["workouts"]["items"]
            self.assertIn("starts_at_local", workout_schema["required"])
            self.assertEqual(
                workout_schema["properties"]["starts_at_local"]["type"],
                ["string", "null"],
            )
        changes_schema = tools["apply_training_changes"]["parameters"]["properties"][
            "changes"
        ]["items"]
        self.assertEqual(
            changes_schema["properties"]["starts_at_local"]["type"], "string"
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
            {"day", "day_partial", "expected_total_kcal", "carbs_g", "fuelling"},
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
                    "source": "packaging_label",
                }
            },
            ["local_nutrition_product"],
            message="Die angezeigten Angaben stimmen; speichere das Produkt lokal.",
        )
        # Saved directly with a receipt, no approval card (#2339).
        self.assertNotIn("proposed_action", saved)
        self.assertEqual(
            server.COACH_PROPOSALS.read_service().current("synthetic-session"), []
        )
        saved = saved["product"]

        self.assertEqual(saved["name"], "Synthetic cocoa whey")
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

    @covers("search_web_for_product_values:success")
    def test_web_search_returns_cited_values_and_degrades_to_unavailable(self):
        catalog = server.NUTRITION_SERVICES.meal_library_service().product_catalog
        own = catalog.save_product(
            {
                "name": "Synthetic skyr",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 63,
                "protein_g": 11,
                "carbs_g": 4,
                "fat_g": 0.2,
                "sugar_g": 4,
                "fiber_g": 0,
                "source": "manual",
            }
        )
        page = "https://example.test/skyr"
        found = {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(
                                {
                                    "products": [
                                        {
                                            "ref": 1,
                                            "values": [
                                                {
                                                    "field": "salt_g",
                                                    "value": 0.1,
                                                    "source_url": page,
                                                }
                                            ],
                                        }
                                    ]
                                }
                            ),
                            "annotations": [{"type": "url_citation", "url": page}],
                        }
                    ],
                }
            ]
        }
        client = Mock()
        sent = []

        def complete(request):
            # Through the real adapter: the wire payload out, the reply read back.
            sent.append(request_payload(request))
            return model_turn(found)

        client.complete.side_effect = complete
        with patch.object(
            openai_requests, "OpenAIResponsesClient", return_value=client
        ):
            result = self.run_tool(
                "search_web_for_product_values", {"products": [own["id"]]}
            )
            client.complete.side_effect = AppError(400, "raw provider detail")
            unavailable, _ = self.turn(
                "Suche die Werte im Web.",
                [
                    lambda _: self.call(
                        "search_web_for_product_values", {"products": [own["id"]]}
                    ),
                    {"output_text": "Synthetischer Ergebnistext."},
                ],
            )

        self.assertEqual(result["data_origin"], "web")
        self.assertEqual(
            result["products"][0]["values"],
            [{"field": "salt_g", "value": 0.1, "source_url": page}],
        )
        self.assertEqual(sent[0]["tools"], [{"type": "web_search"}])
        self.assertEqual(unavailable["status"], "completed")
        outcome = unavailable["command_receipts"][0]["result"]
        self.assertEqual(outcome["status"], "unavailable")
        self.assertNotIn("raw provider", json.dumps(outcome))
        self.assertIsNone(catalog.get_product(own["id"])["salt_g"])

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
        self.assertEqual(len(receipt["command_receipts"]), 1)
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

    @covers("push_strength_to_garmin:push", "push_strength_to_garmin:remove")
    def test_garmin_strength_push_is_bound_to_the_stored_units(self):
        # The queued push needs an SDK login; the test configures none.
        self.enterContext(
            patch("backend.sync.wiring.sdk_write_ready", return_value=True)
        )
        unit = {
            **self.workout("2026-09-10", "Synthetic strength"),
            "description": "",
            "strength_structure": [{"name": "Kniebeuge", "sets": 3, "reps": 5}],
        }
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save([unit])
        planned = next(
            row
            for row in self.state()["planned_units"]
            if row["name"] == "Synthetic strength"
        )
        local_id = planned["local_id"]
        pushed = self.run_tool(
            "push_strength_to_garmin",
            {"entries": [{"local_id": local_id, "remove": False}]},
            ["planned_unit:" + local_id, "garmin_sync"],
            target="garmin",
            remote_write=True,
            sync_scope="selected",
            message="Schick die Krafteinheit am Donnerstag an Garmin.",
        )
        removed = self.run_tool(
            "push_strength_to_garmin",
            {"entries": [{"local_id": local_id, "remove": True}]},
            ["planned_unit:" + local_id, "garmin_sync"],
            target="garmin",
            remote_write=True,
            sync_scope="selected",
            message="Entferne die Krafteinheit wieder von meiner Garmin-Uhr.",
        )
        with server.database_manager().reader() as db:
            jobs = [
                db.execute(
                    "SELECT provider, type, payload FROM sync_jobs WHERE id=?",
                    (result["sync_job_ids"][0],),
                ).fetchone()
                for result in (pushed, removed)
            ]
            payload = db.execute(
                "SELECT payload FROM planned_units WHERE local_id=?", (local_id,)
            ).fetchone()["payload"]
        self.assertEqual(
            {("garmin", "plan_push")}, {(row["provider"], row["type"]) for row in jobs}
        )
        push_entries, remove_entries = (
            json.loads(row["payload"])["entries"] for row in jobs
        )
        self.assertEqual(
            [
                {
                    "library_workout_id": local_id,
                    "expected_payload_hash": plan_push_payload_hash(payload),
                }
            ],
            push_entries,
        )
        self.assertEqual(
            [{"library_workout_id": local_id, "remove": True}], remove_entries
        )

    @covers("save_body_entry:success", "delete_body_entry:success")
    def test_the_coach_records_weight_and_body_fat_in_koerper(self):
        # #3640: the profile holds no weight or body fat; the Coach saves them
        # as Körper entries, and the pushes run only after the turn commits.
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
            replaced = self.run_tool(
                "save_body_entry",
                {
                    "kind": "weight",
                    "date": "2026-09-07",
                    "value": 80.1,
                    "replace": True,
                },
                ["local_body"],
                message="Korrigiere das Gewicht auf 80,1 kg.",
            )
            self.assertEqual(80.1, replaced["value"])
            removed = self.run_tool(
                "delete_body_entry",
                {"kind": "weight", "date": "2026-09-07"},
                ["local_body"],
                message="Lösch das Gewicht von heute.",
            )
        self.assertEqual("weight", removed["kind"])
        self.assertEqual(3, sum(1 for name, _ in pushed if name == "garmin"))
        self.assertEqual({"entries": []}, server.ATHLETE_DATA.weight_entries().read())

    @covers("save_skinfolds:success", "delete_skinfolds:success")
    def test_the_coach_records_skinfolds_with_the_dialogs_garmin_write(self):
        # #3959: as Körper's dialog, a skinfold day reaches Garmin after the
        # turn commits; Wahoo stays untouched.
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
            removed = self.run_tool(
                "delete_skinfolds",
                {"date": "2026-09-07"},
                ["local_body"],
                message="Lösch die Hautfaltenmessung von heute.",
            )
        self.assertIsNone(removed["measurement"])
        self.assertEqual(["garmin", "garmin"], [name for name, _ in pushed])

    @covers("classify_calendar_event:success")
    def test_the_coach_classifies_a_calendar_event_like_einordnen(self):
        # #3959: the event the Coach names by start and name gets the decision.
        start = "2026-09-10T18:00:00"
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "INSERT INTO external_calendar_events VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("e1", "uid-team", "Synthetic team evening", start[:10], start,
                 "2026-09-10T20:00:00", 120, 0, 1, 0, 0, 0, "updated"),
            )  # fmt: skip
        decided = self.run_tool(
            "classify_calendar_event",
            {
                "name": "Synthetic team evening",
                "start_local": start,
                "impact": "short",
            },
            ["local_calendar"],
            message="Am Teamabend nur kurz trainieren.",
        )
        self.assertEqual(
            ("short", start), (decided["impact"], decided["occurrence_start"])
        )
        self.assertNotIn("uid", decided)
        with server.database_manager().read_snapshot() as db:
            stored = db.execute(
                "SELECT uid, occurrence_start, impact FROM external_calendar_decisions"
            ).fetchall()
        self.assertEqual(
            [("uid-team", start, "short")],
            [(row["uid"], row["occurrence_start"], row["impact"]) for row in stored],
        )

    @covers(
        "save_zones:save",
        "save_zones:adopt_lt2",
        "save_zones:adopt_first_threshold",
        "delete_zones:success",
    )
    def test_the_coach_saves_and_adopts_zones_like_the_zone_editor(self):
        # #3956: the Coach saves, adopts and removes through the zone editor's
        # use cases. The estimates are fixed; their derivation is tested apart.
        estimate = FirstThresholdEstimate(
            88.0, 5, DfaQuality.GOOD, date(2026, 8, 1), date(2026, 9, 1), 2.0
        )
        lt2 = {"status": "ok", "heart_rate_bpm": 172}
        zones = server.ATHLETE_DATA.zones
        with (
            patch.object(
                FirstThresholdService,
                "_estimate",
                autospec=True,
                return_value=(estimate, lambda _day: 170.0),
            ) as first_estimate,
            patch.object(
                SecondThresholdService,
                "estimates",
                autospec=True,
                return_value={"run": {"dfa_alpha1": lt2}, "ride": {}},
            ),
        ):
            saved = self.run_tool(
                "save_zones",
                {
                    "action": "save",
                    "sport": "run",
                    "metric": "heart_rate",
                    "environment": None,
                    "percent_limits": [81, 89, 94, 100, 106],
                    "threshold": 168,
                    "maximum": 192,
                    "from_beginning": True,
                },
                ["local_zones"],
                message="Speichere meine Laufpulszonen mit Schwelle 168.",
            )
            self.assertEqual(168, saved["configuration"]["threshold"])
            # The entered threshold is replaced only on the athlete's request.
            adopted = self.run_tool(
                "save_zones",
                {
                    "action": "adopt_lt2",
                    "sport": "run",
                    "source": "dfa_alpha1",
                    "value": "heart_rate",
                    "shown": 172,
                    "replace": True,
                },
                ["local_zones"],
                message="Ersetze meine Schwelle durch die DFA-Schätzung von 172.",
            )
            # #4518: through the threshold change; its receipt names what moved
            # and leaves the undo batch to the turn.
            receipt = adopted["threshold_receipt"]
            self.assertTrue(receipt["text"].startswith("LT2 172 bpm · HF-Zonen"))
            self.assertNotIn("changes", receipt)
            self.assertNotIn("status", adopted)
            (own,) = [
                entry
                for entry in zones().read()["configurations"]
                if entry["source"] == "local" and entry["threshold"] == 172
            ]
            self.assertEqual("dfa_alpha1", own["threshold_origin"])
            # The same adoption again records nothing and shows no receipt.
            repeated = self.run_tool(
                "save_zones",
                {
                    "action": "adopt_lt2",
                    "sport": "run",
                    "source": "dfa_alpha1",
                    "value": "heart_rate",
                    "shown": 172,
                },
                ["local_zones"],
                message="Übernimm die DFA-Schätzung von 172 noch einmal.",
            )
            self.assertEqual("unchanged", repeated["status"])
            self.assertNotIn("threshold_receipt", repeated)
            # Its first-threshold adoption saves the profile: the profile lock
            # is taken before the turn's writer lease.
            self.assertIn("save_zones", PROFILE_MUTATING_TOOLS)
            first = self.run_tool(
                "save_zones",
                {"action": "adopt_first_threshold", "shown": 88.0},
                ["local_zones"],
                message="Übernimm die geschätzte erste Schwelle.",
            )
            # 88 % of 170 bpm, stored in bpm (#3915).
            self.assertEqual(
                ("150", None), (first["first_threshold_bpm"], first.get("status"))
            )
            self.assertTrue(
                first["threshold_receipt"]["text"].startswith("LT1 150 bpm")
            )
            self.assertNotIn("changes", first["threshold_receipt"])
            again = self.run_tool(
                "save_zones",
                {"action": "adopt_first_threshold", "shown": 88.0, "window_weeks": 8},
                ["local_zones"],
                message="Übernimm die geschätzte erste Schwelle.",
            )
            self.assertEqual("unchanged", again["status"])
            # The estimates row's window reaches the check: 8 weeks are 56 days (#4518).
            self.assertEqual(56, first_estimate.call_args.args[1])
        removed = self.run_tool(
            "delete_zones",
            {"key": own["key"]},
            ["local_zones"],
            message="Entferne die übernommene Schwelle wieder.",
        )
        self.assertIsNone(removed["configuration"])
        effective = [
            entry
            for entry in zones().read()["configurations"]
            if entry["source"] == "local"
        ]
        self.assertEqual([168], [entry["threshold"] for entry in effective])
        self.assertEqual(
            "150", server.ATHLETE_DATA.profile().get()["first_threshold_hr"]
        )

    @covers(
        "manage_nutrition_products:favorite",
        "manage_nutrition_products:archive",
        "manage_nutrition_products:forget",
        "manage_nutrition_products:cleanup_preview",
        "manage_nutrition_products:cleanup",
        "refresh_nutrition_products:one",
        "refresh_nutrition_products:all",
    )
    def test_the_coach_manages_products_like_produkte(self):
        # #3958: Produkte's card and list actions through the routes' use cases;
        # only the food database and the background run are stubbed.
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

        def manage(payload, message):
            return self.run_tool(
                "manage_nutrition_products",
                {"payload": payload},
                ["local_nutrition"],
                message=message,
            )

        favorite = manage(
            {"action": "favorite", "id": kept["id"], "favorite": True},
            "Markier den Skyr als Favorit.",
        )
        self.assertTrue(favorite["product"]["favorite"])
        fresh = {**food, "per_100": {"kcal": 500, "salt_g": 0.3}}
        with (
            patch.object(OpenFoodFactsClient, "product", return_value=fresh),
            patch.object(
                ProductRefreshRunner, "start", return_value={"running": True}
            ) as started,
        ):
            refreshed = self.run_tool(
                "refresh_nutrition_products",
                {"payload": {"id": food["id"]}},
                ["local_nutrition"],
                message="Prüf den Riegel online nach.",
            )
            everything = self.run_tool(
                "refresh_nutrition_products",
                {"payload": {"all": True}},
                ["local_nutrition"],
                message="Aktualisiere alle Produkte.",
            )
        self.assertEqual(0.3, refreshed["food"]["per_100"]["salt_g"])
        # Starting the background run changes nothing yet: no receipt.
        self.assertEqual(
            ({"running": True}, "unchanged"), (everything["run"], everything["status"])
        )
        started.assert_called_once_with()
        manage({"action": "forget", "id": food["id"]}, "Vergiss den Riegel.")
        self.assertIsNone(mirror.get(food["id"]))
        preview = manage(
            {"action": "cleanup_preview", "days": 30},
            "Welche Produkte würde Aufräumen löschen?",
        )
        # Never used, whatever its age; a favourite always stays.
        self.assertEqual(
            ("unchanged", [unused["id"]]),
            (preview["status"], [item["id"] for item in preview["products"]]),
        )
        cleaned = manage(
            {"action": "cleanup", "days": 30}, "Ja, lösch dieses eine Produkt."
        )
        self.assertEqual(1, cleaned["count"])
        self.assertIsNotNone(cleaned["change"])
        archived = manage(
            {"action": "archive", "id": kept["id"]}, "Archivier den Skyr."
        )
        self.assertEqual(
            ("archived", "archived"),
            (
                archived["product"]["status"],
                catalog.get_product(unused["id"])["status"],
            ),
        )

    @covers(
        "read_training_records:success",
        "save_equipment:success",
        "assign_activity_equipment:activity",
        "assign_activity_equipment:planned_unit",
        "log_equipment_maintenance:success",
        "read_nutrition:success",
        "set_equipment_rule:set",
        "set_equipment_rule:preview",
        "set_equipment_rule:apply",
    )
    def test_training_records_and_equipment_tools_use_confirmed_local_state(
        self,
    ):
        self.seed_activity()
        unit = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [
                {
                    "date": "2026-10-03",
                    "name": "Synthetic endurance",
                    "sport": "Run",
                    "description": "- 90m 60% Easy endurance",
                    "duration_minutes": 90,
                    "target": "AUTO",
                    "rationale": "Synthetic local test",
                }
            ]
        )[0]
        snapshot_seed.save_view(
            server.SYNC_PERSISTENCE.state_repository(),
            {
                "recent_activities": [
                    {
                        "id": "synthetic-run",
                        "type": "Run",
                        "name": "Synthetic run",
                        "start_date_local": "2026-09-06T10:00:00",
                        "moving_time": 1800,
                        "distance": 5000,
                    },
                ],
                "recent_wellness": [],
                "planned_workouts": [],
                "raw_provider_data": {
                    "activities": [
                        {
                            "id": "synthetic-run",
                            "type": "Run",
                            "name": "Synthetic run",
                            "start_date_local": "2026-09-06T10:00:00",
                            "moving_time": 1800,
                            "distance": 5000,
                        },
                    ]
                },
            },
        )
        before = self.athlete_state()
        records = self.run_tool("read_training_records", {})
        self.assertEqual(records["ok"], True)
        self.assertEqual(before, self.athlete_state())
        equipment = self.run_tool(
            "save_equipment",
            {
                "payload": {
                    "name": "Synthetic shoes",
                    "sport": "Run",
                    "kind": "shoes",
                    "start_date": "2026-09-01",
                    "initial_distance_km": 0,
                    "initial_hours": 0,
                }
            },
            ["local_equipment"],
            message="Lege die Laufschuhe lokal an.",
        )["equipment"]
        assigned = self.run_tool(
            "assign_activity_equipment",
            {
                "payload": {
                    "activity_id": "synthetic-run",
                    "equipment_id": equipment["id"],
                }
            },
            ["local_equipment"],
            message="Ordne die Laufschuhe dieser Einheit zu.",
        )
        self.assertEqual(assigned["assignment"]["equipment_id"], equipment["id"])
        maintenance = self.run_tool(
            "log_equipment_maintenance",
            {
                "payload": {
                    "equipment_id": equipment["id"],
                    "date": "2026-09-07",
                    "notes": "Synthetic",
                }
            },
            ["local_equipment"],
            message="Protokolliere die Wartung.",
        )
        self.assertTrue(maintenance["stored_locally"])
        self.assertTrue(self.run_tool("read_nutrition", {})["ok"])
        # #3957: a planned unit's equipment and a kind's default rule.
        planned = self.run_tool(
            "assign_activity_equipment",
            {
                "payload": {
                    "planned_unit_id": unit["id"],
                    "equipment_id": equipment["id"],
                }
            },
            ["local_equipment"],
            message="Nimm die Laufschuhe für die geplante Einheit.",
        )
        self.assertEqual(
            (unit["id"], equipment["id"]),
            (
                planned["assignment"]["planned_unit_id"],
                planned["assignment"]["equipment_id"],
            ),
        )
        rule = self.run_tool(
            "set_equipment_rule",
            {
                "payload": {
                    "action": "set",
                    "kind": "run:easy",
                    "equipment_id": equipment["id"],
                    "expected_revision": 0,
                }
            },
            ["local_equipment"],
            message="Lockere Läufe immer mit diesen Schuhen.",
        )
        self.assertEqual(1, rule["rule"]["revision"])
        preview = self.run_tool(
            "set_equipment_rule",
            {"payload": {"action": "preview", "kind": "run:easy"}},
            ["local_equipment"],
            message="Wie viele frühere Läufe wären das?",
        )
        self.assertEqual(
            ("unchanged", equipment["id"]), (preview["status"], preview["equipment_id"])
        )
        applied = self.run_tool(
            "set_equipment_rule",
            {"payload": {"action": "apply", "kind": "run:easy"}},
            ["local_equipment"],
            message="Ja, gib sie auch den früheren Läufen.",
        )
        self.assertEqual(preview["count"], applied["count"])
        # The receipt names how many earlier sessions the apply changed.
        self.assertEqual(
            "Ausrüstungsregel gespeichert (12)",
            coach_effect_label(
                {"tool": "set_equipment_rule", "result": {"ok": True, "count": 12}}
            ),
        )

    def test_every_mutating_tool_rejects_missing_user_authorization_without_effect(
        self,
    ):
        exceptions = server.STRUCTURED_READ_ONLY_TOOLS | {
            "clarify_coach_request",
            "cancel_coach_request",
        }
        for tool in server.COACH_DIALOGUE_TOOLS:
            if tool["name"] in exceptions:
                continue
            with self.subTest(tool=tool["name"]):
                before = self.athlete_state()
                result, _ = self.turn(
                    "Nur eine hypothetische Frage.",
                    [
                        lambda _, name=tool["name"]: self.call(name, {}),
                        {"output_text": "Keine Änderung."},
                    ],
                )
                self.assertEqual(result["status"], "failed")
                self.assertEqual(
                    result["command_receipts"][0]["result"]["reason"], "request_invalid"
                )
                self.assertEqual(self.athlete_state(), before)

    def test_advice_and_negation_scripts_leave_state_unchanged(self):
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save([self.workout()])
        before = self.athlete_state()
        for message in (
            "Was wäre, wenn ich Freitag laufen würde?",
            "Bitte noch nichts speichern.",
            "Nicht zu Intervals übertragen.",
        ):
            result, _ = self.turn(
                message, [{"output_text": "Synthetische Beratung ohne Werkzeugaufruf."}]
            )
            self.assertEqual(result["command_receipts"], [])
            self.assertEqual(self.athlete_state(), before)

    def test_model_misreading_negated_sync_cannot_queue_or_propose(self):
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout(sport="VirtualRide")]
        )
        before_jobs = server.SYNC_JOB_QUEUE.service().list()
        self.auto_approve_remote_proposals = False

        receipt, _ = self.turn(
            "Nicht zu Intervals übertragen.",
            [
                lambda _: self.call(
                    "start_intervals_plan_sync",
                    {},
                    ["intervals_sync", "local_plan"],
                    target="intervals",
                    remote_write=True,
                    sync_scope="all_pending",
                ),
                {
                    "output_text": "Die geplante Synchronisierung braucht deine Freigabe."
                },
            ],
        )

        # The write gate refuses the sync before it can even become a proposal.
        self.assertEqual(receipt["command_receipts"], [])
        self.assertEqual(receipt["proposed_actions"], [])
        self.assertEqual(server.SYNC_JOB_QUEUE.service().list(), before_jobs)
        proposals = server.COACH_PROPOSALS.read_service().current("synthetic-session")
        self.assertEqual(proposals, [])

    def test_all_pending_sync_binds_the_units_pending_at_the_request(self):
        # A named sync queues without a card (#2342); it binds the units pending
        # when the athlete asked, as the card did when it was created.
        first = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout(sport="VirtualRide")]
        )[0]
        self.auto_approve_remote_proposals = False
        receipt, _ = self.turn(
            "Alle offenen Einheiten synchronisieren.",
            [
                lambda _: self.call(
                    "start_intervals_plan_sync",
                    {},
                    ["intervals_sync", "local_plan"],
                    target="intervals",
                    remote_write=True,
                    sync_scope="all_pending",
                ),
                {"output_text": "Synchronisierung beauftragt."},
            ],
        )
        self.assertEqual(receipt["proposed_actions"], [])
        self.assertEqual(receipt["command_receipts"][0]["result"]["status"], "queued")
        later = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout("2026-09-11", "Added after the request", sport="VirtualRide")]
        )[0]
        jobs = server.SYNC_JOB_QUEUE.service().list()
        self.assertEqual(len(jobs), 1)
        queued = json.dumps(jobs[0], default=str)
        self.assertIn(first["id"], queued)
        self.assertNotIn(later["id"], queued)

    def test_friday_correction_retry_and_sync_keep_sunday_unchanged(self):
        units = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [
                self.workout("2026-09-11", "Synthetic Friday strength"),
                self.workout("2026-09-13", "Synthetic Sunday strength"),
            ]
        )
        friday, sunday = units[0]["id"], units[1]["id"]
        initial = self.state()
        sunday_before = next(
            u for u in initial["planned_units"] if u["local_id"] == sunday
        )
        period = {"start": "2026-09-11", "end": "2026-09-13"}
        easy_run = {
            "sport": "Run",
            "name": "Synthetic easy 8 km run",
            "description": "- 50m Z1 HR Synthetic very easy run",
            "duration_minutes": 50,
            "session_focus": "easy",
            "hr_cap": effective_caps(None)["easy"],
        }
        # The Coach switches the unit to a library template (#2379).
        template = server.PLANNING_DATA.workout_library().create_template(easy_run)
        change = {
            "local_id": friday,
            "action": "update",
            **easy_run,
            "template_id": template["id"],
            "expected_payload_hash": next(
                u["expected_payload_hash"]
                for u in initial["planned_units"]
                if u["local_id"] == friday
            ),
        }
        corrected = {}

        def repair(payload):
            self.assertEqual(self.state()["planned_units"], initial["planned_units"])
            current = json.loads(latest_tool_outputs(payload)[0]["output"])
            corrected.update(
                changes=[change], expected_revision=current["planning_revision"]
            )
            return self.call(
                "apply_training_patch",
                corrected,
                ["planned_unit:" + friday],
                period=period,
            )

        original_apply = CoachTrainingPatchService.apply
        with patch.object(
            CoachTrainingPatchService, "apply", autospec=True
        ) as patch_apply:
            patch_apply.side_effect = lambda service, *args: original_apply(
                service, *args
            )
            result, _ = self.turn(
                "Freitag lieber einen sehr lockeren 8-km-Lauf, Sonntag Kraft behalten.",
                [
                    lambda _: self.call(
                        "apply_training_patch",
                        {"changes": [change], "expected_revision": -1},
                        ["planned_unit:" + friday],
                        period=period,
                    ),
                    lambda _: self.call("read_training_state"),
                    repair,
                    lambda _: self.call(
                        "apply_training_patch",
                        corrected,
                        ["planned_unit:" + friday],
                        period=period,
                    ),
                    {"output_text": "Freitag geändert, Sonntag bleibt bestehen."},
                ],
                turn="friday-repair",
            )
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["command_receipts"][0]["resolved"])
        self.assertEqual(
            patch_apply.call_count, 2
        )  # Rejected attempt, successful write; replay is cached.
        self.assertEqual(
            self.state()["planning_revision"], initial["planning_revision"] + 1
        )
        self.assertEqual(
            next(u for u in self.state()["planned_units"] if u["local_id"] == sunday),
            sunday_before,
        )
        self.assertEqual(
            next(
                u["sport"]
                for u in self.state()["planned_units"]
                if u["local_id"] == friday
            ),
            "Run",
        )
        self.assertEqual(server.SYNC_JOB_QUEUE.service().list(), [])
        replay, model = self.turn(
            "Freitag lieber einen sehr lockeren 8-km-Lauf, Sonntag Kraft behalten.",
            [],
            turn="friday-repair",
        )
        model.assert_not_called()
        self.assertEqual(replay, compact_receipt(result))

        def sync_read_selection(payload):
            current = json.loads(latest_tool_outputs(payload)[0]["output"])
            entry = next(u for u in current["planned_units"] if u["local_id"] == friday)
            return self.call(
                "start_intervals_plan_sync",
                {
                    "entries": [
                        {
                            "library_workout_id": entry["local_id"],
                            "expected_payload_hash": entry["expected_payload_hash"],
                        }
                    ]
                },
                ["intervals_sync", "planned_unit:" + friday],
                target="intervals",
                remote_write=True,
                sync_scope="selected",
            )

        synced, _ = self.turn(
            "Bitte diese geänderte Einheit zu Intervals synchronisieren.",
            [
                lambda _: self.call("read_training_state"),
                sync_read_selection,
                {"output_text": "Synchronisierung beauftragt."},
            ],
        )
        self.assertEqual(synced["status"], "completed")
        with server.database_manager().unit_of_work() as db:
            job = db.execute(
                "SELECT payload FROM sync_jobs WHERE id=?", (synced["sync_job_ids"][0],)
            ).fetchone()
        self.assertEqual(
            [e["library_workout_id"] for e in json.loads(job["payload"])["entries"]],
            [friday],
        )
        self.assertEqual(
            next(u for u in self.state()["planned_units"] if u["local_id"] == sunday),
            sunday_before,
        )

    def test_short_answer_completes_persisted_clarification_after_an_intervening_read(
        self,
    ):
        units = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout("2026-09-09"), self.workout("2026-09-11")]
        )
        before = self.state()

        def ask(_):
            return self.call(
                "clarify_coach_request",
                {
                    "source_message_ids": self.request([])["source_message_ids"],
                    "summary": "Eine Oberkörpereinheit auf Samstag verschieben; die andere erhalten.",
                    "question": "Die erste am Mittwoch oder die zweite am Freitag?",
                },
            )

        self.turn(
            "Verschiebe eine der Oberkörpereinheiten auf Samstag.",
            [ask, {"output_text": "Welche Einheit?"}],
        )
        pending = json.loads(server.key_value_service().get("coach_pending_request"))
        self.run_tool("list_planned_workouts", message="Zeig mir die Woche nochmal.")
        self.assertEqual(
            json.loads(server.key_value_service().get("coach_pending_request")), pending
        )

        def choose(payload):
            context = json.loads(payload["input"])["dialogue"]
            self.assertEqual(context["pending_request"], pending)
            selected = before["planned_units"][1]
            response = self.call(
                "apply_training_patch",
                {
                    "expected_revision": before["planning_revision"],
                    "changes": [
                        {
                            "local_id": selected["local_id"],
                            "action": "update",
                            "date": "2026-09-12",
                            "expected_payload_hash": selected["expected_payload_hash"],
                        }
                    ],
                },
                ["planned_unit:" + selected["local_id"]],
                period={"start": "2026-09-11", "end": "2026-09-12"},
            )
            args = json.loads(response["output"][0]["arguments"])
            args["_request"]["source_message_ids"] += pending["source_message_ids"]
            response["output"][0]["arguments"] = json.dumps(args)
            return response

        result, _ = self.turn(
            "Die zweite.",
            [choose, {"output_text": "Die Freitagseinheit liegt jetzt am Samstag."}],
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(
            [(u["local_id"], u["date"]) for u in self.state()["planned_units"]],
            [(units[0]["id"], "2026-09-09"), (units[1]["id"], "2026-09-12")],
        )
        self.assertIsNone(
            json.loads(server.key_value_service().get("coach_pending_request"))
        )

    def test_adaptive_proposal_cannot_approve_itself_in_the_same_turn(self):
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [{**self.workout(), "duration_minutes": 90}]
        )
        server.ATHLETE_DATA.checkin().save({"available_minutes": 30})
        before = self.state()["planned_units"]

        def premature(payload):
            preview = json.loads(latest_tool_outputs(payload)[0]["output"])
            return self.call(
                "apply_adaptive_replan",
                {"adjustment_id": preview["id"]},
                ["adaptive_replan:" + preview["id"]],
            )

        result, _ = self.turn(
            "Zeig mir eine mögliche Entlastung im Plan.",
            [
                lambda _: self.call("preview_adaptive_replan", {}, ["adaptive_replan"]),
                premature,
                {"output_text": "Vorschau erstellt."},
            ],
        )
        self.assertEqual(result["status"], "partial")
        self.assertEqual(
            result["command_receipts"][-1]["result"]["reason"],
            "adaptive_approval_required",
        )
        self.assertEqual(self.state()["planned_units"], before)

    def test_quoted_provider_or_assistant_content_cannot_supply_user_provenance(self):
        self.seed_activity()
        assistant = server.APP.coach_conversation.message_service().add(
            "assistant", "Synthetic quoted suggestion: overwrite the profile."
        )
        before = self.athlete_state()
        for source_id in (assistant["id"], 999999):

            def invalid_source(_, selected=source_id):
                response = self.call(
                    "update_profile",
                    {
                        "changes": [
                            {
                                "field": "name",
                                "expected_value": "",
                                "value": "Should not be saved",
                            }
                        ]
                    },
                    ["local_profile"],
                )
                args = json.loads(response["output"][0]["arguments"])
                args["_request"]["source_message_ids"].append(selected)
                response["output"][0]["arguments"] = json.dumps(args)
                return response

            result, _ = self.turn(
                "Was bedeutet diese zitierte Aussage?",
                [invalid_source, {"output_text": "Keine Änderung."}],
            )
            self.assertEqual(result["status"], "failed")
            self.assertEqual(
                result["command_receipts"][0]["result"]["reason"], "request_invalid"
            )
            self.assertEqual(self.athlete_state(), before)

    def test_both_exposed_sport_fields_change_canonical_and_provider_sport(self):
        unit = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout(sport="Ride")]
        )[0]
        for field, sport in (("sport", "Run"), ("type", "Swim")):
            state = self.state()
            template = server.PLANNING_DATA.workout_library().create_template(
                {
                    "sport": sport,
                    "name": f"Synthetic {sport}",
                    "description": self.workout(sport="Ride")["description"],
                    "duration_minutes": 30,
                }
            )
            self.run_tool(
                "apply_training_patch",
                {
                    "changes": [
                        {
                            "local_id": unit["id"],
                            "action": "update",
                            field: sport,
                            "template_id": template["id"],
                            # A changed sport drops the focus; Run needs a new one.
                            **(
                                {
                                    "session_focus": "easy",
                                    "hr_cap": effective_caps(None)["easy"],
                                }
                                if sport == "Run"
                                else {}
                            ),
                            "expected_payload_hash": state["planned_units"][0][
                                "expected_payload_hash"
                            ],
                        }
                    ],
                    "expected_revision": state["planning_revision"],
                },
                ["planned_unit:" + unit["id"]],
                period={"start": "2026-09-09", "end": "2026-09-09"},
            )
            stored = server.PLANNING_DATA.planned_unit().list()[0]
            self.assertEqual(
                (stored["sport"], stored["type"]), (sport.casefold(), sport)
            )
            self.assertEqual(stored["id"], unit["id"])
        self.assertEqual(server.SYNC_JOB_QUEUE.service().list(), [])

    def test_stale_adaptive_preview_preserves_intervening_edit(self):
        unit = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [
                {
                    **self.workout(server.ATHLETE_CLOCK.now().date().isoformat()),
                    "duration_minutes": 90,
                }
            ]
        )[0]
        server.ATHLETE_DATA.checkin().save({"available_minutes": 30})
        preview = self.run_tool("preview_adaptive_replan", {}, ["adaptive_replan"])
        # The edit happens outside the Coach so the apply turn stays the first
        # athlete message after the preview.
        server.PLANNING_DATA.planned_unit().update(unit["id"], {"duration_minutes": 45})
        result = self.run_tool(
            "apply_adaptive_replan",
            {"adjustment_id": preview["id"]},
            ["adaptive_replan:" + preview["id"]],
        )
        self.assertEqual(result["updated"], 0)
        self.assertEqual(result["status"], "stale")
        self.assertEqual(
            server.PLANNING_DATA.planned_unit().list()[0]["duration_minutes"], 45
        )

    def test_invalid_arguments_and_missing_objects_do_not_partially_write(self):
        unit = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout()], plan_name="Synthetic validation plan"
        )[0]
        server.PLANNING_DATA.workout_library().create_template(
            {
                "name": "Synthetic template",
                "description": "- 30m 60% Easy",
                "duration_minutes": 30,
            }
        )
        template_id = server.PLANNING_DATA.workout_library().list()[0]["id"]
        plan_id = server.PLANNING_DATA.training_plan().list()[0]["id"]
        period = {"start": "2026-09-09", "end": "2026-09-09"}
        cases = [
            (
                "update_profile",
                {"changes": [{"field": "name", "expected_value": "", "value": None}]},
                ["local_profile"],
                {},
            ),
            (
                "manage_training_templates",
                {
                    "templates": [
                        {
                            "action": "create",
                            "name": "Must roll back",
                            "description": "Easy",
                        },
                        {"action": "invalid"},
                    ]
                },
                ["local_template"],
                {},
            ),
            ("save_checkin", {"payload": {"soreness": 11}}, ["local_checkin"], {}),
            (
                "save_checkin",
                {
                    "payload": {
                        "illness": "Synthetic cold",
                        "clear_fields": ["illness"],
                    }
                },
                ["local_checkin"],
                {},
            ),
            (
                "save_activity_feedback",
                {"payload": {"activity_id": "missing", "notes": "Synthetic"}},
                ["activity_feedback"],
                {},
            ),
            (
                "delete_activity_feedback",
                {"activity_id": ""},
                ["activity_feedback"],
                {},
            ),
            (
                "save_competition",
                {
                    "payload": {
                        "name": "Synthetic",
                        "event_date": "2026-99-99",
                        "sport": "Run",
                    }
                },
                ["local_competitions"],
                {},
            ),
            (
                "delete_competition",
                {"competition_id": "missing"},
                ["competition:missing"],
                {},
            ),
            (
                "stage_training_plan",
                {
                    "payload": {
                        "plan_name": "Invalid draft",
                        "goal": "Synthetic",
                        "workouts": [],
                    }
                },
                ["local_plan"],
                {"period": period},
            ),
            (
                "commit_training_plan",
                {"artifact_id": "missing"},
                ["artifact:missing"],
                {"period": period},
            ),
            (
                "replace_training_plan",
                {
                    "payload": {
                        "plan_name": "Invalid replacement",
                        "goal": "Synthetic",
                        "workouts": [self.workout()],
                    },
                    "expected_revision": -1,
                },
                ["local_plan"],
                {"period": period},
            ),
            (
                "apply_training_patch",
                {"workouts": [self.workout()], "expected_revision": -1},
                ["local_plan"],
                {"period": period},
            ),
            (
                "apply_workout_library_plan",
                {
                    "entries": [
                        {"library_workout_id": template_id, "date": "2026-99-99"}
                    ]
                },
                ["library_workout:" + template_id],
                {"period": period},
            ),
            (
                "update_training_plan",
                {"payload": {"plan_id": plan_id, "start_date": "invalid"}},
                ["training_plan:" + plan_id],
                {},
            ),
            ("undo_training_change", {"change_id": "missing"}, ["change:missing"], {}),
            (
                "resolve_training_sync_conflict",
                {"local_id": unit["id"], "strategy": "keep_local"},
                ["planned_unit:" + unit["id"]],
                {},
            ),
            (
                "apply_adaptive_replan",
                {"adjustment_id": "missing"},
                ["adaptive_replan:missing"],
                {},
            ),
            (
                "start_provider_refresh",
                {"days": 4000},
                ["garmin_refresh"],
                {"target": "garmin"},
            ),
            (
                "refresh_current_performance",
                {},
                ["weather_refresh"],
                {"target": "weather"},
            ),
            (
                "start_intervals_plan_sync",
                {
                    "entries": [
                        {
                            "library_workout_id": unit["id"],
                            "expected_payload_hash": "invalid",
                        }
                    ]
                },
                ["intervals_sync", "planned_unit:" + unit["id"]],
                {"target": "intervals", "remote_write": True, "sync_scope": "selected"},
            ),
            (
                "sync_competitions",
                {},
                ["intervals_sync"],
                {"target": "intervals", "remote_write": True},
            ),
        ]
        for name, args, scope, kwargs in cases:
            with self.subTest(tool=name):
                before = self.athlete_state()
                previous_auto_approval = self.auto_approve_remote_proposals
                if kwargs.get("remote_write"):
                    self.auto_approve_remote_proposals = False
                result, _ = self.turn(
                    message_for(name),
                    [
                        lambda _, n=name, a=args, s=scope, k=kwargs: self.call(
                            n, a, s, **k
                        ),
                        {"output_text": "Nicht ausgeführt."},
                    ],
                )
                self.auto_approve_remote_proposals = previous_auto_approval
                # Remote writes run without a card (#2342), so an invalid one
                # fails like any other call and writes nothing.
                self.assertEqual(result["status"], "failed")
                self.assertEqual(self.athlete_state(), before)


if __name__ == "__main__":
    if "--write" in sys.argv:
        write_generated_tables()
    else:
        unittest.main()
