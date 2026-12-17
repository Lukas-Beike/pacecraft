"""Coach writes over MCP (#4389, mcp-desktop-interface MD4, MD5, MD12; CA20)."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

from support import isolated_server, reset_application_state

import server
from backend import change_history
from backend.canonical.vocabulary import (
    ZoneConfigurationMetric,
)
from backend.coach import mcp_snapshots, mcp_surface, mcp_writes
from backend.coach.mcp_credentials import McpCredentialStore
from backend.coach.mcp_packs import McpContextPacks
from backend.coach.mcp_snapshots import McpSnapshotStore
from backend.coach.turn_undo import CoachTurnUndoService
from backend.coach.write_gate import check_write
from backend.errors import AppError, DatabaseBusyError
from backend.nutrition.food_database import FoodDatabaseService
from backend.providers.open_food_facts import OpenFoodFactsClient

CREDENTIAL = "a1b2c3d4"
PEER = "192.168.1.30"
HEART_RATE = ZoneConfigurationMetric.HEART_RATE


def _limits(case: McpWriteTests, authority: str | None) -> mcp_writes.McpWriteLimits:
    """Limits whose store answers ``authority``; pushes are collected on the case."""
    return mcp_writes.McpWriteLimits(
        lambda _credential, _peer: authority,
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
        self.assertIn("Fuelcraft-App", replaced["message"])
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

    def test_records_written_via_mcp_are_named_in_the_coach_context(self) -> None:
        self.call("save_nutrition_entry", _meal())
        with server.database_manager().reader() as db:
            written = change_history.mcp_written_records(db)
        self.assertEqual(len(written), 1)
        self.assertTrue(written[0].startswith("nutrition_entry:"))
        context = server.APP.coach_read_tools.context_service().build(
            frozenset({"mcp_changes"})
        )
        self.assertIn(written[0], context["mcp_changes"]["mcp_written_records"])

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

    def test_several_full_credentials_are_named(self) -> None:
        # Two Schreibend credentials (#4533): another client's identical call
        # is its own, both are named by label.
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

    def test_no_count_of_writes_in_a_day_or_a_turn_denies_a_write(self) -> None:
        # The retired cap counters an older release stored go with the next write.
        _set_state({"daily": {"day": "2026-01-01", "count": 3}, "full_caps": {"x": 1}})
        # 65 meals in one day and turn: past the former 25 writes of a turn and
        # the 60 of a day (#4836).
        for number in range(65):
            result = self.call("save_nutrition_entry", _meal(f"Meal {number}"))
            self.assertTrue(result["ok"], (number, result))
        with server.database_manager().reader() as db:
            count = db.execute("SELECT COUNT(*) AS n FROM nutrition_logs").fetchone()[
                "n"
            ]
        self.assertEqual(count, 65)
        self.assertEqual(1, len(self.service.recent_turns()["turns"]))
        self.assertNotIn("daily", _state())
        self.assertNotIn("full_caps", _state())

    def test_product_gaps_fill_as_one_bulk_that_undoes_from_its_snapshot(
        self,
    ) -> None:
        # #4595: two or more products are one bulk; only empty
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
        # A bulk keeps a turn of its own with its snapshot.
        self.assertTrue(self.service.recent_turns()["turns"][0]["undoable"])
        self.assertEqual("undone", _undo(filled["receipt"]["mcp_turn_id"])["status"])
        self.assertEqual(before, rows())
        # No limit on bulk calls in 24 hours: five more run, each undoable.
        for index in range(5):
            again = fill(
                [
                    {"id": ids[0], "values": {"fat_g": index + 1}, "origin": "manual"},
                    {"id": ids[1], "values": {"fat_g": 1}, "origin": "manual"},
                ]
            )
            self.assertTrue(again["ok"], again)
            _undo(again["receipt"]["mcp_turn_id"])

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

    def test_the_favorite_of_an_unstored_food_id_never_fetches_inside_a_write(
        self,
    ) -> None:
        # #4993: only the app's route stores a search hit; the tool keeps its 404.
        with patch.object(OpenFoodFactsClient, "product") as fetched:
            denied = self.call(
                "manage_nutrition_products",
                {
                    "payload": {
                        "action": "favorite",
                        "id": "off:4006381333931",
                        "favorite": True,
                    },
                    "_request": _request(["local_nutrition"]),
                },
            )
        fetched.assert_not_called()
        self.assertFalse(denied["ok"], denied)
        with server.database_manager().reader() as db:
            stored = db.execute(
                "SELECT COUNT(*) AS n FROM nutrition_products WHERE origin <> 'own'"
            ).fetchone()["n"]
        self.assertEqual(0, stored)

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
        resync = {"full_resync": True, "_request": {"target": "garmin"}}
        for full, reason in (
            (True, "full_resync_not_requested"),
            (False, "mcp_scope_denied"),
        ):
            with self.subTest(full=full):
                decision = check_write(
                    "start_provider_refresh", full=full, arguments=resync
                )
                self.assertEqual(decision.reason, reason)

    def test_copied_drafts_undo_with_their_turn_and_a_template_save_has_no_undo(
        self,
    ) -> None:
        # #5004: drafts a copy or a template plans are tracked changes; a template
        # lives in key/value state outside the change history.
        eaten = self.call("save_nutrition_entry", _meal())["entry"]["id"]
        scope = _request(["local_nutrition"])
        self.clock.value += 4000
        copied = self.call(
            "copy_meals_as_drafts",
            {"ids": [eaten], "meal_date": "2026-09-08", "_request": scope},
        )
        self.assertTrue(copied["ok"], copied)
        self.assertEqual(
            ["Mahlzeiten als Entwurf kopiert"], copied["receipt"]["labels"]
        )
        self.assertTrue(copied["receipt"]["undoable"])
        turn = copied["receipt"]["mcp_turn_id"]
        self.assertEqual(
            1, len(server.APP.nutrition.diary_service().drafts("2026-09-08"))
        )
        CoachTurnUndoService(
            server.database_manager, server.APP.history.undo_service
        ).undo(turn)
        self.assertEqual([], server.APP.nutrition.diary_service().drafts("2026-09-08"))
        self.clock.value += 4000
        self.service.call(
            CREDENTIAL,
            PEER,
            "save_nutrition_entry",
            {
                "payload": {
                    "meal_date": "2026-08-31",
                    "meal_type": "dinner",
                    "description": "Synthetic dinner",
                    "kcal": 800,
                },
                "_request": scope,
            },
        )
        self.clock.value += 4000
        saved = self.call("save_week_template", {"kind": "taper", "_request": scope})
        self.assertTrue(saved["ok"], saved)
        self.assertEqual(["Wochenvorlage gespeichert"], saved["receipt"]["labels"])
        self.assertFalse(saved["receipt"]["undoable"])
        self.clock.value += 4000
        applied = self.call(
            "apply_week_template",
            {"kind": "taper", "start_date": "2026-09-08", "_request": scope},
        )
        self.assertEqual((["2026-09-08"], []), (applied["planned"], applied["skipped"]))
        self.assertTrue(applied["receipt"]["undoable"])
        # Without ids the call is refused: it never copies a day as eaten meals.
        self.clock.value += 4000
        with server.database_manager().reader() as db:
            before = db.execute("SELECT COUNT(*) AS n FROM nutrition_logs").fetchone()
        for arguments in ({"meal_date": "2026-09-07"}, {"ids": ["x"] * 31}):
            refused = self.call(
                "copy_meals_as_drafts", {**arguments, "_request": scope}
            )
            self.assertFalse(refused["ok"], refused)
        with server.database_manager().reader() as db:
            after = db.execute("SELECT COUNT(*) AS n FROM nutrition_logs").fetchone()
        self.assertEqual(before["n"], after["n"])

    def test_drafts_off_refuses_every_new_draft_before_a_write_and_hides_the_rest(
        self,
    ) -> None:
        # #5085: "Mahlzeitenvorschläge" off keeps the stored drafts but hides
        # them from every read, refuses each way to a new one before anything
        # is written, and Claude can neither switch it nor miss it in the packs.
        scope = _request(["local_nutrition"])
        diary = server.APP.nutrition.diary_service()
        last_week = _meal()
        last_week["payload"]["meal_date"] = "2026-09-01"
        eaten = self.call("save_nutrition_entry", last_week)["entry"]["id"]
        self.clock.value += 4000
        planned = _meal("Synthetic planned dinner")
        planned["payload"] |= {"meal_date": "2026-09-08", "planned": True}
        kept = self.call("save_nutrition_entry", planned)
        self.assertTrue(kept["ok"], kept)
        self.clock.value += 4000
        self.assertTrue(
            self.call("save_week_template", {"kind": "build", "_request": scope})["ok"]
        )
        gone = diary.log_meal({**planned["payload"], "description": "Weg"})["id"]
        diary.delete_meal(gone)
        with server.database_manager().reader() as db:
            deleted = db.execute(
                "SELECT id, after_hash FROM change_history WHERE entity_id = ?"
                " AND action = 'delete'",
                (gone,),
            ).fetchone()
        profiles = server.ATHLETE_PROFILE_SERVICE
        profiles.patch({"meal_drafts": "off"})
        self.assertEqual([], diary.drafts("2026-09-08"))
        # An undo that would put a draft back is refused too, writing nothing.
        with self.assertRaises(AppError) as raised:
            server.APP.history.undo_service().apply(
                {
                    "change_id": deleted["id"],
                    "expected_current_hash": deleted["after_hash"],
                }
            )
        self.assertEqual("meal_drafts_off", raised.exception.reason)
        with server.database_manager().reader() as db:
            self.assertIsNone(
                db.execute(
                    "SELECT id FROM nutrition_logs WHERE id = ?", (gone,)
                ).fetchone()
            )
        attempts = (
            ("save_nutrition_entry", planned),
            (
                "copy_meals_as_drafts",
                {"ids": [eaten], "meal_date": "2026-09-08", "_request": scope},
            ),
            (
                "apply_week_template",
                {"kind": "build", "start_date": "2026-09-08", "_request": scope},
            ),
            # A hidden draft is taken over by none: it would count.
            (
                "update_nutrition_entry",
                {"id": kept["entry"]["id"], "eaten": True, "_request": scope},
            ),
        )
        with server.database_manager().reader() as db:
            before = db.execute("SELECT COUNT(*) AS n FROM nutrition_logs").fetchone()
        for name, arguments in attempts:
            with self.subTest(tool=name):
                self.clock.value += 4000
                refused = self.call(name, arguments)
                self.assertFalse(refused["ok"], refused)
                self.assertEqual("meal_drafts_off", refused["reason"], refused)
                self.assertIn("Mahlzeitenvorschläge", refused["error"])
        with server.database_manager().reader() as db:
            after = db.execute("SELECT COUNT(*) AS n FROM nutrition_logs").fetchone()
        self.assertEqual(before["n"], after["n"])
        # Claude cannot switch the drafts back on.
        self.clock.value += 4000
        change = {"field": "meal_drafts", "expected_value": "off", "value": ""}
        switched = self.call(
            "update_profile",
            {"changes": [change], "_request": _request(["local_profile"])},
        )
        self.assertEqual("tool_arguments_invalid", switched["reason"], switched)
        self.assertEqual("off", profiles.get()["meal_drafts"])
        # Reads stay, and on again the kept draft is back.
        self.assertEqual(
            [],
            server.APP.coach_read_tools.read_service()
            .execute("read_nutrition", {"date": "2026-09-08"})
            .get("drafts", []),
        )
        profiles.patch({"meal_drafts": ""})
        self.assertEqual(
            [kept["entry"]["id"]], [d["id"] for d in diary.drafts("2026-09-08")]
        )

    def test_replacing_a_week_template_is_denied_and_bulk_drafts_run_in_their_own_turn(
        self,
    ) -> None:
        # #5004: replace stays in the app; two copied meals and an applied
        # template are bulk (a turn of their own, undone through the change
        # history); an apply of more than 30 drafts is refused before any write.
        scope = _request(["local_nutrition"])
        diary = server.APP.nutrition.diary_service()
        first = self.call("save_nutrition_entry", _meal("A"))
        second = self.call("save_nutrition_entry", _meal("B"))
        ids = [first["entry"]["id"], second["entry"]["id"]]
        copied = self.call(
            "copy_meals_as_drafts",
            {"ids": ids, "meal_date": "2026-09-08", "_request": scope},
        )
        self.assertTrue(copied["ok"], copied)
        self.assertNotEqual(
            first["receipt"]["mcp_turn_id"], copied["receipt"]["mcp_turn_id"]
        )
        self.assertTrue(copied["receipt"]["undoable"])
        self.assertEqual(2, len(diary.drafts("2026-09-08")))
        CoachTurnUndoService(
            server.database_manager, server.APP.history.undo_service
        ).undo(copied["receipt"]["mcp_turn_id"])
        self.assertEqual([], diary.drafts("2026-09-08"))
        # A week of 35 meals: 20 on day 1 (7 days ago), 15 on day 2.
        for day, count in (("2026-08-31", 20), ("2026-09-01", 15)):
            for number in range(count):
                diary.log_meal(
                    {
                        "meal_date": day,
                        "meal_type": "snack",
                        "description": f"Synthetic bite {number}",
                        "kcal": 50,
                    }
                )
        saved = self.call("save_week_template", {"kind": "build", "_request": scope})
        self.assertTrue(saved["ok"], saved)
        replaced = self.call(
            "save_week_template",
            {"kind": "build", "replace": True, "_request": scope},
        )
        self.assertEqual("impact_not_confirmed", replaced["gate_reason"])
        refused = self.call(
            "apply_week_template",
            {"kind": "build", "start_date": "2026-09-07", "_request": scope},
        )
        self.assertFalse(refused["ok"], refused)
        self.assertEqual("too_many_drafts", refused["reason"])
        self.assertIn("mit days einen Teil der Woche planen", refused["error"])
        self.assertEqual([], diary.drafts("2026-09-07"))
        # The week in two calls by template day; a bad days is refused before a write.
        start = "2026-09-07"
        bad = self.call(
            "apply_week_template",
            {"kind": "build", "start_date": start, "days": [8], "_request": scope},
        )
        self.assertFalse(bad["ok"], bad)
        planned = []
        for days in ([1], [2]):
            self.clock.value += 4000
            part = self.call(
                "apply_week_template",
                {"kind": "build", "start_date": start, "days": days, "_request": scope},
            )
            self.assertTrue(part["ok"], part)
            planned += part["planned"]
        self.assertEqual(["2026-09-07", "2026-09-08"], planned)
        self.assertEqual((20, 15), tuple(len(diary.drafts(day)) for day in planned))
        # A call that plans no day (both days hold drafts now) pushes nothing.
        pushes = len(self.pushes)
        self.clock.value += 4000
        nothing = self.call(
            "apply_week_template",
            {"kind": "build", "start_date": start, "days": [1], "_request": scope},
        )
        self.assertEqual(("unchanged", []), (nothing["status"], nothing["planned"]))
        self.assertEqual(pushes, len(self.pushes))

    def test_a_read_credential_is_denied_every_write(self) -> None:
        for tool in (
            "delete_competition",
            "sync_competitions",
            "update_profile",
            "copy_meals_as_drafts",
            "save_week_template",
            "apply_week_template",
        ):
            with self.subTest(tool=tool):
                decision = check_write(tool, full=False, arguments={})
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.reason, "mcp_scope_denied")

    def test_the_authority_is_read_from_the_store_with_its_bound_client(self) -> None:
        store = McpCredentialStore(
            server.database_manager, server.APP.key_values, lambda: "fake-password-1"
        )
        created = store.create(
            "Desktop", "full", confirm_full=True, client_address=PEER
        )
        credential = created["credential"]["id"]
        self.service._limits = mcp_writes.McpWriteLimits(
            store.authority_of, notify=self.pushes.append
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

    def checkin(self, illness_action: str | None = None, **payload: Any) -> Any:
        arguments: dict[str, Any] = {
            "payload": {"checkin_date": "2026-09-07", **payload},
            "_request": _request(["local_checkin"]),
        }
        if illness_action is not None:
            arguments["illness_action"] = illness_action
        return self.call("save_checkin", arguments)

    def test_a_named_meal_delete_runs_alone_and_undoes_only_from_its_snapshot(
        self,
    ) -> None:
        # #4432: own turn, snapshot, counts in receipt and push.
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

    def test_an_undo_copy_of_a_retired_table_is_refused_not_reported_undone(
        self,
    ) -> None:
        # A v35 turn's copy of a planned unit (#4866): no table to put it back.
        entry = {"rows": {"planned_units": {"u1": {"before": None, "after": "d" * 64}}}}
        key = "mcp_snapshot:mcp:c1:turn-v35"
        store = McpSnapshotStore(server.APP.key_values)
        with server.database_manager().unit_of_work() as db:
            server.APP.key_values.set(db, key, json.dumps({"calls": [entry]}))
        reference = {"key": key, "call": 0, "sha256": mcp_snapshots._digest(entry)}
        with (
            self.assertRaises(AppError) as raised,
            server.database_manager().unit_of_work() as db,
        ):
            store.restore(db, reference)
        self.assertEqual(
            (raised.exception.status, raised.exception.reason),
            (409, "snapshot_missing"),
        )

    def test_a_gap_fill_copy_from_before_v42_still_undoes(self) -> None:
        # #5045: a copy taken before the saturated fat column names no such
        # column; the row still counts as left while that column is empty.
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
        product_id = saved["product"]["id"]

        def row() -> dict[str, Any]:
            with server.database_manager().reader() as db:
                found = db.execute(
                    "SELECT * FROM nutrition_products WHERE id = ?", (product_id,)
                ).fetchone()
                return dict(found)

        left = {k: v for k, v in row().items() if k != "saturated_fat_g"}
        before = {**left, "protein_g": None}
        entry = {
            "rows": {
                "nutrition_products": {
                    product_id: {"before": before, "after": mcp_snapshots._digest(left)}
                }
            }
        }
        key = "mcp_snapshot:mcp:c1:turn-v41"
        store = McpSnapshotStore(server.APP.key_values)
        with server.database_manager().unit_of_work() as db:
            server.APP.key_values.set(db, key, json.dumps({"calls": [entry]}))
        reference = {"key": key, "call": 0, "sha256": mcp_snapshots._digest(entry)}
        # A saturated fat set since then is a change: the copy is refused.
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "UPDATE nutrition_products SET saturated_fat_g = 1 WHERE id = ?",
                (product_id,),
            )
        with (
            self.assertRaises(AppError) as raised,
            server.database_manager().unit_of_work() as db,
        ):
            store.restore(db, reference)
        self.assertEqual("snapshot_conflict", raised.exception.reason)
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "UPDATE nutrition_products SET saturated_fat_g = NULL WHERE id = ?",
                (product_id,),
            )
            store.restore(db, reference)
        self.assertEqual({**before, "saturated_fat_g": None}, row())


def _full(case: McpWriteTests) -> None:
    case.service._limits = _limits(case, "full")


def _undo(turn_id: str) -> dict[str, Any]:
    return CoachTurnUndoService(
        server.database_manager,
        server.APP.history.undo_service,
        snapshots=McpSnapshotStore(server.APP.key_values),
    ).undo(turn_id)


def _steps(result: dict[str, Any]) -> list[dict[str, Any]]:
    with server.database_manager().reader() as db:
        row = db.execute(
            "SELECT receipt FROM coach_commands WHERE client_turn_id = ?",
            (result["receipt"]["mcp_turn_id"],),
        ).fetchone()
    return json.loads(row["receipt"])["command_receipts"]


def _set_state(state: dict[str, Any]) -> None:
    with server.database_manager().unit_of_work() as db:
        server.APP.key_values.set(db, "mcp_write_state", json.dumps(state))


def _state() -> dict[str, Any]:
    with server.database_manager().reader() as db:
        return json.loads(server.APP.key_values.get(db, "mcp_write_state") or "{}")


if __name__ == "__main__":
    unittest.main()
