"""Coach writes over MCP (#4389, mcp-desktop-interface MD4, MD5, MD12; CA20)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from support import (
    canonical_backfill_stopped,
    isolated_server,
    metric_export_stopped,
    reset_application_state,
)

import server
from backend import change_history
from backend.coach import mcp_writes
from backend.coach.turn_undo import CoachTurnUndoService
from backend.coach.write_gate import MCP_AUTHORITY, check_write
from backend.errors import AppError
from backend.planning import plan_guard_service

CREDENTIAL = "a1b2c3d4"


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
        service._limits = mcp_writes.McpWriteLimits(lambda _credential: True)
        self.service = service

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.service.call(CREDENTIAL, name, arguments)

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
        turns = self.service.recent_turns()
        self.assertEqual(turns[0]["client_turn_id"], receipt["mcp_turn_id"])
        self.assertEqual(turns[0]["credentials"], [CREDENTIAL])

    def test_the_server_sets_provenance_and_never_a_remote_write(self) -> None:
        arguments = _meal()
        arguments["_request"] = _request(
            ["local_nutrition"],
            remote_write=True,
            sync_scope="all_pending",
            source_message_ids=[1, 2],
        )
        result = self.call("save_nutrition_entry", arguments)
        self.assertTrue(result["ok"], result)
        with server.database_manager().reader() as db:
            receipt = json.loads(
                db.execute(
                    "SELECT receipt FROM coach_commands WHERE client_turn_id = ?",
                    (result["receipt"]["mcp_turn_id"],),
                ).fetchone()["receipt"]
            )
        request = receipt["command_receipts"][0]["request"]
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
        self.service._limits = mcp_writes.McpWriteLimits(lambda _credential: False)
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
            for turn in self.service.recent_turns()
            if turn["client_turn_id"] == first
        )
        self.assertTrue(undone["undone_at"])

    def test_external_food_calls_are_limited_per_hour(self) -> None:
        limits = mcp_writes.McpWriteLimits(lambda _credential: True)
        self.service._limits = limits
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


if __name__ == "__main__":
    unittest.main()
