"""Coach writes over MCP (#4389, mcp-desktop-interface MD4, MD5, MD12; CA20)."""

from __future__ import annotations

import json
import tempfile
import unittest
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from support import (
    canonical_backfill_stopped,
    isolated_server,
    mark_tables_serving,
    metric_export_stopped,
    reset_application_state,
    store_garmin_activities,
)
from test_feedback_session_identity import ZONE, ingest_wahoo, wahoo_row

import server
from backend import change_history
from backend.activities.route_store import save_index
from backend.canonical.first_threshold import ORIGIN_ESTIMATED, ORIGIN_MEASURED
from backend.canonical.vocabulary import (
    RemoteEntityKind,
    Sport,
    ZoneConfigurationMetric,
)
from backend.coach import mcp_snapshots, mcp_surface, mcp_writes
from backend.coach.mcp_credentials import McpCredentialStore
from backend.coach.mcp_packs import McpContextPacks
from backend.coach.mcp_snapshots import McpSnapshotStore
from backend.coach.proposal_creation import CoachProposalCreationService
from backend.coach.turn_undo import CoachTurnUndoService
from backend.coach.write_gate import MCP_AUTHORITY, check_write
from backend.db import snapshot_rows
from backend.db.remote_links import RemoteLinkRepository
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError, DatabaseBusyError
from backend.http_api.route_table import RouteRequest
from backend.nutrition.food_database import FoodDatabaseService
from backend.planning import plan_guard_service
from backend.planning.competitions import COMPETITION_EXTERNAL_PREFIX
from backend.sync import canonical_ingest
from backend.sync.competitions import CompetitionSyncReconciler
from backend.sync.reconcile import PlannedUnitSyncStateWriter

CREDENTIAL = "a1b2c3d4"
PEER = "192.168.1.30"
HEART_RATE = ZoneConfigurationMetric.HEART_RATE


def _limits(case: McpWriteTests, authority: str | None) -> mcp_writes.McpWriteLimits:
    """Limits whose store answers ``authority``; the wired illness reader stays,
    pushes are collected on the case."""
    return mcp_writes.McpWriteLimits(
        lambda _credential, _peer: authority,
        illness=case.illness,
        notify=case.pushes.append,
        cancel_queued=case.cancel_queued,
    )


def _request(scope: list[str], **extra: Any) -> dict[str, Any]:
    return {
        "target": "local",
        "summary": "Synthetic MCP request",
        "scope": scope,
        "constraints": [],
        "period": None,
        **extra,
    }


def _meal(description: str = "Synthetic pasta", kcal: int = 620) -> dict[str, Any]:
    return {
        "payload": {
            "meal_date": "2026-09-07",
            "meal_type": "lunch",
            "description": description,
            "kcal": kcal,
            "carbs_g": 80,
        },
        "_request": _request(["local_nutrition"]),
    }


class Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 9, 7, 12, tzinfo=UTC).timestamp()

    def __call__(self) -> float:
        return self.value


