"""End-to-end contracts for undoing all local changes of one Coach turn."""

from __future__ import annotations

import json
import unittest
import uuid
from unittest.mock import Mock

from server_test_support import ServerTestCase, server
from support import dispatch_route

from backend import change_history
from backend.coach.change_receipts import change_summary
from backend.db import migrations
from backend.errors import AppError

_ROUTE = "/api/change-history/undo-turn"


class CoachTurnUndoTests(ServerTestCase):
    def setUp(self) -> None:
        super().setUp()
        server.ATHLETE_DATA.profile().save({"name": "Ada", "weight_kg": "71"})

    def _coach_turn(self, *, track_library: bool = True) -> str:
        """Record a finished turn that changed the profile and the library."""
        with change_history.collect_changes() as profile_changes:
            server.ATHLETE_DATA.profile().save({"name": "Bea", "weight_kg": "72"})
        with change_history.collect_changes() as library_changes:
            server.PLANNING_DATA.workout_library().create_local_entry(
                {
                    "name": "Easy",
                    "sport": "Ride",
                    "duration_minutes": 30,
                    "description": "- 30m 60%",
                }
            )
        steps = [
            {
                "tool": "update_profile",
                "result": {"ok": True},
                "changes": profile_changes,
            },
            {
                "tool": "manage_training_templates",
                "result": {"ok": True},
                **({"changes": library_changes} if track_library else {}),
            },
        ]
        return self._record_turn(steps, "Ändere Profil und Vorlage")

    def _record_turn(self, steps: list, message: str) -> str:
        turn_id = f"turn-{uuid.uuid4()}"
        receipt = {"command_receipts": steps, "change_summary": change_summary(steps)}
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "INSERT INTO coach_commands(id, client_turn_id, intent, target_system, "
                "status, receipt, created_at, updated_at) "
                "VALUES (?, ?, '{}', 'local', 'completed', ?, 'now', 'now')",
                (str(uuid.uuid4()), turn_id, json.dumps(receipt)),
            )
        return turn_id

    def _undo(self, turn_id: str) -> dict:
        handler = Mock()
        handler.read_json.return_value = {"client_turn_id": turn_id}
        handled = dispatch_route(
            server.HTTP_API.history_undo_post_routes, handler, _ROUTE, method="POST"
        )
        self.assertTrue(handled)
        status, payload = handler.send_json.call_args.args
        self.assertEqual(status, 200)
        return payload

    def _summary(self, turn_id: str) -> dict:
        with server.database_manager().reader() as db:
            row = db.execute(
                "SELECT receipt FROM coach_commands WHERE client_turn_id=?",
                (turn_id,),
            ).fetchone()
        return json.loads(row["receipt"])["change_summary"]

    def _library(self) -> list:
        return server.PLANNING_DATA.workout_library().list(include_archived=True)

    def test_turn_changes_undo_together(self) -> None:
        turn_id = self._coach_turn()

        self.assertEqual(
            self._summary(turn_id),
            {
                "labels": ["Profil aktualisiert", "Trainingsvorlagen bearbeitet"],
                "undoable": True,
                "undone_at": None,
                "details": ["Profil: Name Ada → Bea", "Easy: neu"],
            },
        )

        result = self._undo(turn_id)

        self.assertEqual(result["status"], "undone")
        self.assertTrue(result["remote_untouched"])
        self.assertTrue(result["coach_changes"]["undone_at"])
        self.assertEqual(server.ATHLETE_DATA.profile().get()["name"], "Ada")
        self.assertFalse(self._library())
        self.assertEqual(self._summary(turn_id), result["coach_changes"])
        with self.assertRaises(AppError) as repeated:
            self._undo(turn_id)
        self.assertEqual(repeated.exception.status, 409)

    def test_an_in_app_turn_rewritten_by_schema_v35_still_undoes_together(
        self,
    ) -> None:
        # #4404, BR-R1: the upgrade keeps only what undo reads of an in-app
        # receipt; the conversation text, usage and context go.
        turn_id = self._coach_turn()
        with server.database_manager().unit_of_work() as db:
            stored = json.loads(
                db.execute(
                    "SELECT receipt FROM coach_commands WHERE client_turn_id=?",
                    (turn_id,),
                ).fetchone()["receipt"]
            )
            for step in stored["command_receipts"]:
                step["request"] = {"summary": "Ändere Profil und Vorlage"}
                step["result"]["refreshed_athlete_context"] = {"profile": {}}
            stored |= {"status": "completed", "message": "Antwort", "usage": {"n": 1}}
            db.execute(
                "UPDATE coach_commands SET receipt=?, conversation_id='conv_1' "
                "WHERE client_turn_id=?",
                (json.dumps(stored), turn_id),
            )
            migrations._v35_rows(db)
            receipt = json.loads(
                db.execute(
                    "SELECT receipt FROM coach_commands WHERE client_turn_id=?",
                    (turn_id,),
                ).fetchone()["receipt"]
            )
        self.assertEqual(set(receipt), {"status", "change_summary", "command_receipts"})
        self.assertEqual(
            [set(step) for step in receipt["command_receipts"]],
            [{"tool", "changes", "result"}] * 2,
        )

        result = self._undo(turn_id)

        self.assertEqual(result["status"], "undone")
        self.assertEqual(server.ATHLETE_DATA.profile().get()["name"], "Ada")
        self.assertFalse(self._library())

    def test_a_record_changed_after_the_turn_aborts_the_whole_undo(self) -> None:
        turn_id = self._coach_turn()
        server.ATHLETE_DATA.profile().save({"name": "Cleo", "weight_kg": "72"})

        with self.assertRaises(AppError) as stale:
            self._undo(turn_id)

        self.assertEqual(stale.exception.status, 409)
        self.assertEqual(server.ATHLETE_DATA.profile().get()["name"], "Cleo")
        self.assertEqual(len(self._library()), 1)
        self.assertIsNone(self._summary(turn_id)["undone_at"])
        undo_rows = [
            item
            for item in server.HISTORY.change_history_service().list()
            if item["action"] == "undo"
        ]
        self.assertEqual(undo_rows, [])

    def test_a_turn_with_untracked_writes_cannot_be_undone(self) -> None:
        turn_id = self._coach_turn(track_library=False)
        self.assertFalse(self._summary(turn_id)["undoable"])

        with self.assertRaises(AppError) as refused:
            self._undo(turn_id)

        self.assertEqual(refused.exception.status, 409)
        self.assertEqual(server.ATHLETE_DATA.profile().get()["name"], "Bea")
        self.assertEqual(len(self._library()), 1)

    def test_a_stored_turn_with_a_retired_tool_fails_closed(self) -> None:
        # A turn of an earlier release holds the changes of a tool that is gone
        # (delete_body_entry): its summary says undoable, but the tool is no
        # longer tracked, so the whole undo answers 409 and restores nothing.
        with change_history.collect_changes() as profile_changes:
            server.ATHLETE_DATA.profile().save({"name": "Bea", "weight_kg": "72"})
        tracked = [
            {
                "tool": "update_profile",
                "result": {"ok": True},
                "changes": profile_changes,
            }
        ]
        retired = {
            "tool": "delete_body_entry",
            "result": {"ok": True},
            "changes": [{"id": "c-old", "entity_type": "weight_entry"}],
        }
        turn_id = f"turn-{uuid.uuid4()}"
        summary = change_summary(tracked)
        assert summary is not None
        receipt = {
            "command_receipts": [*tracked, retired],
            "change_summary": {**summary, "undoable": True},
        }
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "INSERT INTO coach_commands(id, client_turn_id, intent, target_system, "
                "status, receipt, created_at, updated_at) "
                "VALUES (?, ?, '{}', 'local', 'completed', ?, 'now', 'now')",
                (str(uuid.uuid4()), turn_id, json.dumps(receipt)),
            )

        with self.assertRaises(AppError) as refused:
            self._undo(turn_id)

        self.assertEqual(refused.exception.status, 409)
        self.assertEqual(server.ATHLETE_DATA.profile().get()["name"], "Bea")
        self.assertIsNone(self._summary(turn_id)["undone_at"])

    def test_unknown_and_invalid_turns_are_rejected(self) -> None:
        for turn_id, status in (("", 400), ("x" * 121, 400), ("turn-missing", 404)):
            with (
                self.subTest(turn_id=turn_id[:10]),
                self.assertRaises(AppError) as rejected,
            ):
                self._undo(turn_id)
            self.assertEqual(rejected.exception.status, status)

    def test_undo_references_are_collected_only_inside_the_block(self) -> None:
        with change_history.collect_changes() as changes:
            server.ATHLETE_DATA.profile().save({"name": "Bea", "weight_kg": "72"})
        server.ATHLETE_DATA.profile().save({"name": "Cleo", "weight_kg": "72"})

        self.assertEqual(len(changes), 1)
        self.assertEqual(
            set(changes[0]), {"id", "entity_type", "action", "after_hash", "detail"}
        )
        self.assertEqual(changes[0]["entity_type"], "profile")


if __name__ == "__main__":
    unittest.main()