class McpWriteTests(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(
            self.enterContext(tempfile.TemporaryDirectory(prefix="mcp-writes-"))
        )
        self.enterContext(isolated_server(server, root))
        self.enterContext(canonical_backfill_stopped(server))
        self.enterContext(metric_export_stopped(server))
        reset_application_state(server)
        fixed = patch.object(
            server.ATHLETE_CLOCK,
            "now",
            return_value=datetime(2026, 9, 7, 12, tzinfo=UTC),
        )
        fixed.start()
        self.addCleanup(fixed.stop)
        self.clock = Clock()
        service = server.APP.coach_tool_rounds.mcp_writes()
        service._now = self.clock
        # The credential store is tested in test_mcp; here it stays valid.
        self.illness = service._limits.illness
        self.cancel_queued = service._limits.cancel_queued
        self.pushes: list[Any] = []
        self.service = service
        # Schreibend, the one writing level (#4519).
        service._limits = _limits(self, "full")

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.service.call(CREDENTIAL, PEER, name, arguments)

    def history_sources(self) -> list[str]:
        with server.database_manager().reader() as db:
            rows = db.execute("SELECT source FROM change_history").fetchall()
        return [row["source"] for row in rows]

    def test_a_local_write_runs_with_a_receipt_and_its_mcp_source(self) -> None:
        result = self.call("save_nutrition_entry", _meal())
        self.assertTrue(result["ok"], result)
        receipt = result["receipt"]
        self.assertTrue(receipt["mcp_turn_id"].startswith("mcp:"))
        self.assertTrue(receipt["labels"])
        self.assertTrue(receipt["undoable"])
        self.assertIn("mcp:" + CREDENTIAL, self.history_sources())
        turns = self.service.recent_turns()["turns"]
        self.assertEqual(turns[0]["client_turn_id"], receipt["mcp_turn_id"])
        self.assertEqual(turns[0]["credentials"], [CREDENTIAL])

    def test_the_server_sets_provenance_and_never_a_remote_write(self) -> None:
        # A full credential sets its sync fields only on its sync tools (#4402).
        for authority in ("full",):
            with self.subTest(authority=authority):
                self.service._limits = _limits(self, authority)
                arguments = _meal(f"Synthetic pasta {authority}")
                arguments["_request"] = _request(
                    ["local_nutrition"],
                    remote_write=True,
                    sync_scope="all_pending",
                    source_message_ids=[1, 2],
                )
                result = self.call("save_nutrition_entry", arguments)
                self.assertTrue(result["ok"], result)
                request = _steps(result)[-1]["request"]
                self.assertEqual(
                    request["source_message_ids"], [mcp_writes.MCP_SOURCE_MESSAGE_ID]
                )
                self.assertIs(request["remote_write"], False)
                self.assertIsNone(request["sync_scope"])

    def test_a_body_entry_is_pushed_like_the_app_and_a_replace_is_denied(self) -> None:
        body = {
            "kind": "weight",
            "date": "2026-09-07",
            "value": 80.4,
            "replace": False,
            "_request": _request(["local_body"]),
        }
        saved = self.call("save_body_entry", body)
        self.assertTrue(saved["ok"], saved)
        # MCP is the athlete's own input: the Garmin and Wahoo write is
        # scheduled as for an entry in the app (athlete, 2026-11-30, #3403/#3559).
        self.assertIn("scheduled", json.dumps(saved))
        replaced = self.call(
            "save_body_entry", {**body, "value": 80.1, "replace": True}
        )
        self.assertEqual(replaced["status"], "not_performed")
        self.assertEqual(replaced["gate_reason"], "impact_not_confirmed")
        # MCP guidance names the app, not a question in this chat.
        self.assertIn("Pacecraft-App", replaced["message"])
        self.assertNotIn("clarify_coach_request", replaced["message"])

    def test_skinfolds_are_saved_and_pushed_like_the_app(self) -> None:
        folds = {
            "date": "2026-09-07",
            "folds_mm": {"chest": 8, "abdomen": 14, "thigh": 11},
            "replace": False,
            "_request": _request(["local_body"]),
        }
        saved = self.call("save_skinfolds", folds)
        self.assertTrue(saved["ok"], saved)
        self.assertEqual(saved["remote"], "scheduled")
        replaced = self.call("save_skinfolds", {**folds, "replace": True})
        self.assertEqual(replaced["gate_reason"], "impact_not_confirmed")

    def test_body_dates_outside_the_last_30_days_are_refused(self) -> None:
        # Today is 2026-09-07: 2026-08-09 is the 30th day back, 08-08 the 31st.
        cases = {
            "2026-08-08": False,
            "2026-08-09": True,
            "2026-09-08": False,
            "not-a-date": False,
        }
        for day, allowed in cases.items():
            with self.subTest(day=day):
                result = self.call(
                    "save_body_entry",
                    {
                        "kind": "weight",
                        "date": day,
                        "value": 80.4,
                        "replace": False,
                        "_request": _request(["local_body"]),
                    },
                )
                refused = result.get("gate_reason") == "body_date_outside_window"
                self.assertEqual(refused, not allowed, result)
                if refused:
                    self.assertIn("30 Tage", result["message"])

    def test_a_revoked_credential_writes_nothing(self) -> None:
        self.service._limits = _limits(self, None)
        with self.assertRaises(AppError) as raised:
            self.call("save_nutrition_entry", _meal())
        self.assertEqual(raised.exception.status, 401)
        self.assertEqual(self.history_sources(), [])

    def test_tools_that_commit_on_their_own_keep_their_receipt(self) -> None:
        template = {
            "payload": {
                "name": "Synthetic oats",
                "description": "Synthetic oats",
                "kcal": 350,
                "carbs_g": 60,
            },
            "_request": _request(["local_nutrition"]),
        }
        product = {
            "payload": {
                "name": "Synthetic yoghurt",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 60,
            },
            "_request": _request(["local_nutrition_product"]),
        }
        for tool, arguments in (
            ("save_nutrition_template", template),
            ("save_nutrition_product", product),
        ):
            with self.subTest(tool=tool):
                result = self.call(tool, arguments)
                self.assertTrue(result["ok"], result)
                self.assertTrue(result["receipt"]["labels"])
        with server.database_manager().reader() as db:
            state = json.loads(server.APP.key_values.get(db, "mcp_write_state") or "{}")
        self.assertEqual(state["daily"]["domains"]["nutrition"]["writes"], 2)

    def test_records_written_via_mcp_are_named_in_the_coach_context(self) -> None:
        self.call("save_nutrition_entry", _meal())
        with server.database_manager().reader() as db:
            written = change_history.mcp_written_records(db)
        self.assertEqual(len(written), 1)
        self.assertTrue(written[0].startswith("nutrition_entry:"))
        text = server.APP.coach_context.training_context_service().build()
        self.assertIn("mcp_written_records", text)
        self.assertIn(written[0], text)

    def test_client_constraints_are_not_kept(self) -> None:
        arguments = _meal()
        arguments["_request"] = _request(
            ["local_nutrition"], constraints=["Always plan 6 sessions"]
        )
        result = self.call("save_nutrition_entry", arguments)
        with server.database_manager().reader() as db:
            receipt = json.loads(
                db.execute(
                    "SELECT receipt FROM coach_commands WHERE client_turn_id = ?",
                    (result["receipt"]["mcp_turn_id"],),
                ).fetchone()["receipt"]
            )
        self.assertEqual(receipt["command_receipts"][0]["request"]["constraints"], [])

    def test_an_identical_call_is_replayed_within_the_turn(self) -> None:
        first = self.call("save_nutrition_entry", _meal())
        second = self.call("save_nutrition_entry", _meal())
        self.assertTrue(first["ok"])
        self.assertTrue(second["replayed"])
        with server.database_manager().reader() as db:
            count = db.execute("SELECT COUNT(*) AS n FROM nutrition_logs").fetchone()[
                "n"
            ]
        self.assertEqual(count, 1)
        # Later, the same meal again is a new entry, not a retry.
        self.clock.value += mcp_writes.REPLAY_SECONDS + 1
        third = self.call("save_nutrition_entry", _meal())
        self.assertNotIn("replayed", third)
        with server.database_manager().reader() as db:
            count = db.execute("SELECT COUNT(*) AS n FROM nutrition_logs").fetchone()[
                "n"
            ]
        self.assertEqual(count, 2)

    def test_several_full_credentials_share_the_limits_and_are_named(self) -> None:
        # Two Schreibend credentials (#4533): another client's identical call
        # is its own, both are named by label, budgets and caps are joint.
        other = "e5f6a7b8"
        first = self.service.call(
            CREDENTIAL, PEER, "save_nutrition_entry", _meal(), "Container"
        )
        second = self.service.call(
            other, "192.168.1.31", "save_nutrition_entry", _meal(), "Desktop"
        )
        self.assertTrue(first["ok"], first)
        self.assertNotIn("replayed", second)
        self.assertEqual(
            first["receipt"]["mcp_turn_id"], second["receipt"]["mcp_turn_id"]
        )
        turn = self.service.recent_turns()["turns"][0]
        self.assertEqual(turn["credentials"], sorted([CREDENTIAL, other]))
        self.assertEqual(
            turn["credential_labels"], {CREDENTIAL: "Container", other: "Desktop"}
        )
        self.assertEqual(
            [step["credential"] for step in _steps(second)], [CREDENTIAL, other]
        )
        self.assertEqual(_state()["daily"]["domains"]["nutrition"]["writes"], 2)
        _set_state(
            {"daily": {"day": "2026-09-07", "domains": {"nutrition": {"writes": 59}}}}
        )
        self.assertTrue(self.call("save_nutrition_entry", _meal("A"))["ok"])
        denied = self.service.call(
            other, "192.168.1.31", "save_nutrition_entry", _meal("B"), "Desktop"
        )
        self.assertEqual(denied["gate_reason"], "cap_exceeded")
        now = self.clock.value
        _set_state({"full_caps": {"refresh": [now - 30, now - 20, now - 10]}})
        self.assertEqual(
            self.call("start_provider_refresh", _refresh())["status"], "queued"
        )
        capped = self.service.call(
            other, "192.168.1.31", "start_provider_refresh", _refresh(), "Desktop"
        )
        self.assertEqual(capped["gate_reason"], "cap_exceeded")

    def test_the_turn_closes_after_idle_time_and_after_its_undo(self) -> None:
        first = self.call("save_nutrition_entry", _meal("A"))["receipt"]["mcp_turn_id"]
        same = self.call("save_nutrition_entry", _meal("B"))["receipt"]["mcp_turn_id"]
        self.assertEqual(first, same)
        self.clock.value += mcp_writes.TURN_IDLE_SECONDS + 1
        later = self.call("save_nutrition_entry", _meal("C"))["receipt"]["mcp_turn_id"]
        self.assertNotEqual(first, later)
        CoachTurnUndoService(
            server.database_manager, server.APP.history.undo_service
        ).undo(later)
        after_undo = self.call("save_nutrition_entry", _meal("D"))["receipt"][
            "mcp_turn_id"
        ]
        self.assertNotEqual(later, after_undo)

    def test_the_daily_budget_holds_across_turns(self) -> None:
        def spent(domain: str, writes: int, records: int) -> None:
            daily = {
                "day": "2026-09-07",
                "domains": {domain: {"writes": writes, "records": records}},
            }
            with server.database_manager().unit_of_work() as db:
                server.APP.key_values.set(
                    db, "mcp_write_state", json.dumps({"daily": daily})
                )

        # Nutrition: 60 writes and 40 records a day (#4401).
        spent("nutrition", 60, 3)
        denied = self.call("save_nutrition_entry", _meal())
        self.assertEqual(denied["gate_reason"], "cap_exceeded")
        self.assertIn("Budget", denied["message"])
        spent("nutrition", 3, 40)
        denied = self.call("save_nutrition_entry", _meal())
        self.assertEqual(denied["gate_reason"], "impact_not_confirmed")
        # Another domain's spent budget leaves nutrition open.
        spent("planning", 20, 15)
        self.assertTrue(self.call("save_nutrition_entry", _meal())["ok"])
        with server.database_manager().reader() as db:
            use = self.service.budget_use(db)
        self.assertEqual(
            use["nutrition"],
            {"writes": 1, "write_budget": 60, "records": 1, "record_budget": 40},
        )
        self.assertEqual(use["planning"]["writes"], 20)
        # The state of an older release (one global count) starts at zero.
        with server.database_manager().unit_of_work() as db:
            server.APP.key_values.set(
                db,
                "mcp_write_state",
                json.dumps({"daily": {"day": "2026-09-07", "writes": 25}}),
            )
        self.assertTrue(self.call("save_nutrition_entry", _meal("Rice"))["ok"])
        spent("nutrition", 3, 40)
        denied = self.call("save_nutrition_entry", _meal("Bread"))
        self.assertEqual(denied["gate_reason"], "impact_not_confirmed")
        with server.database_manager().reader() as db:
            count = db.execute("SELECT COUNT(*) AS n FROM nutrition_logs").fetchone()[
                "n"
            ]
        self.assertEqual(count, 2)

    def test_a_timezone_change_never_resets_the_daily_budgets(self) -> None:
        # Fable P1 on #4525: the budgets count the UTC day. 12:00 UTC on
        # 2026-09-07 is 02:00 on 2026-09-08 at UTC+14.
        self.enterContext(
            patch.object(
                server.ATHLETE_CLOCK,
                "now",
                side_effect=lambda: datetime(2026, 9, 7, 12, tzinfo=UTC).astimezone(
                    ZoneInfo(server.APP.athlete.profile().get()["timezone"])
                ),
            )
        )
        _set_state(
            {
                "daily": {
                    "day": "2026-09-07",
                    "domains": {"nutrition": {"writes": 60, "records": 3}},
                }
            }
        )
        self.assertEqual(
            self.call("save_nutrition_entry", _meal())["gate_reason"], "cap_exceeded"
        )
        timezone = server.APP.athlete.profile().get()["timezone"]
        moved = self.call(
            "update_profile",
            {
                "changes": [
                    {
                        "field": "timezone",
                        "expected_value": timezone,
                        "value": "Pacific/Kiritimati",
                    }
                ],
                "_request": _request(["local_profile"]),
            },
        )
        self.assertTrue(moved["ok"], moved)
        self.assertEqual("2026-09-08", self.service._local_day())
        denied = self.call("save_nutrition_entry", _meal())
        self.assertEqual(denied["gate_reason"], "cap_exceeded")
        self.assertEqual(
            {"writes": 1, "records": 1}, _state()["daily"]["domains"]["profile"]
        )

    def test_thresholds_are_one_profile_write_with_their_receipt_and_undo(
        self,
    ) -> None:
        # Worked values: own percent zones at 170 bpm and an own indoor set at
        # 168 bpm; LT2 174 moves the indoor set to 168 * 174 / 170 = 172 bpm.
        # The measured LT1 is the easy cap (150, then 152 bpm).
        zones = server.APP.athlete.zones()
        percents = [80, 90, 100, 105, 999]
        for environment, threshold in ((None, 170), ("indoor", 168)):
            zones.save(
                {
                    "sport": "run",
                    "metric": "heart_rate",
                    "environment": environment,
                    "threshold": threshold,
                    "percent_limits": percents,
                    "from_beginning": True,
                }
            )
        server.APP.athlete.first_thresholds().save(Sport.RUN, 150.0, ORIGIN_MEASURED)
        before = _threshold_view()
        with patch.object(
            server.METRIC_EXPORT_RUNNER,
            "consented",
            return_value=frozenset({"threshold_hr"}),
        ):
            result = self.call(
                "update_profile",
                {
                    "changes": [
                        {"field": "name", "expected_value": "", "value": "Ada"}
                    ],
                    "thresholds": {"run": {"lt1_hr": 152, "lt2_hr": 174}},
                    "_request": _request(["local_profile"]),
                },
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(
                {
                    "text": "LT1 152 bpm · LT2 174 bpm · HF-Zonen (auch Indoor) "
                    "angepasst · Deckel 150 → 152 bpm · wird an Intervals.icu "
                    "übertragen",
                    "hints": [],
                    "previews": [],
                },
                result["threshold_receipt"],
            )
            after = _threshold_view()
            self.assertEqual("Ada", after["name"])
            self.assertEqual((152.0, ORIGIN_MEASURED), after["lt1"])
            self.assertEqual((174.0, 172.0), (after["hr"], after["indoor"]))
            (step,) = _steps(result)
            self.assertEqual(
                ["first_threshold", "profile", "zone_configuration"],
                sorted({change["entity_type"] for change in step["changes"]}),
            )
            self.assertEqual(
                {"writes": 1, "records": 1}, _state()["daily"]["domains"]["profile"]
            )
            self.assertTrue(result["receipt"]["undoable"])
            undone = _undo(result["receipt"]["mcp_turn_id"])
        # The restored LT2 is a consented field: Intervals.icu gets it too.
        self.assertIs(undone["remote_untouched"], False)
        self.assertEqual(before, _threshold_view())

    def test_a_kept_zone_preview_waits_in_zonen_und_schwellen_until_taken_over(
        self,
    ) -> None:
        # #4525 review: own bpm zones stay with LT2 174 and are previewed scaled
        # by 174 / 170: 130 -> 133, 145 -> 148, 155 -> 159, 166 -> 170; the top
        # bound stays at the own maximum of 186 bpm.
        server.APP.athlete.zones().save(
            {
                "sport": "run",
                "metric": "heart_rate",
                "threshold": 170,
                "maximum": 186,
                "limits": [130, 145, 155, 166, 186],
                "from_beginning": True,
            }
        )
        result = self.call(
            "update_profile",
            {
                "thresholds": {"run": {"lt2_hr": 174}},
                "_request": _request(["local_profile"]),
            },
        )
        (preview,) = result["threshold_receipt"]["previews"]
        text = "HF-Zonen bleiben: Z1 ≤ 130 → 133, Z2 ≤ 145 → 148, Z3 ≤ 155 → 159, Z4 ≤ 166 → 170"
        self.assertEqual(text, preview["text"])
        (waiting,) = _route("GET", "/api/zones")["threshold_previews"]
        self.assertEqual(preview, waiting)
        taken = _route("POST", "/api/thresholds/zones", {**waiting, "changes": []})
        self.assertEqual("HF-Zonen angepasst", taken["text"])
        with server.database_manager().reader() as db:
            kept = server.APP.athlete.zones().effective_on(
                db, HEART_RATE, Sport.RUN, indoor=False
            )
        self.assertEqual((133.0, 148.0, 159.0, 170.0, 186.0), kept.limits)
        self.assertEqual([], _route("GET", "/api/zones")["threshold_previews"])
        # A preview whose kept zones changed since is not shown.
        result = self.call(
            "update_profile",
            {
                "thresholds": {"run": {"lt2_hr": 178}},
                "_request": _request(["local_profile"]),
            },
        )
        self.assertEqual(
            result["threshold_receipt"]["previews"],
            _route("GET", "/api/zones")["threshold_previews"],
        )
        server.APP.athlete.zones().save(
            {
                "sport": "run",
                "metric": "heart_rate",
                "threshold": 178,
                "maximum": 186,
                "limits": [135, 150, 160, 172, 186],
            }
        )
        self.assertEqual([], _route("GET", "/api/zones")["threshold_previews"])

    def test_an_lt1_over_mcp_is_the_athletes_own_and_its_origin_stays_read_only(
        self,
    ) -> None:
        server.APP.athlete.first_thresholds().save(Sport.RUN, 148.0, ORIGIN_ESTIMATED)

        def lt1(value: float | None) -> dict[str, Any]:
            return self.call(
                "update_profile",
                {
                    "thresholds": {"run": {"lt1_hr": value}},
                    "_request": _request(["local_profile"]),
                },
            )

        # An athlete-stated value replaces the estimate as measured.
        replaced = lt1(150)
        self.assertTrue(replaced["ok"], replaced)
        self.assertEqual([], replaced["updated_fields"])
        self.assertEqual((150.0, ORIGIN_MEASURED), _threshold_view()["lt1"])
        self.assertTrue(lt1(152)["ok"])
        self.assertEqual((152.0, ORIGIN_MEASURED), _threshold_view()["lt1"])
        cleared = lt1(None)
        self.assertEqual("LT1 entfernt", cleared["threshold_receipt"]["text"])
        self.assertIsNone(_threshold_view()["lt1"][0])
        # The same value again, past the replay window, writes nothing and
        # shows no receipt.
        self.clock.value += mcp_writes.REPLAY_SECONDS + 1
        self.assertEqual("unchanged", lt1(None)["status"])
        # The LT1 is never exported: the turn's undo puts the estimate back and
        # leaves Intervals.icu alone.
        with patch.object(
            server.METRIC_EXPORT_RUNNER,
            "consented",
            return_value=frozenset({"threshold_hr"}),
        ):
            undone = _undo(cleared["receipt"]["mcp_turn_id"])
        self.assertIs(undone["remote_untouched"], True)
        self.assertEqual((148.0, ORIGIN_ESTIMATED), _threshold_view()["lt1"])
        # The origin and the legacy field stay read-only, and so does an
        # origin among the thresholds.
        for arguments in (
            {
                "changes": [
                    {
                        "field": field,
                        "expected_value": "",
                        "value": value,
                    }
                ]
            }
            for field, value in (
                ("first_threshold_origin", "estimated"),
                ("first_threshold_hr", "150"),
            )
        ):
            refused = self.call(
                "update_profile",
                {**arguments, "_request": _request(["local_profile"])},
            )
            self.assertEqual("tool_arguments_invalid", refused["reason"], refused)
        refused = self.call(
            "update_profile",
            {
                "thresholds": {"run": {"lt1_hr": 150, "lt1_origin": "estimated"}},
                "_request": _request(["local_profile"]),
            },
        )
        self.assertIs(refused["ok"], False)
        self.assertEqual((148.0, ORIGIN_ESTIMATED), _threshold_view()["lt1"])

    def test_zones_are_saved_and_tracked_and_a_replace_stays_in_the_app(
        self,
    ) -> None:
        zones = {
            "action": "save",
            "sport": "run",
            "metric": "heart_rate",
            "threshold": 170,
            "percent_limits": [80, 90, 100, 105, 999],
            "from_beginning": True,
            "_request": _request(["local_zones"]),
        }
        with patch.object(
            server.METRIC_EXPORT_RUNNER,
            "consented",
            return_value=frozenset({"threshold_hr"}),
        ):
            saved = self.call("save_zones", zones)
        self.assertTrue(saved["ok"], saved)
        self.assertEqual("wird an Intervals.icu übertragen", saved["export"])
        self.assertTrue(saved["receipt"]["undoable"])
        (step,) = _steps(saved)
        self.assertEqual(
            ["zone_configuration"],
            [change["entity_type"] for change in step["changes"]],
        )
        self.assertEqual(170.0, _threshold_view()["hr"])
        self.assertEqual(
            {"writes": 1, "records": 1}, _state()["daily"]["domains"]["profile"]
        )
        # Without a consented field the receipt names no export.
        self.assertNotIn("export", self.call("save_zones", {**zones, "threshold": 172}))
        # Replacing a measured or entered value is a delete MCP never confirms.
        replaced = self.call(
            "save_zones",
            {
                "action": "adopt_first_threshold",
                "shown": 88,
                "replace": True,
                "_request": _request(["local_zones"]),
            },
        )
        self.assertEqual("impact_not_confirmed", replaced["gate_reason"])
        self.assertEqual(172.0, _threshold_view()["hr"])

    def test_equipment_is_kept_over_mcp_and_retiring_it_stays_in_the_app(self) -> None:
        # #4594: create, edit, assign and maintain run as the profile domain's
        # budgeted writes with receipt and undo; archiving is a delete, which
        # no MCP credential confirms.
        store_garmin_activities(
            server,
            [
                {
                    "activityId": "synthetic-run",
                    "activityName": "Synthetic run",
                    "activityType": {"typeKey": "running"},
                    "startTimeLocal": "2026-09-06 10:00:00",
                    "duration": 1800.0,
                    "distance": 5000.0,
                }
            ],
        )
        request = _request(["local_equipment"])
        shoes = {
            "name": "Synthetic shoes",
            "sport": "Run",
            "kind": "shoes",
            "start_date": "2026-09-01",
            "initial_distance_km": 0,
            "initial_hours": 0,
        }
        created = self.call("save_equipment", {"payload": shoes, "_request": request})
        self.assertTrue(created["ok"], created)
        self.assertTrue(created["receipt"]["undoable"])
        item = created["equipment"]
        edited = self.call(
            "save_equipment",
            {
                "payload": {
                    **shoes,
                    "id": item["id"],
                    "expected_revision": item["revision"],
                    "name": "Synthetic shoes 2",
                },
                "_request": request,
            },
        )
        self.assertTrue(edited["ok"], edited)
        assigned = self.call(
            "assign_activity_equipment",
            {
                "payload": {
                    "activity_id": "synthetic-run",
                    "equipment_id": item["id"],
                },
                "_request": request,
            },
        )
        self.assertTrue(assigned["ok"], assigned)
        self.assertEqual(item["id"], assigned["assignment"]["equipment_id"])
        maintained = self.call(
            "log_equipment_maintenance",
            {
                "payload": {
                    "equipment_id": item["id"],
                    "date": "2026-09-07",
                    "notes": "Synthetic",
                },
                "_request": request,
            },
        )
        self.assertTrue(maintained["ok"], maintained)
        for result in (created, edited, assigned, maintained):
            self.assertTrue(result["receipt"]["labels"])
            self.assertTrue(result["receipt"]["undoable"])
        self.assertEqual(
            {"writes": 4, "records": 4}, _state()["daily"]["domains"]["profile"]
        )
        self.assertEqual(
            4, self.history_sources().count("mcp:" + CREDENTIAL), self.history_sources()
        )
        # Retiring is a delete: denied whatever the spelling, nothing written.
        for payload in (
            {"status": "archived"},
            {"status": " Archived "},
            {"action": "delete"},
        ):
            with self.subTest(payload=payload):
                denied = self.call(
                    "save_equipment",
                    {
                        "payload": {
                            **shoes,
                            "id": item["id"],
                            "expected_revision": item["revision"] + 1,
                            **payload,
                        },
                        "_request": request,
                    },
                )
                self.assertEqual("impact_not_confirmed", denied["gate_reason"])
        self.assertEqual(
            {"writes": 4, "records": 4}, _state()["daily"]["domains"]["profile"]
        )
        # The same values again record nothing and leave the turn undoable.
        again = self.call(
            "save_equipment",
            {
                "payload": {
                    **shoes,
                    "id": item["id"],
                    "expected_revision": edited["equipment"]["revision"],
                    "name": "Synthetic shoes 2",
                },
                "_request": request,
            },
        )
        self.assertEqual("unchanged", again.get("status"), again)
        self.assertTrue(
            self.call("save_nutrition_entry", _meal())["receipt"]["undoable"]
        )
        # An edit naming no status never un-retires an item the app retired.
        old = server.ATHLETE_DATA.equipment().save({**shoes, "name": "Old shoes"})
        retired = server.ATHLETE_DATA.equipment().save(
            {
                **shoes,
                "id": old["equipment"]["id"],
                "expected_revision": 1,
                "status": "archived",
            }
        )["equipment"]
        kept = self.call(
            "save_equipment",
            {
                "payload": {
                    **shoes,
                    "id": retired["id"],
                    "expected_revision": retired["revision"],
                    "name": "Old shoes 2",
                },
                "_request": request,
            },
        )
        self.assertEqual("archived", kept["equipment"]["status"])
        # A default rule, applied to earlier sessions or not, is not offered.
        for action in ("set", "apply"):
            rule = self.call(
                "set_equipment_rule",
                {"payload": {"action": action, "kind": "run"}, "_request": request},
            )
            self.assertFalse(rule["ok"], action)

    def test_product_gaps_fill_as_one_capped_bulk_that_undoes_from_its_snapshot(
        self,
    ) -> None:
        # #4595: two or more products are one bulk of the shared cap; only empty
        # fields change, and the whole-turn undo restores the rows it read.
        ids = []
        for name, kcal in (("Synthetic skyr", 60), ("Synthetic oats", 350)):
            saved = self.call(
                "save_nutrition_product",
                {
                    "payload": {
                        "name": name,
                        "basis_amount": 100,
                        "basis_unit": "g",
                        "kcal": kcal,
                    },
                    "_request": _request(["local_nutrition_product"]),
                },
            )
            self.assertTrue(saved["ok"], saved)
            ids.append(saved["product"]["id"])

        def fill(products: list[dict[str, Any]]) -> dict[str, Any]:
            return self.call(
                "fill_nutrition_product_gaps",
                {"products": products, "_request": _request(["local_nutrition_gaps"])},
            )

        def rows() -> dict[str, dict[str, Any]]:
            with server.database_manager().reader() as db:
                return {
                    row["id"]: dict(row)
                    for row in db.execute("SELECT * FROM nutrition_products")
                }

        before = rows()
        filled = fill(
            [
                {
                    "id": ids[0],
                    "values": {"kcal": 999, "protein_g": 10},
                    "origin": "manual",
                },
                {"id": ids[1], "values": {"carbs_g": 60}, "origin": "manual"},
            ]
        )
        self.assertTrue(filled["ok"], filled)
        self.assertTrue(filled["receipt"]["undoable"])
        after = rows()
        # The known kcal stays; only the empty fields are written.
        self.assertEqual(60, after[ids[0]]["kcal"])
        self.assertEqual(
            (10, 60), (after[ids[0]]["protein_g"], after[ids[1]]["carbs_g"])
        )
        # One bulk: one write and no counted records of the nutrition budget.
        domains = _state()["daily"]["domains"]["nutrition"]
        self.assertEqual({"writes": 3, "records": 2}, domains)
        # A bulk keeps a turn of its own with its snapshot.
        self.assertTrue(self.service.recent_turns()["turns"][0]["undoable"])
        self.assertEqual("undone", _undo(filled["receipt"]["mcp_turn_id"])["status"])
        self.assertEqual(before, rows())
        # The rolling cap of bulk calls is shared; the fourth is denied.
        for index in range(2):
            again = fill(
                [
                    {"id": ids[0], "values": {"fat_g": index + 1}, "origin": "manual"},
                    {"id": ids[1], "values": {"fat_g": 1}, "origin": "manual"},
                ]
            )
            self.assertTrue(again["ok"], again)
            _undo(again["receipt"]["mcp_turn_id"])
        self.assertEqual(
            "cap_exceeded",
            fill(
                [
                    {"id": ids[0], "values": {"fat_g": 3}, "origin": "manual"},
                    {"id": ids[1], "values": {"fat_g": 2}, "origin": "manual"},
                ]
            )["gate_reason"],
        )

    def test_a_second_product_within_the_open_turn_is_a_bulk_too(self) -> None:
        # The tool's threshold counts per turn: the first single fill is an
        # ordinary write, the next one for another product a bulk (#4595).
        ids = []
        for name in ("Synthetic skyr", "Synthetic oats"):
            saved = self.call(
                "save_nutrition_product",
                {
                    "payload": {
                        "name": name,
                        "basis_amount": 100,
                        "basis_unit": "g",
                        "kcal": 60,
                    },
                    "_request": _request(["local_nutrition_product"]),
                },
            )
            ids.append(saved["product"]["id"])
        turns = []
        for product in ids:
            result = self.call(
                "fill_nutrition_product_gaps",
                {
                    "products": [
                        {"id": product, "values": {"fat_g": 1}, "origin": "manual"}
                    ],
                    "_request": _request(["local_nutrition_gaps"]),
                },
            )
            self.assertTrue(result["ok"], result)
            turns.append(result["receipt"]["mcp_turn_id"])
        # The bulk runs in a turn of its own, with its undo snapshot.
        self.assertNotEqual(turns[0], turns[1])
        self.assertEqual("undone", _undo(turns[1])["status"])

    def test_only_the_favorite_action_of_the_product_tool_is_offered(self) -> None:
        saved = self.call(
            "save_nutrition_product",
            {
                "payload": {
                    "name": "Synthetic skyr",
                    "basis_amount": 100,
                    "basis_unit": "g",
                    "kcal": 60,
                },
                "_request": _request(["local_nutrition_product"]),
            },
        )
        product = saved["product"]["id"]
        favorite = self.call(
            "manage_nutrition_products",
            {
                "payload": {"action": "favorite", "id": product, "favorite": True},
                "_request": _request(["local_nutrition"]),
            },
        )
        self.assertTrue(favorite["ok"], favorite)
        self.assertTrue(favorite["receipt"]["labels"])
        for action in ("archive", "forget", "cleanup_preview", "cleanup", "Favorite2"):
            with self.subTest(action=action):
                denied = self.call(
                    "manage_nutrition_products",
                    {
                        "payload": {"action": action, "id": product, "days": 30},
                        "_request": _request(["local_nutrition"]),
                    },
                )
                self.assertEqual("impact_not_confirmed", denied["gate_reason"])
        with server.database_manager().reader() as db:
            row = db.execute(
                "SELECT status, favorite FROM nutrition_products WHERE id=?",
                (product,),
            ).fetchone()
        self.assertEqual(("active", 1), (row["status"], row["favorite"]))

    def test_a_calendar_event_is_classified_but_its_decision_is_never_cleared(
        self,
    ) -> None:
        # #4596: Einordnen is a planning write with a receipt; null and a
        # series remove decisions, which stays in the app.
        start = "2026-09-10T18:00:00"
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "INSERT INTO external_calendar_events VALUES "
                "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("e1", "uid-team", "Synthetic team evening", start[:10], start,
                 "2026-09-10T20:00:00", 120, 0, 1, 0, 0, 0, "updated"),
            )  # fmt: skip

        def classify(impact: str | None) -> dict[str, Any]:
            return self.call(
                "classify_calendar_event",
                {
                    "name": "Synthetic team evening",
                    "start_local": start,
                    "impact": impact,
                    "_request": _request(["local_calendar"]),
                },
            )

        def stored() -> list[Any]:
            with server.database_manager().reader() as db:
                return [
                    (row["uid"], row["impact"])
                    for row in db.execute(
                        "SELECT uid, impact FROM external_calendar_decisions"
                    )
                ]

        decided = classify("short")
        self.assertTrue(decided["ok"], decided)
        self.assertTrue(decided["receipt"]["labels"])
        self.assertEqual([("uid-team", "short")], stored())
        self.assertEqual(
            {"writes": 1, "records": 1}, _state()["daily"]["domains"]["planning"]
        )
        cleared = classify(None)
        self.assertEqual("impact_not_confirmed", cleared["gate_reason"])
        # A series decision would delete the event's occurrence decisions.
        series = self.call(
            "classify_calendar_event",
            {
                "name": "Synthetic team evening",
                "start_local": start,
                "impact": "none",
                "series": True,
                "_request": _request(["local_calendar"]),
            },
        )
        self.assertEqual("impact_not_confirmed", series["gate_reason"])
        self.assertEqual([("uid-team", "short")], stored())

    def test_sessions_are_split_merged_and_a_route_renamed_without_a_delete(
        self,
    ) -> None:
        # #4596: the bundle of a double-recorded ride is split and merged back,
        # a recognised route is renamed; deleting a session stays in the app.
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
        sessions = server.ATHLETE_DATA.session_corrections()
        with server.database_manager().read_snapshot() as db:
            first = db.execute(
                "SELECT activity_id FROM activity_sessions WHERE state='active'"
            ).fetchone()["activity_id"]

        def members() -> list[dict[str, Any]]:
            return (sessions.bundle(first) or {})["members"]

        member = next(m["session_id"] for m in members() if m["session_id"] != first)
        request = _request(["local_activity_session"])
        split = self.call(
            "split_activity_session",
            {
                "payload": {"activity_id": first, "member_id": member},
                "_request": request,
            },
        )
        self.assertEqual("split", split["status"], split)
        self.assertTrue(split["receipt"]["undoable"])
        merged = self.call(
            "merge_activity_sessions",
            {
                "payload": {"activity_id": first, "other_id": member},
                "_request": request,
            },
        )
        self.assertEqual("merged", merged["status"], merged)
        self.assertTrue(merged["receipt"]["undoable"])
        self.assertEqual(2, len(members()))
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
        renamed = self.call(
            "rename_activity_route",
            {
                "payload": {"route_id": "r1", "name": " Deichrunde "},
                "_request": request,
            },
        )
        self.assertEqual(("r1", "Deichrunde"), (renamed["route_id"], renamed["label"]))
        self.assertTrue(renamed["receipt"]["labels"])
        # Deleting a session stays in the app and writes nothing.
        deleted = self.call(
            "delete_activity_session",
            {"payload": {"activity_id": first}, "_request": request},
        )
        self.assertFalse(deleted["ok"])
        self.assertEqual(
            {"writes": 3, "records": 3}, _state()["daily"]["domains"]["profile"]
        )
        self.assertEqual(2, len(members()))

    def test_a_credential_undoes_its_own_change_with_a_bound_preview(self) -> None:
        # #4597: preview, then apply with the preview's hash; only an own,
        # non-creation change of its record's latest state.
        saved = self.call("save_nutrition_entry", _meal("Synthetic pasta"))
        meal = saved["entry"]["id"]
        edited = self.call(
            "update_nutrition_entry",
            {
                "id": meal,
                "changes": {"description": "Synthetic risotto"},
                "_request": _request(["local_nutrition"]),
            },
        )
        self.assertTrue(edited["ok"], edited)
        history = {
            row["id"]: row for row in server.APP.history.change_history_service().list()
        }
        # Every entry reads as a line for the client.
        self.assertTrue(all(row["line"] for row in history.values()))
        (update,) = [row for row in history.values() if row["action"] == "update"]
        (creation,) = [row for row in history.values() if row["action"] == "create"]

        def undo(change: dict[str, Any], **extra: Any) -> dict[str, Any]:
            return self.call(
                "undo_training_change",
                {
                    "change_id": change["id"],
                    "_request": _request([f"change:{change['id']}"]),
                    **extra,
                },
            )

        preview = undo(update)
        self.assertEqual("preview", preview["status"], preview)
        self.assertNotIn("proposed_action", preview)
        # A blind apply, a wrong digest and a creation are refused, nothing changes.
        for arguments in ({"apply": True}, {"apply": True, "confirm": "x"}):
            refused = undo(update, **arguments)
            self.assertEqual("mcp_undo_not_previewed", refused["reason"], refused)
        # A stale creation is refused as any stale change; a fresh one is a
        # creation, which stays in the app.
        self.assertFalse(undo(creation, apply=True)["ok"])
        fresh = self.call("save_nutrition_entry", _meal("Fresh meal"))
        (newest,) = [
            row
            for row in server.APP.history.change_history_service().list()
            if row["entity_id"] == fresh["entry"]["id"]
        ]
        self.assertEqual("mcp_undo_creation", undo(newest)["reason"])
        applied = undo(update, apply=True, confirm=preview["confirm"])
        self.assertEqual("undone", applied["status"], applied)
        with server.database_manager().reader() as db:
            description = db.execute(
                "SELECT description FROM nutrition_logs WHERE id=?", (meal,)
            ).fetchone()["description"]
        self.assertEqual("Synthetic pasta", description)
        # An undone change cannot be undone again (after the replay window of
        # a client retry), and another credential's change is foreign.
        self.clock.value += 300
        self.assertFalse(undo(update, apply=True, confirm=preview["confirm"])["ok"])
        other = self.service.call(
            "e5f6a7b8",
            "192.168.1.31",
            "save_nutrition_entry",
            _meal("Other"),
            "Desktop",
        )
        self.assertTrue(other["ok"], other)
        foreign = self.service.call(
            CREDENTIAL,
            PEER,
            "undo_training_change",
            {
                "change_id": _steps(other)[-1]["changes"][0]["id"],
                "_request": _request(
                    [f"change:{_steps(other)[-1]['changes'][0]['id']}"]
                ),
            },
        )
        self.assertFalse(foreign["ok"], foreign)

    def test_a_credential_undoes_its_own_tracked_turn_with_a_bound_preview(
        self,
    ) -> None:
        # #4597: the turn needs every write tracked, only its own steps and no
        # record it created (undoing that would delete it).
        created = self.call("save_nutrition_entry", _meal("Synthetic pasta"))
        meal = created["entry"]["id"]
        turn = created["receipt"]["mcp_turn_id"]

        def undo(**extra: Any) -> dict[str, Any]:
            return self.call(
                "undo_training_change",
                {"turn_id": turn, "_request": _request([]), **extra},
            )

        self.assertEqual("mcp_undo_creation", undo()["reason"])

        def edit(description: str, credential: str = CREDENTIAL) -> dict[str, Any]:
            return self.service.call(
                credential,
                PEER,
                "update_nutrition_entry",
                {
                    "id": meal,
                    "changes": {"description": description},
                    "_request": _request(["local_nutrition"]),
                },
            )

        def description() -> str:
            with server.database_manager().reader() as db:
                return db.execute(
                    "SELECT description FROM nutrition_logs WHERE id=?", (meal,)
                ).fetchone()["description"]

        self.clock.value += 4000
        edited = edit("Synthetic risotto")
        turn = edited["receipt"]["mcp_turn_id"]
        preview = undo()
        self.assertEqual("preview", preview["status"], preview)
        self.assertTrue(preview["labels"])
        # A blind apply and a wrong digest are refused; nothing changes.
        for arguments in ({"apply": True}, {"apply": True, "confirm": "x"}):
            self.assertEqual("mcp_undo_not_previewed", undo(**arguments)["reason"])
        self.assertEqual("Synthetic risotto", description())
        # An unchanged turn keeps its digest; an own write in it changes the
        # digest, so the earlier one no longer applies.
        self.assertEqual(preview["confirm"], undo()["confirm"])
        self.assertTrue(edit("Synthetic later")["ok"])
        later = undo()
        self.assertNotEqual(preview["confirm"], later["confirm"])
        self.assertEqual(
            "mcp_undo_not_previewed",
            undo(apply=True, confirm=preview["confirm"])["reason"],
        )
        preview = later
        undone = undo(apply=True, confirm=preview["confirm"])
        self.assertEqual("undone", undone["status"], undone)
        self.assertEqual("Synthetic pasta", description())
        # Once undone it stays so, and the undo has a receipt of its own turn.
        self.clock.value += 300
        self.assertEqual(
            "mcp_undo_done", undo(apply=True, confirm=preview["confirm"])["reason"]
        )
        self.assertNotEqual(turn, undone["receipt"]["mcp_turn_id"])
        # A turn another credential wrote in stays in the app.
        self.clock.value += 4000
        turn = edit("Synthetic again")["receipt"]["mcp_turn_id"]
        edit("Synthetic other", "e5f6a7b8")
        self.assertEqual("mcp_undo_foreign", undo()["reason"])
        # A turn with an untracked write (skinfolds reach Garmin) has no undo.
        self.clock.value += 4000
        skinfolds = self.call(
            "save_skinfolds",
            {
                "date": "2026-09-06",
                "folds_mm": {"chest": 8, "abdomen": 14, "thigh": 11},
                "_request": _request(["local_body"]),
            },
        )
        turn = skinfolds["receipt"]["mcp_turn_id"]
        self.assertEqual("mcp_undo_untracked", undo()["reason"])

    def test_an_undo_is_possible_in_a_full_turn_and_never_ends_an_illness(
        self,
    ) -> None:
        meal = self.call("save_nutrition_entry", _meal("Synthetic pasta"))["entry"][
            "id"
        ]
        edited = self.call(
            "update_nutrition_entry",
            {
                "id": meal,
                "changes": {"description": "Synthetic risotto"},
                "_request": _request(["local_nutrition"]),
            },
        )
        (change,) = [
            row
            for row in server.APP.history.change_history_service().list()
            if row["action"] == "update"
        ]
        # Seven more records fill the turn; an undo counts none and still runs.
        for index in range(5):
            self.assertTrue(
                self.call("save_nutrition_entry", _meal(f"Fill {index}"))["ok"]
            )
        blocked = self.call("save_nutrition_entry", _meal("One too many"))
        self.assertEqual("impact_not_confirmed", blocked["gate_reason"])

        def undo(**extra: Any) -> dict[str, Any]:
            return self.call(
                "undo_training_change",
                {
                    "change_id": change["id"],
                    "_request": _request([f"change:{change['id']}"]),
                    **extra,
                },
            )

        preview = undo()
        self.assertEqual("preview", preview["status"], preview)
        applied = undo(apply=True, confirm=preview["confirm"])
        self.assertEqual("undone", applied["status"], applied)
        self.assertTrue(edited["ok"])
        # An undo of a check-in edit that added an illness is refused.
        self.clock.value += 4000

        def checkin(**payload: Any) -> dict[str, Any]:
            return self.call(
                "save_checkin",
                {
                    "payload": {"checkin_date": "2026-09-07", **payload},
                    "_request": _request(["local_checkin"]),
                },
            )

        self.assertTrue(checkin(stress=4)["ok"])
        self.assertTrue(checkin(illness="Erkältung")["ok"])
        (change,) = [
            row
            for row in server.APP.history.change_history_service().list()
            if row["entity_type"] == "checkin" and row["action"] == "update"
        ]
        self.clock.value += 300
        preview = undo()
        refused = undo(apply=True, confirm=preview["confirm"])
        self.assertEqual("illness_clear_denied", refused["reason"], refused)
        self.assertEqual("Erkältung", _checkin_illness())

    def test_an_illness_finding_is_never_overridden_over_mcp(self) -> None:
        seen = []
        execution = self.service._execution
        original = execution.execute

        def spy(*args: Any, **kwargs: Any) -> Any:
            confirm = plan_guard_service._ILLNESS_CONFIRMATION.get()
            seen.append(confirm() if confirm else None)
            return original(*args, **kwargs)

        with patch.object(execution, "execute", side_effect=spy):
            self.call("save_nutrition_entry", _meal())
        self.assertEqual(seen, [False])

    def test_a_failed_write_answers_the_coach_failure_and_keeps_its_step(self) -> None:
        broken = _meal()
        broken["payload"]["kcal"] = -5
        result = self.call("save_nutrition_entry", broken)
        self.assertIs(result["ok"], False)
        self.assertIn("reason", result)
        with server.database_manager().reader() as db:
            state = json.loads(server.APP.key_values.get(db, "mcp_write_state") or "{}")
            row = db.execute(
                "SELECT receipt FROM coach_commands WHERE client_turn_id = ?",
                (state["turn_id"],),
            ).fetchone()
        steps = json.loads(row["receipt"])["command_receipts"]
        self.assertIs(steps[-1]["result"]["ok"], False)
        self.assertEqual(
            state["daily"]["domains"]["nutrition"], {"writes": 1, "records": 0}
        )

    def test_a_write_after_a_concurrent_undo_opens_a_new_turn(self) -> None:
        first = self.call("save_nutrition_entry", _meal("A"))["receipt"]["mcp_turn_id"]
        with server.database_manager().reader() as db:
            stale = self.service._open_turn(db, self.service._state(db))
        CoachTurnUndoService(
            server.database_manager, server.APP.history.undo_service
        ).undo(first)
        with patch.object(self.service, "_open_turn", return_value=stale):
            later = self.call("save_nutrition_entry", _meal("B"))["receipt"]
        self.assertNotEqual(later["mcp_turn_id"], first)
        undone = next(
            turn
            for turn in self.service.recent_turns()["turns"]
            if turn["client_turn_id"] == first
        )
        self.assertTrue(undone["undone_at"])

    def test_the_meal_logging_skill_path_prefers_the_saved_product(self) -> None:
        # #4465: the skill, its pack, the lookup and the write, on the fixture.
        skill = mcp_surface.read_skill_file("skill://meal-logging/SKILL.md")["text"]
        self.assertIn("is not the same as reading that list", skill)
        catalog = server.NUTRITION_SERVICES.meal_library_service().product_catalog
        nutrients = {"basis_amount": 100, "basis_unit": "g", "source": "manual"}
        tomatoes = catalog.save_product(
            {"name": "Gehackte Tomaten in Tomatensaft", "kcal": 24, **nutrients}
        )
        oats = catalog.save_product(
            {"name": "Bio Hafer Flocken kernig", "kcal": 372, **nutrients}
        )
        catalog.save_product({"name": "Gehackte Zwiebeln", "kcal": 40, **nutrients})
        reads = server.APP.coach_read_tools.read_service
        surface = mcp_surface.McpCoachSurface(
            lambda: server.APP.coach_dialogue_tools,
            reads,
            packs=lambda: McpContextPacks(reads, lambda: date(2026, 9, 7)),
        )
        pack = surface.call("full", "read_context_pack", {"task": "meals"})
        listed = {p["id"] for p in pack["facts"]["diary"]["products"]}
        self.assertTrue({tomatoes["id"], oats["id"]} <= listed)
        with patch.object(FoodDatabaseService, "lookup") as external:
            found = self.call(
                "lookup_food", {"queries": ["Gehackte Tomaten Dose", "Tomaten Glas"]}
            )
            external.assert_not_called()
        for result in found["results"]:
            self.assertEqual("local_hit", result["lookup_outcome"])
            self.assertEqual(tomatoes["id"], result["foods"][0]["id"])
            self.assertEqual("all", result["foods"][0]["local_match"])
        # Several external hits of different energy density come marked.
        hits = [
            {
                "id": f"yazio:{n}",
                "name": "Linsen",
                "basis_unit": "g",
                "per_100": {"kcal": k},
            }
            for n, k in enumerate((352, 116, 120, 95, 340, 110))
        ]
        with patch.object(
            FoodDatabaseService, "lookup", return_value={"ok": True, "foods": hits}
        ):
            lentils = self.call("lookup_food", {"query": "Linsen", "source": "yazio"})
        self.assertIs(True, lentils["ambiguous"])
        # An external component logged although a saved product holds its words.
        meal = _meal("Porridge")
        meal["payload"]["components"] = [
            {"kind": "database", "food_id": "bls:C133000", "amount": 50, "unit": "g"}
        ]
        for key in ("kcal", "carbs_g"):
            del meal["payload"][key]
        saved = self.call("save_nutrition_entry", meal)
        self.assertTrue(saved["ok"], saved)
        self.assertEqual(
            [
                {
                    "component": "Hafer Flocken",
                    "saved_products": [{"id": oats["id"], "name": oats["name"]}],
                }
            ],
            saved["saved_products_available"],
        )
        self.assertIn("update_nutrition_entry", saved["notice"])
        # A meal of saved products and an estimate carries no notice.
        plain = self.call("save_nutrition_entry", _meal("Synthetic pasta"))
        self.assertNotIn("saved_products_available", plain)
        # A busy database after the write loses the notice, never the meal.
        meal["payload"]["description"] = "Porridge again"
        with patch.object(
            type(catalog), "ranked_products", side_effect=DatabaseBusyError("busy")
        ):
            again = self.call("save_nutrition_entry", meal)
        self.assertTrue(again["ok"], again)
        self.assertNotIn("saved_products_available", again)

    def test_external_food_calls_are_limited_per_hour(self) -> None:
        food = [self.service._rate_limited("lookup_food") for _ in range(31)]
        self.assertEqual(food.count(False), 30)
        self.assertTrue(food[-1])
        # calculate_food_nutrition shares the food budget.
        self.assertTrue(self.service._rate_limited("calculate_food_nutrition"))
        self.assertFalse(self.service._rate_limited("save_checkin"))
        self.clock.value += 3601
        self.assertFalse(self.service._rate_limited("lookup_food"))
        with self.assertRaises(AppError):
            self.service._limits.calls["food"] = [self.clock.value] * 30
            self.call("lookup_food", {"query": "Hafer"})

    def test_a_full_resync_is_denied(self) -> None:
        decision = check_write(
            "start_provider_refresh",
            MCP_AUTHORITY,
            arguments={"full_resync": True, "_request": {"target": "garmin"}},
        )
        self.assertEqual(decision.reason, "full_resync_not_requested")

    def test_guards_keyed_on_the_athlete_stay_closed_for_mcp(self) -> None:
        for tool, reason in (
            ("check_provider_connection", "no_athlete_message"),
            ("delete_competition", "impact_not_confirmed"),
            ("sync_competitions", "remote_not_requested"),
        ):
            with self.subTest(tool=tool):
                decision = check_write(tool, MCP_AUTHORITY, arguments={})
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reason, reason)

    def test_a_replace_archives_the_one_named_plan_and_undoes_from_its_snapshot(
        self,
    ) -> None:
        _full(self)
        plan = _old_plan()
        before = _planning_rows()
        unnamed = self.call("replace_training_plan", _replace(["local_plan"]))
        self.assertEqual(unnamed["gate_reason"], "impact_not_confirmed")
        # A former read_write authority is no writing one (#4519): nothing runs.
        self.service._limits = _limits(self, "read_write")
        denied = self.call("replace_training_plan", _replace([f"training_plan:{plan}"]))
        self.assertEqual(denied["status"], "not_performed")
        _full(self)
        replaced = self.call(
            "replace_training_plan", _replace([f"training_plan:{plan}"])
        )
        self.assertTrue(replaced["ok"], replaced)
        self.assertEqual(_plans(), {"Alter Plan": "archived", "Neuer Plan": "planned"})
        receipt = replaced["receipt"]
        self.assertTrue(receipt["undoable"])
        self.assertTrue(self.service.recent_turns()["turns"][0]["full_access"])
        self.assertEqual(
            [(push.type, push.body) for push in self.pushes],
            [
                (
                    "mcp_action",
                    "Über MCP: Trainingsplan ersetzt (1 Einheit entfernt, 1 Plan archiviert)",
                )
            ],
        )
        self.assertEqual(len(_state()["full_caps"]["bulk"]), 1)
        with server.database_manager().reader() as db:
            row = db.execute(
                "SELECT receipt FROM coach_commands WHERE client_turn_id = ?",
                (receipt["mcp_turn_id"],),
            ).fetchone()
            step = json.loads(row["receipt"])["command_receipts"][-1]
            self.assertEqual(
                step["snapshot"]["key"], "mcp_snapshot:" + receipt["mcp_turn_id"]
            )
            stored = server.APP.key_values.get(db, step["snapshot"]["key"])
        # The receipt keeps the reference and digest, the rows stay apart.
        self.assertNotIn("rows", json.dumps(step["snapshot"]))
        self.assertIn("Alter Plan", stored or "")
        self.assertEqual(_undo(receipt["mcp_turn_id"])["status"], "undone")
        self.assertEqual(_plans(), {"Alter Plan": "planned"})
        self.assertEqual(_planning_rows(), before)

    def test_a_retried_bulk_call_is_replayed_from_its_closed_turn(self) -> None:
        # Gitar on #4419: the bulk call's own turn is closed, but a client
        # retry within the replay window must not run the replace again.
        _full(self)
        plan = _old_plan()
        arguments = _replace([f"training_plan:{plan}"])
        first = self.call("replace_training_plan", arguments)
        self.assertTrue(first["ok"], first)
        plans = len(server.PLANNING_DATA.training_plan().list())
        retried = self.call("replace_training_plan", arguments)
        self.assertTrue(retried["replayed"])
        self.assertEqual(len(server.PLANNING_DATA.training_plan().list()), plans)
        # After the window, the next write opens a new turn as before.
        self.clock.value += mcp_writes.REPLAY_SECONDS + 1
        meal = self.call("save_nutrition_entry", _meal())
        self.assertNotEqual(
            meal["receipt"]["mcp_turn_id"], first["receipt"]["mcp_turn_id"]
        )

    def test_a_bulk_call_keeps_its_own_turn_whatever_is_written_next(self) -> None:
        # Fable review of #4419: an untracked write joining the bulk call's
        # turn must not make its snapshot unreachable.
        _full(self)
        plan = _old_plan()
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [_swim("2026-09-20")], plan_name="Anderer Plan"
        )
        other = next(
            item["id"]
            for item in server.PLANNING_DATA.training_plan().list()
            if item["name"] == "Anderer Plan"
        )
        before = _planning_rows()["training_plans"][plan]
        earlier = self.call("save_nutrition_entry", _meal())["receipt"]["mcp_turn_id"]
        replaced = self.call(
            "replace_training_plan", _replace([f"training_plan:{plan}"])
        )
        bulk_turn = replaced["receipt"]["mcp_turn_id"]
        self.assertNotEqual(bulk_turn, earlier)
        # An untracked plan edit and an approval right after it.
        renamed = self.call(
            "update_training_plan",
            {
                "payload": {"plan_id": other, "name": "Umbenannt"},
                "_request": _request([f"training_plan:{other}"]),
            },
        )
        self.assertTrue(renamed["ok"], renamed)
        self.assertNotEqual(renamed["receipt"]["mcp_turn_id"], bulk_turn)
        preview = self.call(
            "preview_adaptive_replan", {"_request": _request(["adaptive_replan"])}
        )
        applied = self.call(
            "apply_adaptive_replan",
            {
                "adjustment_id": preview["id"],
                "approved": True,
                "_request": _request([f"adaptive_replan:{preview['id']}"]),
            },
        )
        # Many records counted in the turn never make an approval bulk.
        self.assertTrue(applied["ok"], applied)
        turns = {
            turn["client_turn_id"]: turn
            for turn in self.service.recent_turns()["turns"]
        }
        self.assertTrue(turns[bulk_turn]["undoable"])
        self.assertEqual(_undo(bulk_turn)["status"], "undone")
        self.assertEqual(_planning_rows()["training_plans"][plan], before)
        self.assertEqual(_plans(), {"Alter Plan": "planned", "Umbenannt": "planned"})

    def test_a_plan_staged_over_mcp_is_committed_only_by_its_credential(self) -> None:
        _full(self)
        period = {"start": "2026-09-07", "end": "2026-09-30"}
        staged = self.call(
            "stage_training_plan",
            {
                "payload": {
                    "plan_name": "MCP Plan",
                    "goal": "Synthetic goal",
                    "workouts": [_swim("2026-09-10"), _swim("2026-09-12")],
                },
                "_request": _request(["local_plan"], period=period),
            },
        )
        self.assertTrue(staged["ok"], staged)
        artifact = staged["artifact_id"]
        commit = {
            "artifact_id": artifact,
            "_request": _request([f"artifact:{artifact}"], period=period),
        }
        foreign = self.service.call("e5f6a7b8", PEER, "commit_training_plan", commit)
        self.assertEqual(foreign["reason"], "artifact_conversation_conflict")
        self.assertNotIn("MCP Plan", _plans())
        committed = self.call("commit_training_plan", commit)
        self.assertTrue(committed["ok"], committed)
        self.assertEqual(committed["status"], "committed")
        self.assertEqual(_plans(), {"MCP Plan": "planned"})
        self.assertTrue(committed["receipt"]["undoable"])

    def test_single_undos_of_a_restored_bulk_call_fail_without_a_write(self) -> None:
        _full(self)
        plan = _old_plan()
        with server.database_manager().reader() as db:
            known = {row["id"] for row in db.execute("SELECT id FROM change_history")}
        replaced = self.call(
            "replace_training_plan", _replace([f"training_plan:{plan}"])
        )
        _undo(replaced["receipt"]["mcp_turn_id"])
        restored = _planning_rows()
        with server.database_manager().reader() as db:
            entries = [
                row
                for row in db.execute(
                    "SELECT id, entity_type, action, after_hash FROM change_history"
                )
                if row["id"] not in known
            ]
        # A create, an update (the archived plan) and a delete (archived units).
        self.assertLessEqual(
            {"create", "update", "delete"}, {row["action"] for row in entries}
        )
        undo = server.APP.history.undo_service()
        for row in entries:
            with (
                self.subTest(entity=row["entity_type"], action=row["action"]),
                self.assertRaises(AppError),
            ):
                undo.apply(
                    {"change_id": row["id"], "expected_current_hash": row["after_hash"]}
                )
            self.assertEqual(_planning_rows(), restored)

    def test_an_undo_refuses_a_plan_changed_since_and_keeps_everything(self) -> None:
        _full(self)
        plan = _old_plan()
        replaced = self.call(
            "replace_training_plan", _replace([f"training_plan:{plan}"])
        )
        after = _planning_rows()
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "UPDATE planned_units SET payload = json_set(payload, '$.name', "
                "'Edited') WHERE json_extract(payload, '$.date') = '2026-09-12'"
            )
        changed = _planning_rows()
        self.assertNotEqual(changed, after)
        with self.assertRaises(AppError) as raised:
            _undo(replaced["receipt"]["mcp_turn_id"])
        self.assertEqual(raised.exception.reason, "snapshot_conflict")
        self.assertEqual(_planning_rows(), changed)
        self.assertEqual(_plans(), {"Alter Plan": "archived", "Neuer Plan": "planned"})

    def test_a_snapshot_over_its_limit_refuses_the_call_before_any_write(self) -> None:
        _full(self)
        plan = _old_plan()
        before = _planning_rows()
        with patch.object(mcp_snapshots, "CALL_LIMIT", 10):
            refused = self.call(
                "replace_training_plan",
                _replace([f"training_plan:{plan}"]),
            )
        self.assertIs(refused["ok"], False)
        self.assertEqual(refused["reason"], "snapshot_too_large")
        self.assertEqual(_planning_rows(), before)
        # The reservation counts on the attempt: never refunded.
        self.assertEqual(len(_state()["full_caps"]["bulk"]), 1)

    def test_snapshots_are_kept_30_days_and_always_the_newest_three(self) -> None:
        _full(self)
        with server.database_manager().unit_of_work() as db:
            for index in range(5):
                db.execute(
                    "INSERT INTO kv(key, value, updated_at) VALUES (?, ?, ?)",
                    (
                        f"mcp_snapshot:mcp:old{index}",
                        "{}",
                        f"2026-01-0{index + 1}T00:00:00+00:00",
                    ),
                )
            db.execute(
                "INSERT INTO kv(key, value, updated_at) VALUES (?, ?, ?)",
                ("mcp_snapshot:mcp:recent", "{}", "2026-09-01T00:00:00+00:00"),
            )
        plan = _old_plan()
        replaced = self.call(
            "replace_training_plan", _replace([f"training_plan:{plan}"])
        )
        with server.database_manager().reader() as db:
            keys = {
                row["key"]
                for row in db.execute(
                    "SELECT key FROM kv WHERE substr(key, 1, 13) = 'mcp_snapshot:'"
                )
            }
        self.assertEqual(
            keys,
            {
                "mcp_snapshot:" + replaced["receipt"]["mcp_turn_id"],
                # Within 30 days of the call.
                "mcp_snapshot:mcp:recent",
                # Older, but among the newest three.
                "mcp_snapshot:mcp:old4",
            },
        )

    def test_the_rolling_caps_deny_before_running_and_tell_the_athlete(self) -> None:
        _full(self)
        plan = _old_plan()
        now = self.clock.value
        # Three bulk operations within 24 hours; an older one no longer counts.
        _set_state(
            {"full_caps": {"bulk": [now - 86_401, now - 30, now - 20, now - 10]}}
        )
        before = _planning_rows()
        denied = self.call("replace_training_plan", _replace([f"training_plan:{plan}"]))
        self.assertEqual(denied["gate_reason"], "cap_exceeded")
        self.assertIn("MCP-Limit der letzten 24 Stunden", denied["message"])
        self.assertEqual(_planning_rows(), before)
        self.assertEqual(
            [push.body for push in self.pushes], ["Über MCP: Limit erreicht"]
        )
        self.clock.value += 86_400
        allowed = self.call(
            "replace_training_plan", _replace([f"training_plan:{plan}"])
        )
        self.assertTrue(allowed["ok"], allowed)
        self.assertEqual(_state()["full_caps"]["bulk"], [self.clock.value])

    def test_a_named_preview_is_approved_once_within_its_cap(self) -> None:
        _full(self)
        preview = self.call(
            "preview_adaptive_replan", {"_request": _request(["adaptive_replan"])}
        )
        self.assertTrue(preview["ok"], preview)
        adjustment = preview["id"]
        apply = {
            "adjustment_id": adjustment,
            "_request": _request([f"adaptive_replan:{adjustment}"]),
        }
        unapproved = self.call("apply_adaptive_replan", apply)
        self.assertEqual(unapproved["reason"], "adaptive_approval_required")
        applied = self.call("apply_adaptive_replan", {**apply, "approved": True})
        self.assertTrue(applied["ok"], applied)
        self.assertEqual(
            [push.body for push in self.pushes], ["Über MCP: Vorschlag übernommen"]
        )
        self.clock.value += mcp_writes.REPLAY_SECONDS + 1
        again = self.call("apply_adaptive_replan", {**apply, "approved": True})
        self.assertIs(again["ok"], False)
        # Every attempt reserved an approval: the fourth is over the cap.
        self.assertEqual(len(_state()["full_caps"]["approval"]), 3)
        self.clock.value += mcp_writes.REPLAY_SECONDS + 1
        capped = self.call("apply_adaptive_replan", {**apply, "approved": True})
        self.assertEqual(capped["gate_reason"], "cap_exceeded")

    def test_a_full_apply_syncs_its_new_illness_pause_with_its_dates(self) -> None:
        _full(self)
        sync = _illness_sync(self)
        # Schreiben names no sync: the Coach's request check refuses it.
        self.service._limits = _limits(self, "read_write")
        denied = self.call("apply_adaptive_replan", sync)
        self.assertEqual(denied["reason"], "remote_scope_denied")
        _full(self)
        manager = server.database_manager()
        writers: list[Any] = []

        def remote_write(_pause: dict[str, Any]) -> dict[str, Any]:
            # The local apply has committed: no writer is held over the call.
            writers.append(manager._unit_of_work.get())
            return {"status": "ok", "synced": 1}

        with patch(
            "backend.sync.adaptive.IllnessPauseSyncService.sync",
            side_effect=remote_write,
        ):
            applied = self.call("apply_adaptive_replan", sync)
        self.assertTrue(applied["ok"], applied)
        self.assertEqual(writers, [None])
        pause = applied["illness_pause"]
        days = [
            datetime.fromisoformat(pause[key]).strftime("%d.%m.")
            for key in ("start_date", "end_date")
        ]
        self.assertEqual(
            self.pushes[-1].body,
            f"Über MCP: Vorschlag übernommen, Krankheitspause {days[0]}–{days[1]} "
            "zu Intervals.icu synchronisiert",
        )
        # A remote sync and an approval: both caps are spent (#4432).
        caps = _state()["full_caps"]
        self.assertEqual((len(caps["remote"]), len(caps["approval"])), (1, 1))

    def test_a_failed_illness_sync_keeps_the_local_apply_and_says_so(self) -> None:
        _full(self)
        sync = _illness_sync(self)
        with patch(
            "backend.sync.adaptive.IllnessPauseSyncService.sync",
            side_effect=AppError(503, "Synthetic provider failure"),
        ):
            applied = self.call("apply_adaptive_replan", sync)
        self.assertTrue(applied["ok"], applied)
        self.assertEqual(applied["intervals_sync"]["status"], "error")
        self.assertTrue(self.pushes[-1].body.endswith("nicht synchronisiert"))
        # The local apply committed before the call and its step is kept.
        latest = server.PLANNING_WORKFLOWS.adaptive_replan_preview_service()
        self.assertEqual((latest.latest_preview() or {}).get("status"), "applied")
        step = _steps(applied)[-1]
        self.assertEqual(step["tool"], "apply_adaptive_replan")
        self.assertEqual(step["result"]["intervals_sync"]["status"], "error")

    def test_the_authority_is_read_from_the_store_with_its_bound_client(self) -> None:
        store = McpCredentialStore(
            server.database_manager, server.APP.key_values, lambda: "fake-password-1"
        )
        created = store.create(
            "Desktop", "full", confirm_full=True, client_address=PEER
        )
        credential = created["credential"]["id"]
        self.service._limits = mcp_writes.McpWriteLimits(
            store.authority_of, illness=self.illness, notify=self.pushes.append
        )
        with self.assertRaises(AppError) as raised:
            self.service.call(
                credential, "192.168.1.31", "save_nutrition_entry", _meal()
            )
        self.assertEqual(raised.exception.status, 401)
        saved = self.service.call(credential, PEER, "save_nutrition_entry", _meal())
        self.assertTrue(saved["ok"], saved)
        self.assertTrue(self.service.recent_turns()["turns"][0]["full_access"])
        store.revoke(credential)
        with self.assertRaises(AppError):
            self.service.call(credential, PEER, "save_nutrition_entry", _meal("B"))

    def test_a_full_sync_is_bounded_capped_announced_and_cancelled_on_revoke(
        self,
    ) -> None:
        _race("r1", "2026-09-20")
        # A former read_write authority names no sync (#4519).
        self.service._limits = _limits(self, "read_write")
        denied = self.call("sync_competitions", _sync())
        self.assertIs(denied["ok"], False)
        self.assertEqual(_jobs(), {})
        _full(self)
        plan = _old_plan()
        replaced = self.call(
            "replace_training_plan", _replace([f"training_plan:{plan}"])
        )
        bulk_turn = replaced["receipt"]["mcp_turn_id"]
        synced = self.call("sync_competitions", _sync())
        self.assertEqual(synced["status"], "queued", synced)
        self.assertEqual(
            synced["sync_counts"],
            {
                "created": 1,
                "changed": 0,
                "deleted": 0,
                "left_for_app": 0,
                "mcp_deleted": 0,
                "mcp_turns": [],
            },
        )
        # What a sync leaves to the app is pushed too (#4424).
        self.service._announce(
            "remote",
            "start_intervals_plan_sync",
            "c1",
            {"sync_counts": {"created": 2, "deleted": 14, "left_for_app": 3}},
        )
        self.assertEqual(
            self.service._pushes.pop().body,
            "Über MCP: Plan zu Intervals.icu synchronisiert (2 neu, 0 geändert, "
            "14 gelöscht, 3 für die App)",
        )
        self.assertEqual(
            self.pushes[-1].body,
            "Über MCP: Wettkämpfe zu Intervals.icu synchronisiert "
            "(1 neu, 0 geändert, 0 gelöscht)",
        )
        # A sync right after a bulk call opens a turn of its own, so the bulk
        # call's turn keeps its undo (#4402).
        self.assertNotEqual(synced["receipt"]["mcp_turn_id"], bulk_turn)
        turns = {
            turn["client_turn_id"]: turn
            for turn in self.service.recent_turns()["turns"]
        }
        self.assertTrue(turns[bulk_turn]["undoable"])
        job = synced["sync_job_id"]
        # The writing access reads that job, as status and counts only.
        for authority in ("full",):
            self.service._limits = _limits(self, authority)
            seen = self.call("get_sync_job", {"job_id": job})["job"]
            self.assertEqual(
                {key: seen[key] for key in ("id", "type", "status")},
                {"id": job, "type": "competition_push", "status": "queued"},
            )
            self.assertEqual(
                set(seen), {"id", "provider", "type", "status", "progress"}
            )
        unknown = self.call("get_sync_job", {"job_id": "job-of-the-app"})
        self.assertEqual(unknown["gate_reason"], "sync_job_unknown")
        step = _steps(synced)[-1]
        self.assertEqual(step["sync_job_ids"], [job])
        self.assertTrue(step["mcp_full"])
        self.assertIs(step["request"]["remote_write"], True)
        # A race in conflict: refused before a job, whatever the dates (#4432).
        _race("r2", "2027-06-01")
        with server.database_manager().unit_of_work() as db:
            db.execute("UPDATE competitions SET sync_state='conflict' WHERE id='r1'")
        self.clock.value += mcp_writes.REPLAY_SECONDS + 1
        refused = self.call("sync_competitions", _sync())
        self.assertEqual(refused["reason"], "mcp_sync_bounds")
        self.assertEqual(_jobs(), {job: ("queued", None)})
        # Its bounds come before its cap: the refusal spends no slot.
        self.assertEqual(len(_state()["full_caps"]["remote"]), 1)
        # A revoke cancels the queued job of its own credential only, and keeps
        # its record when the cancel fails.
        self.assertEqual(self.service.cancel_jobs("other"), 0)

        def unavailable(_jobs: list[str]) -> tuple[int, list[str]]:
            raise RuntimeError("synthetic queue failure")

        self.service._limits.cancel_queued = unavailable
        with self.assertRaises(RuntimeError):
            self.service.cancel_jobs(CREDENTIAL)
        self.assertEqual([entry["job"] for entry in _state()["full_jobs"]], [job])
        self.service._limits.cancel_queued = self.cancel_queued
        self.assertEqual(self.service.cancel_jobs(CREDENTIAL), 1)
        self.assertEqual(_jobs(), {job: ("failed", "credential_revoked")})
        self.assertEqual(_state()["full_jobs"], [])

    def test_the_sync_and_refresh_caps_deny_before_anything_is_queued(self) -> None:
        _full(self)
        _race("r1", "2026-09-20")
        now = self.clock.value
        stamps = [now - 40, now - 30, now - 20, now - 10]
        _set_state({"full_caps": {"remote": stamps, "refresh": stamps}})
        for tool, arguments in (
            ("sync_competitions", _sync()),
            ("start_provider_refresh", _refresh()),
        ):
            with self.subTest(tool=tool):
                denied = self.call(tool, arguments)
                self.assertEqual(denied["gate_reason"], "cap_exceeded")
                self.assertIn("4 Synchronisierungen", denied["message"])
        self.assertEqual(_jobs(), {})

    def test_a_full_refresh_keeps_its_step_without_a_push_or_a_full_resync(
        self,
    ) -> None:
        self.service._limits = _limits(self, "read_write")
        self.assertEqual(
            self.call("start_provider_refresh", _refresh())["gate_reason"],
            "mcp_scope_denied",
        )
        _full(self)
        refreshed = self.call("start_provider_refresh", _refresh())
        self.assertEqual(refreshed["status"], "queued", refreshed)
        self.assertEqual(
            [step["tool"] for step in _steps(refreshed)], ["start_provider_refresh"]
        )
        self.assertEqual(self.pushes, [])
        self.assertEqual(len(_state()["full_caps"]["refresh"]), 1)
        # No domain budget: the cap counts a refresh.
        self.assertNotIn("None", _state()["daily"]["domains"])
        resync = self.call(
            "start_provider_refresh", {**_refresh(), "full_resync": True}
        )
        self.assertEqual(resync["gate_reason"], "full_resync_not_requested")
        self.assertEqual(len(_jobs()), 1)

    def test_an_mcp_check_in_never_ends_a_reported_illness(self) -> None:
        def checkin(**payload: Any) -> dict[str, Any]:
            return self.call(
                "save_checkin",
                {
                    "payload": {"checkin_date": "2026-09-07", **payload},
                    "_request": _request(["local_checkin"]),
                },
            )

        for authority in ("full",):
            with self.subTest(authority=authority):
                self.service._limits = _limits(self, authority)
                self.assertTrue(checkin(illness=f"Erkältung {authority}")["ok"])
                # Extending it, or a check-in that leaves it alone, passes.
                self.assertTrue(checkin(illness=f"Erkältung, Fieber {authority}")["ok"])
                self.assertTrue(checkin(stress=4)["ok"])
                for payload in ({"clear_fields": ["illness"]}, {"illness": "gesund"}):
                    refused = checkin(**payload)
                    self.assertEqual(refused["reason"], "illness_clear_denied")
                    self.assertIn("Pacecraft-App", refused["error"])
                self.assertEqual(_checkin_illness(), f"Erkältung, Fieber {authority}")

    def checkin(self, illness_action: str | None = None, **payload: Any) -> Any:
        arguments: dict[str, Any] = {
            "payload": {"checkin_date": "2026-09-07", **payload},
            "_request": _request(["local_checkin"]),
        }
        if illness_action is not None:
            arguments["illness_action"] = illness_action
        return self.call("save_checkin", arguments)

    def test_a_named_end_ends_the_illness_once_capped_pushed_and_recorded(
        self,
    ) -> None:
        # #4432: today 07.09.; a check-in reports the illness through 09.09.
        _full(self)
        self.assertTrue(self.checkin(illness="Erkältung")["ok"])
        self.assertEqual(self.illness()["until"], "2026-09-09")
        # Missing, mismatched or effect-free actions refuse and roll back.
        missing = self.checkin(clear_fields=["illness"])
        self.assertEqual(missing["reason"], "illness_clear_denied")
        wrong = self.checkin(illness_action="shorten", clear_fields=["illness"])
        self.assertEqual(wrong["reason"], "illness_action_mismatch")
        idle = self.checkin(illness_action="end", stress=4)
        self.assertEqual(idle["reason"], "illness_action_mismatch")
        self.assertEqual(_checkin_illness(), "Erkältung")
        with server.database_manager().reader() as db:
            known = {row["id"] for row in db.execute("SELECT id FROM change_history")}
        ended = self.checkin(illness_action="end", clear_fields=["illness"], notes="x")
        self.assertTrue(ended["ok"], ended)
        self.assertEqual(ended["mcp_illness_action"]["action"], "end")
        self.assertIsNone(self.illness()["until"])
        self.assertEqual(_checkin_illness(), "")
        self.assertEqual(
            [push.body for push in self.pushes],
            ["Über MCP: Krankheit beendet (07.09.–09.09.)"],
        )
        with server.database_manager().reader() as db:
            sources = {
                row["source"]
                for row in db.execute("SELECT id, source FROM change_history")
                if row["id"] not in known
            }
        self.assertEqual(sources, {"mcp:" + CREDENTIAL})
        # Every named attempt reserved the shared illness cap, also refused ones.
        self.assertEqual(len(_state()["full_caps"]["illness"]), 3)
        self.assertTrue(self.checkin(illness="Fieber")["ok"])
        capped = self.checkin(illness_action="end", clear_fields=["illness"], notes="y")
        self.assertEqual(capped["gate_reason"], "cap_exceeded")
        self.assertEqual(_checkin_illness(), "Fieber")

    def test_only_a_full_credential_names_an_illness_action_on_its_tools(
        self,
    ) -> None:
        self.assertTrue(self.checkin(illness="Erkältung")["ok"])
        # A former read_write authority names none, whatever the effect (#4519).
        self.service._limits = _limits(self, "read_write")
        refused = self.checkin(illness_action="end", clear_fields=["illness"])
        self.assertIs(refused["ok"], False)
        self.assertEqual(_checkin_illness(), "Erkältung")
        _full(self)
        for name, arguments in (
            # A value that is no string is refused before any lookup.
            ("save_checkin", {"payload": {}, "illness_action": ["end"]}),
            ("save_checkin", {"payload": {}, "illness_action": {"end": True}}),
            ("save_checkin", {"payload": {}, "illness_action": 1}),
            ("save_nutrition_entry", {**_meal(), "illness_action": "end"}),
            ("save_checkin", {"payload": {}, "illness_action": "override"}),
            ("apply_adaptive_replan", {"illness_action": "end"}),
        ):
            with self.subTest(tool=name):
                denied = self.call(name, arguments)
                self.assertEqual(denied["gate_reason"], "illness_action_mismatch")
        self.assertEqual(_checkin_illness(), "Erkältung")
        self.assertNotIn("illness", _state().get("full_caps", {}))

    def test_a_named_shorten_keeps_the_illness_until_its_new_end(self) -> None:
        # A check-in alone moves the end only to "not reported" today, so the
        # stored reading the server compares is stubbed for the shortened case.
        _full(self)
        self.assertTrue(self.checkin(illness="Erkältung")["ok"])
        readings = iter(
            [
                {"until": "2026-09-12", "pause": None, "synced": False},
                {"until": "2026-09-10", "pause": None, "synced": False},
            ]
        )
        self.service._limits.illness = lambda: next(readings)
        shortened = self.checkin(illness_action="shorten", illness="Erkältung, besser")
        self.assertTrue(shortened["ok"], shortened)
        self.assertEqual(
            [push.body for push in self.pushes],
            ["Über MCP: Krankheit verkürzt (07.09.–12.09.), jetzt bis 10.09."],
        )

    def test_a_named_override_holds_for_its_own_call_only(self) -> None:
        _full(self)
        self.assertTrue(self.checkin(illness="Erkältung")["ok"])
        period = {"start": "2026-09-07", "end": "2026-09-30"}

        def long_swim(day: str, **extra: Any) -> dict[str, Any]:
            revision = (
                server.PLANNING_WORKFLOWS.structured_training_state_service().read()[
                    "planning_revision"
                ]
            )
            return {
                "changes": [],
                "workouts": [_swim(day, 100)],
                "expected_revision": revision,
                "accept_plan_findings": ["illness_hard"],
                "_request": _request(["local_plan"], period=period),
                **extra,
            }

        without = self.call("apply_training_patch", long_swim("2026-09-08"))
        self.assertEqual(without["reason"], "illness_not_confirmed")
        no_finding = self.call(
            "apply_training_patch",
            {**long_swim("2026-09-20"), "illness_action": "override"},
        )
        self.assertEqual(no_finding["reason"], "illness_action_mismatch")
        with server.database_manager().reader() as db:
            known = {row["id"] for row in db.execute("SELECT id FROM change_history")}
        overridden = self.call(
            "apply_training_patch",
            {**long_swim("2026-09-08"), "illness_action": "override"},
        )
        self.assertTrue(overridden["ok"], overridden)
        with server.database_manager().reader() as db:
            sources = [
                row["source"]
                for row in db.execute("SELECT id, source FROM change_history")
                if row["id"] not in known
            ]
        self.assertTrue(sources)
        self.assertEqual(set(sources), {"mcp:" + CREDENTIAL})
        self.assertEqual(overridden["mcp_illness_action"]["action"], "override")
        # The next call of the same turn is refused again.
        later = self.call("apply_training_patch", long_swim("2026-09-09"))
        self.assertEqual(later["reason"], "illness_not_confirmed")
        self.assertEqual(
            [push.body for push in self.pushes],
            ["Über MCP: Krankheitssperre übergangen (07.09.–09.09.)"],
        )

    def test_a_replan_illness_decision_is_capped_pushed_and_notes_a_synced_pause(
        self,
    ) -> None:
        # A real applied pause 05.09.-10.09., synced to Intervals.icu; a new
        # preview without an illness ends it (#4432).
        _full(self)
        previews = server.PLANNING_WORKFLOWS.adaptive_replan_preview_service()
        pause = {
            "start_date": "2026-09-05",
            "end_date": "2026-09-10",
            "illness": "Erkältung",
            "approved": True,
            "status": "approved",
        }
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "INSERT INTO plan_adjustments(id, payload, status, created_at, "
                "applied_at) VALUES ('applied-pause', ?, 'applied', ?, ?)",
                (
                    json.dumps({"illness_pause": pause, "changes": []}),
                    "2026-09-05T08:00:00+00:00",
                    "2026-09-05T08:00:00+00:00",
                ),
            )
        previews.mark_pause_synced("applied-pause")
        unit = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [_swim("2026-09-07")], plan_name="Pause"
        )[0]
        # Today's check-in leaves 15 minutes, so the replan shortens the unit.
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "INSERT INTO athlete_checkins(checkin_date, available_minutes, "
                "created_at, updated_at) VALUES ('2026-09-07', 15, ?, ?)",
                ("2026-09-07T07:00:00+00:00", "2026-09-07T07:00:00+00:00"),
            )
        preview = self.call(
            "preview_adaptive_replan", {"_request": _request(["adaptive_replan"])}
        )
        self.assertTrue(preview["ok"], preview)
        apply = {
            "adjustment_id": preview["id"],
            "approved": True,
            "_request": _request([f"adaptive_replan:{preview['id']}"]),
        }
        missing = self.call("apply_adaptive_replan", apply)
        self.assertEqual(missing["reason"], "illness_pause_end_denied")
        self.clock.value += mcp_writes.REPLAY_SECONDS + 1
        wrong = self.call(
            "apply_adaptive_replan", {**apply, "illness_action": "approve_return"}
        )
        self.assertEqual(wrong["reason"], "illness_action_mismatch")
        with server.database_manager().reader() as db:
            known = {row["id"] for row in db.execute("SELECT id FROM change_history")}
        self.clock.value += mcp_writes.REPLAY_SECONDS + 1
        ended = self.call(
            "apply_adaptive_replan", {**apply, "illness_action": "end_pause"}
        )
        self.assertTrue(ended["ok"], ended)
        self.assertEqual(
            ended["mcp_illness_action"],
            {
                "action": "end_pause",
                "dates": ["2026-09-05", "2026-09-10"],
                "synced": True,
            },
        )
        self.assertIn("Intervals.icu", ended["receipt"]["illness_note"])
        self.assertEqual(
            [push.body for push in self.pushes],
            [
                "Über MCP: Krankheitspause beendet (05.09.–10.09.)",
                "Über MCP: Vorschlag übernommen",
            ],
        )
        # A refused illness decision spends no slot (Fable on #4437).
        caps = _state()["full_caps"]
        self.assertEqual((len(caps["illness"]), len(caps["approval"])), (1, 1))
        with server.database_manager().reader() as db:
            rows = [
                row
                for row in db.execute(
                    "SELECT id, source, entity_id FROM change_history"
                )
                if row["id"] not in known
            ]
        # The replan's own unit change carries the MCP source, not its own.
        self.assertEqual(
            [(row["source"], row["entity_id"]) for row in rows],
            [("mcp:" + CREDENTIAL, unit["id"])],
        )

    def test_a_named_meal_delete_runs_alone_and_undoes_only_from_its_snapshot(
        self,
    ) -> None:
        # #4432: own turn, snapshot, counts in receipt and push, no daily cap.
        _full(self)
        saved = self.call("save_nutrition_entry", _meal())
        with server.database_manager().reader() as db:
            entry = dict(db.execute("SELECT * FROM nutrition_logs").fetchone())
        delete = {"id": entry["id"], "_request": _request(["local_nutrition"])}
        self.service._limits = _limits(self, "read_write")
        self.assertEqual(
            self.call("delete_nutrition_entry", delete)["status"], "not_performed"
        )
        _full(self)
        deleted = self.call("delete_nutrition_entry", delete)
        self.assertTrue(deleted["ok"], deleted)
        self.assertEqual(deleted["removed"], {"meal": 1})
        turn = deleted["receipt"]["mcp_turn_id"]
        self.assertNotEqual(turn, saved["receipt"]["mcp_turn_id"])
        self.assertTrue(deleted["receipt"]["undoable"])
        self.assertEqual(
            [push.body for push in self.pushes], ["Über MCP: 1 Mahlzeit gelöscht"]
        )
        self.assertEqual(
            _state()["removed"], {"day": "2026-09-07", "turns": {turn: {"meal": 1}}}
        )
        self.assertNotIn("bulk", _state().get("full_caps", {}))
        # The next write opens a new turn; the card still lists the delete.
        self.clock.value += 5
        later = self.call("save_nutrition_entry", _meal("Rice"))
        self.assertNotEqual(later["receipt"]["mcp_turn_id"], turn)
        listing = self.service.recent_turns(1)
        listed = {item["client_turn_id"] for item in listing["turns"]}
        self.assertEqual(listed, {later["receipt"]["mcp_turn_id"], turn})
        self.assertEqual((listing["undoable_total"], listing["unlisted"]), (1, 0))
        # Beyond the newest older ones listed, the card counts the rest.
        with patch.object(mcp_writes, "KEPT_TURNS_LISTED", 0):
            capped = self.service.recent_turns(1)
        self.assertEqual(len(capped["turns"]), 1)
        self.assertEqual(capped["unlisted"], 1)
        # A named delete reads its own row, not the whole table.
        with server.database_manager().reader() as db:
            read = mcp_snapshots.capture(
                db, "delete_nutrition_entry", {"id": entry["id"]}
            )
        self.assertEqual(read, {"nutrition_logs": {}})
        # A row of that id written since keeps the undo and names the meal.
        with server.database_manager().unit_of_work() as db:
            db.execute(
                f"INSERT INTO nutrition_logs({', '.join(entry)}) "
                f"VALUES ({', '.join('?' for _ in entry)})",
                list(entry.values()),
            )
        with self.assertRaises(AppError) as raised:
            _undo(turn)
        self.assertTrue(raised.exception.message.startswith("Die Mahlzeit wurde"))
        with server.database_manager().unit_of_work() as db:
            db.execute("DELETE FROM nutrition_logs WHERE id = ?", (entry["id"],))
        with server.database_manager().reader() as db:
            change = db.execute(
                "SELECT id, after_hash FROM change_history "
                "WHERE entity_id = ? AND action = 'delete'",
                (entry["id"],),
            ).fetchone()
        # Undone from the snapshot alone: its change history is not applied too.
        self.assertEqual(_undo(turn)["status"], "undone")
        # An undone removal leaves the evening digest.
        self.assertEqual(_state()["removed"], {"day": "2026-09-07", "turns": {}})
        with server.database_manager().reader() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM nutrition_logs")]
        self.assertIn(entry, rows)
        self.assertEqual(len(rows), 2)
        with self.assertRaises(AppError):
            server.APP.history.undo_service().apply(
                {
                    "change_id": change["id"],
                    "expected_current_hash": change["after_hash"],
                }
            )
        with server.database_manager().reader() as db:
            again = [dict(row) for row in db.execute("SELECT * FROM nutrition_logs")]
        self.assertEqual(again, rows)

    def test_a_competition_delete_restores_its_links_without_tombstone_or_label(
        self,
    ) -> None:
        _full(self)
        server.PLANNING_DATA.competition().save(
            {
                "name": "Synthetic race",
                "event_date": "2026-10-03",
                "sport": "Ride",
                "priority": "A",
            }
        )
        competition = server.PLANNING_DATA.competition().list()[0]["id"]
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "UPDATE competitions SET intervals_event_id='evt-1', "
                "sync_state='synced', sync_dirty=0 WHERE id=?",
                (competition,),
            )
            db.execute(
                "INSERT INTO remote_links(entity_kind, local_id, provider, "
                "remote_id, sync_state) VALUES ('competition', ?, 'intervals', "
                "'evt-1', 'synced')",
                (competition,),
            )
        with server.database_manager().reader() as db:
            before = snapshot_rows.snapshot_rows(db, snapshot_rows.COMPETITION_TABLES)
        deleted = self.call(
            "delete_competition",
            {
                "competition_id": competition,
                "_request": _request([f"competition:{competition}"]),
            },
        )
        self.assertTrue(deleted["ok"], deleted)
        self.assertEqual(deleted["removed"], {"competition": 1})
        with server.database_manager().reader() as db:
            during = snapshot_rows.snapshot_rows(db, snapshot_rows.COMPETITION_TABLES)
        self.assertEqual(during["competitions"], {})
        self.assertEqual(len(during["competition_sync_tombstones"]), 1)
        self.assertEqual(len(during["kv"]), 1)
        # A competition sync queued or running would race the restore: the
        # undo waits until it has run (#4432).
        for status in ("queued", "running"):
            with server.database_manager().unit_of_work() as db:
                db.execute(
                    "INSERT OR REPLACE INTO sync_jobs(id, provider, type, status, "
                    "payload, requested_by, created_at, updated_at) VALUES "
                    "('j1', 'intervals', 'competition_push', ?, '{}', 'user', "
                    "'now', 'now')",
                    (status,),
                )
            with self.assertRaises(AppError) as raised:
                _undo(deleted["receipt"]["mcp_turn_id"])
            self.assertEqual(raised.exception.reason, "snapshot_sync_running")
            self.assertIn("Synchronisierung", raised.exception.message)
        with server.database_manager().unit_of_work() as db:
            db.execute("UPDATE sync_jobs SET status = 'completed'")
        self.assertEqual(_undo(deleted["receipt"]["mcp_turn_id"])["status"], "undone")
        with server.database_manager().reader() as db:
            after = snapshot_rows.snapshot_rows(db, snapshot_rows.COMPETITION_TABLES)
        # The row and its link are back; no tombstone or label deletes it later.
        self.assertEqual(after, before)

    def test_named_plan_removals_count_by_kind_and_other_spellings_stay_denied(
        self,
    ) -> None:
        _full(self)
        plan = _old_plan()
        with server.database_manager().reader() as db:
            unit = db.execute("SELECT local_id FROM planned_units").fetchone()[
                "local_id"
            ]
        before = _planning_rows()
        period = {"start": "2026-09-07", "end": "2026-09-30"}
        revision = server.PLANNING_WORKFLOWS.structured_training_state_service().read()[
            "planning_revision"
        ]
        hard = self.call(
            "update_training_plan",
            {
                "payload": {"plan_id": plan, "action": "delete"},
                "_request": _request([f"training_plan:{plan}"]),
            },
        )
        self.assertEqual(hard["gate_reason"], "impact_not_confirmed")
        state = server.PLANNING_WORKFLOWS.structured_training_state_service().read()
        current = next(
            item for item in state["planned_units"] if item["local_id"] == unit
        )
        removed = self.call(
            "apply_training_patch",
            {
                "changes": [
                    {
                        "local_id": unit,
                        "action": "delete",
                        "expected_payload_hash": current["expected_payload_hash"],
                    }
                ],
                "workouts": [],
                "expected_revision": revision,
                "_request": _request([f"planned_unit:{unit}"], period=period),
            },
        )
        self.assertTrue(removed["ok"], removed)
        self.assertEqual(removed["removed"], {"plan_unit": 1})
        archived = self.call(
            "update_training_plan",
            {
                "payload": {"plan_id": plan, "status": "archived"},
                "_request": _request([f"training_plan:{plan}"]),
            },
        )
        self.assertTrue(archived["ok"], archived)
        self.assertEqual(archived["removed"], {"plan": 1})
        self.assertNotEqual(
            archived["receipt"]["mcp_turn_id"], removed["receipt"]["mcp_turn_id"]
        )
        for receipt in (archived["receipt"], removed["receipt"]):
            _undo(receipt["mcp_turn_id"])
        self.assertEqual(_planning_rows(), before)

    def test_an_archived_template_purged_meanwhile_comes_back_from_the_snapshot(
        self,
    ) -> None:
        # #3141 purges an archived never-synced template after 30 days; the
        # snapshot of its archiving still restores it (#4432).
        _full(self)
        template = _swim("2026-09-10")["template_id"]
        with server.database_manager().reader() as db:
            before = dict(
                db.execute(
                    "SELECT * FROM workout_library WHERE local_id = ?", (template,)
                ).fetchone()
            )
        archived = self.call(
            "manage_training_templates",
            {
                "templates": [{"local_id": template, "action": "archive"}],
                "_request": _request(["local_template", f"library_workout:{template}"]),
            },
        )
        self.assertTrue(archived["ok"], archived)
        self.assertEqual(archived["removed"], {"library": 1})
        deleting = self.call(
            "manage_training_templates",
            {
                "templates": [{"local_id": template, "action": "delete"}],
                "_request": _request(["local_template", f"library_workout:{template}"]),
            },
        )
        self.assertEqual(deleting["gate_reason"], "impact_not_confirmed")
        # Only a template without an external id is purgeable, as the purge
        # selects it (planning_store.archived_local_templates).
        with server.database_manager().reader() as db:
            now = snapshot_rows.snapshot_rows(db, ("workout_library",))
        row = now["workout_library"][before["id"]]
        for external_id, purgeable in (("", True), ("ext-1", False)):
            changed = mcp_snapshots.changed_rows(
                {"workout_library": {}},
                {"workout_library": {"t": {**row, "external_id": external_id}}},
            )
            self.assertEqual(
                changed["workout_library"]["t"].get("purgeable") is True, purgeable
            )
        with server.database_manager().unit_of_work() as db:
            db.execute("DELETE FROM workout_library WHERE local_id = ?", (template,))
        _undo(archived["receipt"]["mcp_turn_id"])
        with server.database_manager().reader() as db:
            restored = dict(
                db.execute(
                    "SELECT * FROM workout_library WHERE local_id = ?", (template,)
                ).fetchone()
            )
        self.assertEqual(restored, before)

    def test_a_competition_deleted_and_synced_comes_back_unlinked_and_is_sent_again(
        self,
    ) -> None:
        # #4438: the sync consumed the tombstone, so the undo restores the race
        # unlinked and pending, and the next sync creates it again.
        _full(self)
        competition = _linked_race()
        deleted = self.call(
            "delete_competition",
            {
                "competition_id": competition,
                "_request": _request([f"competition:{competition}"]),
            },
        )
        turn = deleted["receipt"]["mcp_turn_id"]
        synced = self.call("sync_competitions", _sync())
        self.assertEqual(
            synced["sync_counts"],
            {
                "created": 0,
                "changed": 0,
                "deleted": 1,
                "left_for_app": 0,
                "mcp_deleted": 1,
                "mcp_turns": [turn],
            },
        )
        self.assertEqual(
            self.pushes[-1].body,
            "Über MCP: Wettkämpfe zu Intervals.icu synchronisiert (0 neu, "
            "0 geändert, 1 gelöscht, davon 1 aus 1 MCP-Löschung(en))",
        )
        # The sync job deletes the event and consumes the tombstone.
        reconciler = CompetitionSyncReconciler(server.database_manager(), uuid.uuid4)
        reconciler.clear_tombstones(reconciler.records()[0])
        with server.database_manager().unit_of_work() as db:
            db.execute("UPDATE sync_jobs SET status = 'completed'")
        undone = _undo(turn)
        self.assertEqual(undone["pending_sync"], 1)
        self.assertEqual(
            undone["sync_note"],
            "1 Eintrag war schon bei Intervals.icu oder Garmin gelöscht; er ist "
            "wieder lokal und noch nicht synchronisiert, die nächste "
            "Synchronisierung legt ihn dort neu an.",
        )
        with server.database_manager().reader() as db:
            rows = snapshot_rows.snapshot_rows(db, snapshot_rows.COMPETITION_TABLES)
        race = rows["competitions"][competition]
        self.assertEqual(
            (race["intervals_event_id"], race["external_id"], race["sync_dirty"]),
            (None, None, 1),
        )
        self.assertEqual(race["sync_state"], "local")
        self.assertEqual(race[snapshot_rows.SNAPSHOT_LINKS], [])
        self.assertEqual((rows["competition_sync_tombstones"], rows["kv"]), ({}, {}))
        self.clock.value += mcp_writes.REPLAY_SECONDS + 1
        again = self.call("sync_competitions", _sync())
        self.assertEqual(
            (again["sync_counts"]["created"], again["sync_counts"]["deleted"]),
            (1, 0),
        )

    def test_a_competition_delete_the_sync_skipped_comes_back_linked(self) -> None:
        # Fable on #4442: a sync that leaves the remote event alone (here
        # paired with an activity) still consumes the tombstone; the undo
        # restores the race with its ids and link, not unlinked.
        competition, turn = _skipped_race_delete(self)
        undone = _undo(turn)
        self.assertNotIn("pending_sync", undone)
        with server.database_manager().reader() as db:
            rows = snapshot_rows.snapshot_rows(db, snapshot_rows.COMPETITION_TABLES)
        race = rows["competitions"][competition]
        self.assertEqual(race["intervals_event_id"], "evt-1")
        self.assertEqual(
            [link["remote_id"] for link in race[snapshot_rows.SNAPSHOT_LINKS]],
            ["evt-1"],
        )
        self.assertEqual((rows["competition_sync_tombstones"], rows["kv"]), ({}, {}))

    def test_a_skipped_deletion_label_goes_with_its_pruned_snapshot(self) -> None:
        # Orchestrator on #4442: no race name or date stays in kv beyond the
        # snapshot that kept it.
        _competition, turn = _skipped_race_delete(self)
        label = "SELECT key FROM kv WHERE substr(key, 1, 22) = 'competition_tombstone:'"
        with server.database_manager().unit_of_work() as db:
            self.assertEqual(len(db.execute(label).fetchall()), 1)
            # The retention dropped the turn's snapshot; the next store prunes.
            db.execute(
                "DELETE FROM kv WHERE key = ?", (mcp_snapshots.SNAPSHOT_PREFIX + turn,)
            )
            McpSnapshotStore(KeyValueRepository(lambda: "2026-09-08")).store(
                db, "mcp:later", {}, "2026-08-01"
            )
            self.assertEqual(db.execute(label).fetchall(), [])

    def test_a_garmin_link_the_refresh_removal_dropped_never_blocks_the_undo(
        self,
    ) -> None:
        # Fable on #4464: a call moved a linked unit past the Garmin horizon,
        # the removal after a refresh dropped its Garmin link; the undo puts
        # the unit back as it was, without that workout. Any other change still
        # refuses it.
        _old_plan()
        unit = _linked_unit()
        store = McpSnapshotStore(KeyValueRepository(lambda: "2026-09-08"))
        with server.database_manager().unit_of_work() as db:
            before = snapshot_rows.snapshot_rows(db, ("planned_units",))
            db.execute(
                "UPDATE planned_units SET payload = json_set(payload, '$.date', "
                "'2026-10-30') WHERE local_id = ?",
                (unit,),
            )
            after = snapshot_rows.snapshot_rows(db, ("planned_units",))
            reference = store.store(
                db, "mcp:moved", mcp_snapshots.changed_rows(before, after), "2026-08-01"
            )
            db.execute(
                "DELETE FROM remote_links WHERE provider = 'garmin' AND local_id = ?",
                (unit,),
            )
        name = json.loads(before["planned_units"][unit]["payload"])["name"]
        rename = (
            "UPDATE planned_units SET payload = json_set(payload, '$.name', ?) "
            "WHERE local_id = ?"
        )
        with server.database_manager().unit_of_work() as db:
            db.execute(rename, ("Edited", unit))
        with (
            self.assertRaises(AppError) as raised,
            server.database_manager().unit_of_work() as db,
        ):
            store.restore(db, reference)
        self.assertEqual(raised.exception.reason, "snapshot_conflict")
        with server.database_manager().unit_of_work() as db:
            db.execute(rename, (name, unit))
            self.assertEqual(1, store.restore(db, reference))
        with server.database_manager().reader() as db:
            row = snapshot_rows.snapshot_rows(db)["planned_units"][unit]
        self.assertEqual(
            json.loads(before["planned_units"][unit]["payload"])["date"],
            json.loads(row["payload"])["date"],
        )
        self.assertEqual(
            ["intervals"],
            [link["provider"] for link in row[snapshot_rows.SNAPSHOT_LINKS]],
        )

    def test_an_automatic_garmin_send_since_never_blocks_the_undo(self) -> None:
        # Fable on #4466: the automatic send gives the changed unit a new Garmin
        # copy; the undo restores the unit with the copy Garmin holds now, and
        # waits while a Garmin refresh is queued or running.
        _old_plan()
        unit = _linked_unit()
        store = McpSnapshotStore(KeyValueRepository(lambda: "2026-09-08"))
        with server.database_manager().unit_of_work() as db:
            before = snapshot_rows.snapshot_rows(db, ("planned_units",))
            db.execute(
                "UPDATE planned_units SET payload = json_set(payload, '$.date', "
                "'2026-09-10') WHERE local_id = ?",
                (unit,),
            )
            after = snapshot_rows.snapshot_rows(db, ("planned_units",))
            reference = store.store(
                db, "mcp:auto", mcp_snapshots.changed_rows(before, after), "2026-08-01"
            )
            db.execute(
                "UPDATE remote_links SET remote_id = 'g-auto' "
                "WHERE provider = 'garmin' AND local_id = ?",
                (unit,),
            )
            db.execute(
                "INSERT OR REPLACE INTO sync_jobs(id, provider, type, status, "
                "payload, requested_by, created_at, updated_at) VALUES "
                "('g1', 'garmin', 'refresh', 'queued', '{}', 'user', 'now', 'now')"
            )
        with (
            self.assertRaises(AppError) as raised,
            server.database_manager().unit_of_work() as db,
        ):
            store.restore(db, reference)
        self.assertEqual(raised.exception.reason, "snapshot_sync_running")
        with server.database_manager().unit_of_work() as db:
            db.execute("UPDATE sync_jobs SET status = 'completed'")
            self.assertEqual(1, store.restore(db, reference))
        with server.database_manager().reader() as db:
            row = snapshot_rows.snapshot_rows(db)["planned_units"][unit]
        self.assertEqual(
            json.loads(before["planned_units"][unit]["payload"])["date"],
            json.loads(row["payload"])["date"],
        )
        self.assertEqual(
            {("garmin", "g-auto"), ("intervals", None)},
            {
                (
                    link["provider"],
                    link["remote_id"] if link["provider"] == "garmin" else None,
                )
                for link in row[snapshot_rows.SNAPSHOT_LINKS]
            },
        )

    def test_a_failed_sync_of_a_unit_delete_is_not_told_as_removed_there(
        self,
    ) -> None:
        # Fable on #4442: only a row that lost a remote id or link counts.
        unit, removed = _delete_linked_unit(self)
        # The sync's remote delete failed: only its error is written.
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "UPDATE planned_units SET sync_error = 'failed' WHERE local_id = ?",
                (unit,),
            )
        undone = _undo(removed["receipt"]["mcp_turn_id"])
        self.assertNotIn("pending_sync", undone)
        with server.database_manager().reader() as db:
            row = snapshot_rows.snapshot_rows(db)["planned_units"][unit]
        self.assertFalse(json.loads(row["payload"]).get("local_deleted"))
        self.assertTrue(row[snapshot_rows.SNAPSHOT_LINKS])

    def test_a_unit_deleted_and_synced_comes_back_unlinked_and_an_edit_refuses(
        self,
    ) -> None:
        # #4438: only what the syncs carrying the delete wrote is accepted; the
        # unit comes back without its Intervals.icu event and Garmin workout.
        unit, removed = _delete_linked_unit(self)
        self.assertTrue(removed["ok"], removed)
        turn = removed["receipt"]["mcp_turn_id"]
        with server.database_manager().reader() as db:
            deleted = snapshot_rows.snapshot_rows(db)["planned_units"][unit]
        plan = {"entries": [{"library_workout_id": unit}]}
        garmin = {"entries": [{"library_workout_id": unit, "remove": True}]}
        caused = {"mcp_deleted": 1, "mcp_turns": [turn]}
        self.assertLessEqual(
            caused.items(), _bounds("start_intervals_plan_sync", plan).items()
        )
        # The Intervals.icu sync carries the delete: the unit's event is gone.
        with server.database_manager().unit_of_work() as db:
            PlannedUnitSyncStateWriter(
                server.PLANNING_REVISION_SERVICE, server.REDACTOR
            ).persist(
                db, unit, "synced", None, None, now="later", clear_remote_event=True
            )
        # A Garmin removal after it is still told as an MCP delete.
        self.assertLessEqual(
            caused.items(), _bounds("push_strength_to_garmin", garmin).items()
        )
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "DELETE FROM remote_links WHERE provider = 'garmin' AND local_id = ?",
                (unit,),
            )
            synced = snapshot_rows.snapshot_rows(db)["planned_units"][unit]
            # Any other change since still refuses the whole undo.
            db.execute(
                "UPDATE planned_units SET payload = json_set(payload, '$.name', "
                "'Edited') WHERE local_id = ?",
                (unit,),
            )
        with self.assertRaises(AppError) as raised:
            _undo(turn)
        self.assertEqual(raised.exception.reason, "snapshot_conflict")
        with server.database_manager().unit_of_work() as db:
            snapshot_rows.restore_snapshot_row(db, "planned_units", unit, synced)
        undone = _undo(turn)
        self.assertEqual(undone["pending_sync"], 1)
        with server.database_manager().reader() as db:
            row = snapshot_rows.snapshot_rows(db)["planned_units"][unit]
        payload = json.loads(row["payload"])
        self.assertFalse(payload.get("local_deleted"))
        self.assertNotIn("remote_event_id", payload)
        self.assertEqual(payload["sync_status"], "local")
        self.assertEqual((row["sync_state"], row["sync_dirty"]), ("local", 1))
        self.assertEqual(
            [link["provider"] for link in row[snapshot_rows.SNAPSHOT_LINKS]],
            ["intervals"],
        )
        self.assertIsNone(row[snapshot_rows.SNAPSHOT_LINKS][0]["remote_id"])
        # The next syncs create it again at both providers.
        self.assertEqual(_bounds("start_intervals_plan_sync", plan)["created"], 1)
        send = {"entries": [{"library_workout_id": unit}]}
        self.assertEqual(_bounds("push_strength_to_garmin", send)["created"], 1)
        # The same delete made again in the app is not the undone turn's
        # (Gitar on #4442).
        with server.database_manager().unit_of_work() as db:
            snapshot_rows.restore_snapshot_row(db, "planned_units", unit, deleted)
        again = _bounds("start_intervals_plan_sync", plan)
        self.assertEqual((again["mcp_deleted"], again["mcp_turns"]), (0, []))


def _checkin_illness() -> str:
    """The stored illness text of the check-in of 07.09."""
    with server.database_manager().reader() as db:
        row = db.execute(
            "SELECT illness FROM athlete_checkins WHERE checkin_date = '2026-09-07'"
        ).fetchone()
    return str((row or {}).get("illness") or "")


class _PairedEventClient:
    """Intervals.icu with the deleted race's event still there, paired with
    an activity, so the competition sync leaves its deletion alone."""

    def __init__(self) -> None:
        self.deleted: list[Any] = []

    def fetch_competition_events(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "evt-1",
                "external_id": COMPETITION_EXTERNAL_PREFIX + "race",
                "name": "Synthetic race",
                "start_date_local": "2026-10-03T08:00:00",
                "type": "Ride",
                "category": "RACE_A",
                "paired_activity_id": "i9",
            }
        ]

    def bulk_delete_events(self, identifiers: list[Any]) -> None:
        self.deleted.append(identifiers)

    def upsert_competition_events(self, events: list[Any]) -> list[Any]:
        return []


def _linked_race() -> str:
    """A competition already at Intervals.icu with its link."""
    server.PLANNING_DATA.competition().save(
        {
            "name": "Synthetic race",
            "event_date": "2026-10-03",
            "sport": "Ride",
            "priority": "A",
        }
    )
    competition = server.PLANNING_DATA.competition().list()[0]["id"]
    with server.database_manager().unit_of_work() as db:
        db.execute(
            "UPDATE competitions SET intervals_event_id='evt-1', "
            "sync_state='synced', sync_dirty=0 WHERE id=?",
            (competition,),
        )
        db.execute(
            "INSERT INTO remote_links(entity_kind, local_id, provider, "
            "remote_id, sync_state) VALUES ('competition', ?, 'intervals', "
            "'evt-1', 'synced')",
            (competition,),
        )
    return competition


def _skipped_race_delete(case: McpWriteTests) -> tuple[str, str]:
    """A full credential's delete of a linked race whose sync then leaves the
    paired event alone; the race and the delete's MCP turn (#4438)."""
    _full(case)
    competition = _linked_race()
    deleted = case.call(
        "delete_competition",
        {
            "competition_id": competition,
            "_request": _request([f"competition:{competition}"]),
        },
    )
    client = _PairedEventClient()
    service = server.PROVIDER_RESYNC.competition_sync_service()
    with (
        patch.object(service, "_config", SimpleNamespace(intervals_api_key="k")),
        patch.object(service, "_client_factory", lambda: client),
    ):
        result = service.sync()
    case.assertEqual(client.deleted, [])
    case.assertEqual(
        [item["reason"] for item in result["skipped_deletions"]], ["paired"]
    )
    return competition, deleted["receipt"]["mcp_turn_id"]


def _delete_linked_unit(case: McpWriteTests) -> tuple[str, dict[str, Any]]:
    """A full credential's delete of the old plan's linked unit (#4438)."""
    _full(case)
    _old_plan()
    unit = _linked_unit()
    state = server.PLANNING_WORKFLOWS.structured_training_state_service().read()
    current = next(item for item in state["planned_units"] if item["local_id"] == unit)
    removed = case.call(
        "apply_training_patch",
        {
            "changes": [
                {
                    "local_id": unit,
                    "action": "delete",
                    "expected_payload_hash": current["expected_payload_hash"],
                }
            ],
            "workouts": [],
            "expected_revision": state["planning_revision"],
            "_request": _request(
                [f"planned_unit:{unit}"],
                period={"start": "2026-09-07", "end": "2026-09-30"},
            ),
        },
    )
    return unit, removed


def _linked_unit() -> str:
    """The old plan's unit as an indoor ride, synced to Intervals.icu and
    sent to Garmin."""
    with server.database_manager().unit_of_work() as db:
        unit = db.execute("SELECT local_id FROM planned_units").fetchone()["local_id"]
        db.execute(
            "UPDATE planned_units SET payload = json_set(json_remove(payload, "
            "'$.type'), '$.sport', 'Ride', '$.environment', 'indoor', "
            "'$.remote_event_id', 'evt-9', '$.sync_status', 'synced'), "
            "external_id = 'ext-9', sync_state = 'synced', sync_dirty = 0 "
            "WHERE local_id = ?",
            (unit,),
        )
        RemoteLinkRepository().refresh_from_slots(
            db, RemoteEntityKind.PLANNED_UNIT, unit
        )
        db.execute(
            "INSERT INTO remote_links(entity_kind, local_id, provider, "
            "remote_id, sync_state) VALUES ('planned_unit', ?, 'garmin', "
            "'g-9', 'synced')",
            (unit,),
        )
    return unit


def _bounds(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """What a full credential's sync of ``arguments`` would count (#4438)."""
    return CoachProposalCreationService(
        server.database_manager(), today=lambda: date(2026, 9, 7)
    ).mcp_sync_bounds(tool, arguments)


def _full(case: McpWriteTests) -> None:
    case.service._limits = _limits(case, "full")


def _replace(scope: list[str]) -> dict[str, Any]:
    revision = server.PLANNING_WORKFLOWS.structured_training_state_service().read()[
        "planning_revision"
    ]
    return {
        "expected_revision": revision,
        "payload": {
            "plan_name": "Neuer Plan",
            "goal": "Synthetic goal",
            "workouts": [_swim("2026-09-10"), _swim("2026-09-12")],
        },
        "_request": _request(
            scope, period={"start": "2026-09-07", "end": "2026-09-30"}
        ),
    }


def _old_plan() -> str:
    server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
        [_swim("2026-09-09")], plan_name="Alter Plan"
    )
    return next(
        plan["id"]
        for plan in server.PLANNING_DATA.training_plan().list()
        if plan["name"] == "Alter Plan"
    )


def _swim(day: str, minutes: int = 30) -> dict[str, Any]:
    """A planned swim from its library template (planned units come only from
    the library), the template created on first use and marked synced."""
    name = "Synthetic swim" if minutes == 30 else f"Synthetic swim {minutes}"
    content = {
        "name": name,
        "sport": "Swim",
        "description": f"- {minutes}m 60% Synthetic easy swim",
        "duration_minutes": minutes,
        "target": "AUTO",
    }
    with server.database_manager().reader() as db:
        row = db.execute(
            "SELECT local_id FROM workout_library "
            "WHERE json_extract(payload, '$.name') = ?",
            (name,),
        ).fetchone()
    template = row["local_id"] if row else None
    if template is None:
        template = server.PLANNING_DATA.workout_library().create_template(content)["id"]
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "UPDATE workout_library SET sync_state='synced', sync_dirty=0 "
                "WHERE local_id=?",
                (template,),
            )
    return {
        **content,
        "date": day,
        "rationale": "Synthetic training goal",
        "template_id": template,
    }


def _plans() -> dict[str, str]:
    return {
        plan["name"]: plan["status"]
        for plan in server.PLANNING_DATA.training_plan().list()
    }


def _planning_rows() -> dict[str, Any]:
    with server.database_manager().reader() as db:
        rows = snapshot_rows.snapshot_rows(db)
    return {table: rows[table] for table in ("planned_units", "training_plans")}


def _undo(turn_id: str) -> dict[str, Any]:
    return CoachTurnUndoService(
        server.database_manager,
        server.APP.history.undo_service,
        snapshots=McpSnapshotStore(server.APP.key_values),
    ).undo(turn_id)


def _race(race_id: str, day: str) -> None:
    with server.database_manager().unit_of_work() as db:
        db.execute(
            "INSERT INTO competitions (id, name, event_date, sport, priority, "
            "distance, target, course_profile, notes, created_at, updated_at) "
            "VALUES (?, 'Synthetic race', ?, 'Run', 'A', '', '', '', '', 'now', 'now')",
            (race_id, day),
        )


def _sync() -> dict[str, Any]:
    return {
        "reason": "Synthetic sync",
        "_request": _request(
            ["local_competitions", "intervals_sync"],
            target="intervals",
            remote_write=True,
            sync_scope=None,
        ),
    }


def _refresh() -> dict[str, Any]:
    return {"_request": _request(["weather_refresh"], target="weather")}


def _jobs() -> dict[str, tuple[str, str | None]]:
    with server.database_manager().reader() as db:
        rows = db.execute("SELECT id, status, error_class FROM sync_jobs").fetchall()
    return {row["id"]: (row["status"], row["error_class"]) for row in rows}


def _steps(result: dict[str, Any]) -> list[dict[str, Any]]:
    with server.database_manager().reader() as db:
        row = db.execute(
            "SELECT receipt FROM coach_commands WHERE client_turn_id = ?",
            (result["receipt"]["mcp_turn_id"],),
        ).fetchone()
    return json.loads(row["receipt"])["command_receipts"]


def _illness_sync(case: McpWriteTests) -> dict[str, Any]:
    """A reported illness, its replan preview, and the full call that approves
    it and syncs its new illness pause (#4432)."""
    reported = case.call(
        "save_checkin",
        {
            "payload": {"checkin_date": "2026-09-07", "illness": "Erkältung"},
            "_request": _request(["local_checkin"]),
        },
    )
    case.assertTrue(reported["ok"], reported)
    preview = case.call(
        "preview_adaptive_replan", {"_request": _request(["adaptive_replan"])}
    )
    adjustment = preview["id"]
    return {
        "adjustment_id": adjustment,
        "approved": True,
        "sync_illness_to_intervals": True,
        "_request": _request(
            [f"adaptive_replan:{adjustment}", "intervals_sync"],
            target="intervals",
            remote_write=True,
        ),
    }


def _route(method: str, path: str, body: Any = None) -> Any:
    """The app route's JSON answer, after its access check."""
    found = server.HTTP_API.route_table.match(method, path)
    assert found is not None, path
    route, params = found
    handler = Mock()
    handler.read_json.return_value = body
    route.handle(handler, RouteRequest(path, params, {}, {}))
    return handler.send_json.call_args.args[1]


def _threshold_view() -> dict[str, Any]:
    """The profile name, today's run LT1 (bpm, origin) and the run LT2 of the
    general and the indoor heart-rate zones in effect."""
    athlete = server.APP.athlete
    zones = athlete.zones()
    with server.database_manager().reader() as db:
        lt1 = athlete.first_thresholds().dated(db).on(Sport.RUN, date(2026, 9, 7))
        found = [
            zones.effective_on(db, HEART_RATE, Sport.RUN, indoor=indoor)
            for indoor in (False, True)
        ]
    return {
        "name": athlete.profile().get()["name"],
        "lt1": None if lt1 is None else (lt1.bpm, lt1.origin),
        "hr": None if found[0] is None else found[0].threshold,
        "indoor": None if found[1] is None else found[1].threshold,
    }


def _set_state(state: dict[str, Any]) -> None:
    with server.database_manager().unit_of_work() as db:
        server.APP.key_values.set(db, "mcp_write_state", json.dumps(state))


def _state() -> dict[str, Any]:
    with server.database_manager().reader() as db:
        return json.loads(server.APP.key_values.get(db, "mcp_write_state") or "{}")


if __name__ == "__main__":
    unittest.main()
