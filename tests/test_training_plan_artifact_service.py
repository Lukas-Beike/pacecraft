"""Focused SQLite tests for the local training-plan artifact lifecycle."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path
from typing import cast
from unittest import mock

from support import temp_database

from backend.db import row_factory
from backend.db.schema import initialize_schema
from backend.errors import AppError
from backend.planning.plan_guard_service import PlanCheckError, PlanGuardService
from backend.planning.training_plan_artifact_service import (
    TrainingPlanArtifactService,
)

NOW = "2026-09-20T09:00:00+00:00"
TODAY = date(2026, 9, 20)
ARTIFACT_ID = "00000000-0000-0000-0000-000000000001"


class LocalPlanCreationStub:
    """Write representative plan, unit, and revision rows on the given DB."""

    def __init__(self) -> None:
        self.calendar_error: AppError | None = None
        self.fail_after_writes = False
        self.calendar_calls: list[list[dict[str, object]]] = []

    def validate_calendar(self, workouts: list[dict[str, object]]) -> None:
        self.calendar_calls.append(workouts)
        if self.calendar_error:
            raise self.calendar_error

    def save(
        self,
        workouts: list[dict[str, object]],
        plan_name: str,
        goal: str,
        *,
        db: sqlite3.Connection,
    ) -> list[dict[str, str]]:
        plan_id = "00000000-0000-0000-0000-000000000010"
        unit_id = "00000000-0000-0000-0000-000000000011"
        plan_date = str(workouts[0]["date"])
        db.execute(
            "INSERT INTO training_plans "
            "(id, name, goal, start_date, end_date, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'planned', ?, ?)",
            (plan_id, plan_name, goal, plan_date, plan_date, NOW, NOW),
        )
        db.execute(
            "INSERT INTO planned_units "
            "(id, local_id, payload, sync_dirty, sync_state, sync_conflict, revision, tombstone, created_at, updated_at) "
            "VALUES (?, ?, ?, 1, 'local', '', 0, 0, ?, ?)",
            (
                unit_id,
                unit_id,
                json.dumps(workouts[0], ensure_ascii=False),
                NOW,
                NOW,
            ),
        )
        db.execute(
            "UPDATE planning_state SET revision=revision+1, updated_at=? WHERE id=1",
            (NOW,),
        )
        if self.fail_after_writes:
            raise RuntimeError("late local plan failure")
        return [{"id": unit_id, "plan_id": plan_id}]


NOTE = {
    "code": "run_spike",
    "blocking": False,
    "dates": ["2026-09-22"],
    "message": "Laufsprung",
    "evidence_strength": "medium",
    "evidence": {},
}


class GuardStub:
    """The plan checks: findings appear once a plan exists; a blocked rule raises."""

    def __init__(self, database_manager) -> None:
        self.database_manager = database_manager
        self.block: list[str] = []
        self.accepted: list[str] = []

    def findings(self):
        with self.database_manager.unit_of_work() as db:
            units = db.execute("SELECT COUNT(*) AS n FROM planned_units").fetchone()
        return [dict(NOTE)] if units["n"] else []

    def verify(self, before, accepted, **_kwargs):
        self.accepted = list(accepted)
        if self.block and not set(self.block) <= set(accepted):
            raise PlanCheckError(
                [{**NOTE, "code": code, "blocking": True} for code in self.block]
            )
        return [item for item in self.findings() if item not in before]


class TrainingPlanArtifactServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.database_path = Path(temp_dir) / "planning.sqlite"
        db = sqlite3.connect(self.database_path)
        try:
            db.row_factory = row_factory
            initialize_schema(db)
            db.execute(
                "INSERT INTO planning_state(id, revision, updated_at) VALUES (1, 7, ?)",
                (NOW,),
            )
            db.commit()
        finally:
            db.close()
        self.database_manager = temp_database(
            self,
            path=self.database_path,
            row_factory=row_factory,
            persist_connections=False,
        )
        self.local_plan = LocalPlanCreationStub()
        self.guard = GuardStub(self.database_manager)
        self.ids = iter([ARTIFACT_ID, "00000000-0000-0000-0000-000000000002"])
        self.service = TrainingPlanArtifactService(
            self.database_manager,
            self.local_plan,
            lambda: TODAY,
            lambda: NOW,
            lambda: next(self.ids),
            lambda: cast(PlanGuardService, self.guard),
        )

    @staticmethod
    def arguments() -> dict[str, object]:
        return {
            "payload": {
                "plan_name": "Plan für Läufer",
                "goal": "10-km-Ziel",
                "workouts": [
                    {
                        "date": "2026-09-22",
                        "sport": "rad",
                        "name": " Einheit ",
                        "description": "- 30m Z2",
                        "duration_minutes": "30",
                        "target": "POWER",
                        "rationale": "locker",
                    }
                ],
            }
        }

    def stage(self, *, conversation_id: str = "conversation-a") -> dict[str, object]:
        return self.service.stage(self.arguments(), conversation_id, "turn-a")

    def row(
        self, sql: str, parameters: tuple[object, ...] = ()
    ) -> dict[str, object] | None:
        with self.database_manager.reader() as db:
            return db.execute(sql, parameters).fetchone()

    def count(self, table: str) -> int:
        row = self.row(f"SELECT COUNT(*) AS count FROM {table}")
        assert row is not None
        return int(row["count"])

    def test_stage_normalizes_workouts_and_captures_current_revision(self) -> None:
        result = self.stage()

        self.assertEqual(
            result,
            {
                "ok": True,
                "status": "draft",
                "artifact_id": ARTIFACT_ID,
                "base_revision": 7,
            },
        )
        stored = self.row(
            "SELECT payload, base_revision, status FROM coach_plan_artifacts WHERE id=?",
            (ARTIFACT_ID,),
        )
        self.assertIsNotNone(stored)
        payload_text = str(stored["payload"])
        self.assertIn("Plan für Läufer", payload_text)
        self.assertNotIn(": ", payload_text)
        self.assertNotIn(", ", payload_text)
        payload = json.loads(payload_text)
        workout = payload["workouts"][0]
        self.assertEqual(workout["sport"], "Ride")
        self.assertEqual(workout["name"], "Einheit")
        self.assertEqual(workout["duration_minutes"], 30)
        self.assertEqual(stored["base_revision"], 7)
        self.assertEqual(stored["status"], "draft")
        self.assertEqual(len(self.local_plan.calendar_calls), 1)

    def test_calendar_conflict_creates_no_artifact_row(self) -> None:
        self.local_plan.calendar_error = AppError(
            409, "Kalender belegt.", reason="plan_date_conflict"
        )

        with self.assertRaises(AppError) as raised:
            self.stage()

        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(raised.exception.message, "Kalender belegt.")
        self.assertEqual(raised.exception.reason, "plan_date_conflict")
        self.assertEqual(self.count("coach_plan_artifacts"), 0)

    def test_successful_commit_is_atomic_and_replay_is_idempotent(self) -> None:
        self.stage()

        result = self.service.commit(ARTIFACT_ID, "conversation-a")

        self.assertEqual(result["status"], "committed")
        self.assertEqual(
            result["library_entry_ids"], ["00000000-0000-0000-0000-000000000011"]
        )
        self.assertEqual(
            self.row(
                "SELECT status FROM coach_plan_artifacts WHERE id=?", (ARTIFACT_ID,)
            )["status"],
            "committed",
        )
        self.assertEqual(
            self.row("SELECT revision FROM planning_state WHERE id=1")["revision"], 8
        )
        self.assertEqual(self.count("training_plans"), 1)
        self.assertEqual(self.count("planned_units"), 1)

        replay = self.service.commit(ARTIFACT_ID, "another-conversation")

        self.assertEqual(
            replay,
            {"ok": True, "status": "already_applied", "artifact_id": ARTIFACT_ID},
        )
        self.assertEqual(self.count("training_plans"), 1)

    def test_missing_unavailable_and_corrupt_payload_errors_are_preserved(self) -> None:
        with self.assertRaises(AppError) as missing:
            self.service.commit("missing", "conversation-a")
        self.assertEqual(
            (missing.exception.status, missing.exception.reason),
            (404, "artifact_not_found"),
        )

        self.stage()
        with self.database_manager.unit_of_work() as db:
            db.execute(
                "UPDATE coach_plan_artifacts SET status='superseded' WHERE id=?",
                (ARTIFACT_ID,),
            )
        with self.assertRaises(AppError) as unavailable:
            self.service.commit(ARTIFACT_ID, "conversation-a")
        self.assertEqual(
            (unavailable.exception.status, unavailable.exception.reason),
            (409, "artifact_not_available"),
        )

        with self.database_manager.unit_of_work() as db:
            db.execute(
                "UPDATE coach_plan_artifacts SET status='draft', payload='{' WHERE id=?",
                (ARTIFACT_ID,),
            )
        with self.assertRaises(json.JSONDecodeError):
            self.service.commit(ARTIFACT_ID, "conversation-a")

    def test_conversation_conflict_and_explicit_rebind(self) -> None:
        self.stage()

        with self.assertRaises(AppError) as raised:
            self.service.commit(ARTIFACT_ID, "conversation-b")
        self.assertEqual(
            (raised.exception.status, raised.exception.reason),
            (409, "artifact_conversation_conflict"),
        )
        self.assertEqual(
            self.row(
                "SELECT conversation_id FROM coach_plan_artifacts WHERE id=?",
                (ARTIFACT_ID,),
            )["conversation_id"],
            "conversation-a",
        )

        result = self.service.commit(
            ARTIFACT_ID, "conversation-b", explicit_artifact=True
        )

        self.assertEqual(result["status"], "committed")
        self.assertEqual(
            self.row(
                "SELECT conversation_id FROM coach_plan_artifacts WHERE id=?",
                (ARTIFACT_ID,),
            )["conversation_id"],
            "conversation-b",
        )

    def test_revision_conflict_rejects_stale_draft(self) -> None:
        self.stage()
        with self.database_manager.unit_of_work() as db:
            db.execute("UPDATE planning_state SET revision=revision+1 WHERE id=1")

        with self.assertRaises(AppError) as raised:
            self.service.commit(ARTIFACT_ID, "conversation-a")

        self.assertEqual(
            (raised.exception.status, raised.exception.reason),
            (409, "planning_revision_conflict"),
        )
        self.assertEqual(self.count("training_plans"), 0)
        self.assertEqual(
            self.row(
                "SELECT status FROM coach_plan_artifacts WHERE id=?", (ARTIFACT_ID,)
            )["status"],
            "draft",
        )

    def test_conditional_status_update_conflict_rolls_back_local_plan_writes(
        self,
    ) -> None:
        self.stage()
        with self.database_manager.unit_of_work() as db:
            db.execute(
                "CREATE TRIGGER ignore_artifact_commit BEFORE UPDATE OF status ON coach_plan_artifacts "
                "WHEN NEW.status='committed' BEGIN SELECT RAISE(IGNORE); END"
            )

        with self.assertRaises(AppError) as raised:
            self.service.commit(ARTIFACT_ID, "conversation-a")

        self.assertEqual(
            (raised.exception.status, raised.exception.reason),
            (409, "artifact_revision_conflict"),
        )
        self.assertEqual(self.count("training_plans"), 0)
        self.assertEqual(self.count("planned_units"), 0)
        self.assertEqual(
            self.row("SELECT revision FROM planning_state WHERE id=1")["revision"], 7
        )
        self.assertEqual(
            self.row(
                "SELECT status FROM coach_plan_artifacts WHERE id=?", (ARTIFACT_ID,)
            )["status"],
            "draft",
        )

    def test_late_local_plan_failure_rolls_back_all_writes(self) -> None:
        self.stage()
        self.local_plan.fail_after_writes = True

        with self.assertRaisesRegex(RuntimeError, "late local plan failure"):
            self.service.commit(ARTIFACT_ID, "conversation-a")

        self.assertEqual(self.count("training_plans"), 0)
        self.assertEqual(self.count("planned_units"), 0)
        self.assertEqual(
            self.row("SELECT revision FROM planning_state WHERE id=1")["revision"], 7
        )
        self.assertEqual(
            self.row(
                "SELECT status FROM coach_plan_artifacts WHERE id=?", (ARTIFACT_ID,)
            )["status"],
            "draft",
        )

    def test_commit_names_the_plan_it_created(self) -> None:
        self.stage()

        result = self.service.commit(ARTIFACT_ID, "conversation-a")

        self.assertEqual(result["plan_id"], "00000000-0000-0000-0000-000000000010")

    # The athlete's approval of a draft by its status alone, whoever staged it (#4645).

    def test_lists_a_draft_staged_over_mcp(self) -> None:
        self.stage(conversation_id="mcp:credential-1")

        drafts = self.service.drafts()

        self.assertEqual(len(drafts), 1)
        self.assertEqual(
            {key: drafts[0][key] for key in drafts[0] if key != "plan_check_notes"},
            {
                "id": ARTIFACT_ID,
                "name": "Plan für Läufer",
                "goal": "10-km-Ziel",
                "start_date": "2026-09-22",
                "end_date": "2026-09-22",
                "unit_count": 1,
                "stale": False,
                "created_at": NOW,
            },
        )
        # The trial commit shows the findings and leaves nothing behind.
        self.assertEqual(
            [item["code"] for item in drafts[0]["plan_check_notes"]], ["run_spike"]
        )
        self.assertEqual(self.count("training_plans"), 0)
        self.assertEqual(self.count("planned_units"), 0)
        revision = self.row("SELECT revision FROM planning_state WHERE id=1") or {}
        self.assertEqual(revision["revision"], 7)

    def test_list_leaves_out_closed_drafts_and_marks_a_stale_one(self) -> None:
        self.stage()
        with self.database_manager.unit_of_work() as db:
            db.execute("UPDATE planning_state SET revision=revision+1 WHERE id=1")

        [draft] = self.service.drafts()

        self.assertEqual((draft["stale"], draft["plan_check_notes"]), (True, []))
        # The card says why it cannot be approved instead of looking checked.
        self.assertEqual(
            draft["check_error"], "Der lokale Plan wurde inzwischen geändert."
        )
        self.service.discard(ARTIFACT_ID)
        self.assertEqual(self.service.drafts(), [])

    def test_an_unexpected_trial_failure_marks_only_its_own_draft(
        self,
    ) -> None:
        self.stage()
        calls = []

        def broken(*_args, **_kwargs):
            calls.append(1)
            raise RuntimeError("late failure")

        self.enterContext(mock.patch.object(self.local_plan, "save", broken))
        with self.assertLogs("intervals_coach", "WARNING"):
            [draft] = self.service.drafts()

        # One broken draft shows its own message instead of failing the list.
        self.assertEqual(
            draft["check_error"], "Die Plan-Prüfung ist gerade nicht möglich."
        )
        self.assertEqual(len(calls), 1)

    def test_list_runs_no_trial_while_the_revision_row_is_missing(self) -> None:
        # After a confirmed purge the first write recreates the revision row once;
        # a rolled-back trial would take that reset with it (Fable on #4645).
        with self.database_manager.unit_of_work() as db:
            db.execute("DELETE FROM planning_state")
        self.stage()
        self.enterContext(
            mock.patch.object(
                self.local_plan, "save", side_effect=AssertionError("no trial commit")
            )
        )

        [draft] = self.service.drafts()

        self.assertEqual((draft["stale"], draft["plan_check_notes"]), (False, []))
        self.assertNotIn("check_error", draft)

    def test_list_reports_a_refusal_the_approval_would_give(self) -> None:
        self.stage()
        self.local_plan.calendar_error = None

        def refuse(*_args, **_kwargs):
            raise AppError(409, "Kalender belegt.", reason="plan_date_conflict")

        self.enterContext(mock.patch.object(self.local_plan, "save", refuse))
        [draft] = self.service.drafts()

        self.assertEqual(draft["check_error"], "Kalender belegt.")
        self.assertEqual(draft["plan_check_notes"], [])

    def test_list_returns_the_blocking_findings_of_the_trial(self) -> None:
        self.stage()
        self.guard.block = ["strength_incomplete"]

        [draft] = self.service.drafts()

        self.assertEqual(
            [item["code"] for item in draft["plan_check_notes"]],
            ["strength_incomplete"],
        )
        self.assertIn("strength_incomplete", draft["check_error"])
        self.assertEqual(self.count("training_plans"), 0)

        self.guard.block = ["illness_hard"]
        [draft] = self.service.drafts()
        self.assertTrue(draft["check_error"].startswith("Krankheit gemeldet"))

    def test_approve_commits_an_mcp_draft_with_notes_under_the_same_checks(
        self,
    ) -> None:
        self.stage(conversation_id="mcp:credential-1")

        result = self.service.approve(ARTIFACT_ID)

        self.assertEqual(result["status"], "committed")
        self.assertEqual(result["plan_id"], "00000000-0000-0000-0000-000000000010")
        self.assertEqual(
            [item["code"] for item in result["plan_check_notes"]], ["run_spike"]
        )
        self.assertEqual(self.count("planned_units"), 1)
        self.assertEqual(
            (self.row("SELECT conversation_id FROM coach_plan_artifacts") or {})[
                "conversation_id"
            ],
            "mcp:credential-1",
        )
        replay = self.service.approve(ARTIFACT_ID)
        self.assertEqual(replay["status"], "already_applied")
        self.assertEqual(self.count("training_plans"), 1)

    def test_approve_commits_an_in_app_draft_whose_conversation_schema_v35_cleared(
        self,
    ) -> None:
        # #4404: the upgrade sets an in-app draft's conversation id to NULL;
        # its card still lists it and "Übernehmen" still commits it.
        self.stage()
        with self.database_manager.unit_of_work() as db:
            db.execute("UPDATE coach_plan_artifacts SET conversation_id = NULL")

        self.assertEqual(
            [draft["id"] for draft in self.service.drafts()], [ARTIFACT_ID]
        )
        result = self.service.approve(ARTIFACT_ID)

        self.assertEqual(result["status"], "committed")
        self.assertEqual(self.count("planned_units"), 1)
        self.assertEqual(
            self.row("SELECT conversation_id, status FROM coach_plan_artifacts"),
            {"conversation_id": None, "status": "committed"},
        )

    def test_approve_refuses_a_stale_draft_and_keeps_it_open(self) -> None:
        self.stage()
        with self.database_manager.unit_of_work() as db:
            db.execute("UPDATE planning_state SET revision=revision+1 WHERE id=1")

        with self.assertRaises(AppError) as raised:
            self.service.approve(ARTIFACT_ID)

        self.assertEqual(
            (raised.exception.status, raised.exception.reason),
            (409, "planning_revision_conflict"),
        )
        self.assertEqual(
            raised.exception.message, "Der lokale Plan wurde inzwischen geändert."
        )
        self.assertEqual(self.count("training_plans"), 0)
        self.assertEqual(len(self.service.drafts()), 1)

    def test_approve_rolls_back_on_a_blocking_finding_and_asks_a_second_tap_for_illness(
        self,
    ) -> None:
        self.stage()
        self.guard.block = ["strength_incomplete"]
        with self.assertRaises(PlanCheckError):
            self.service.approve(ARTIFACT_ID)
        self.assertEqual(self.count("planned_units"), 0)

        self.guard.block = ["illness_hard"]
        with self.assertRaises(AppError) as raised:
            self.service.approve(ARTIFACT_ID)
        self.assertEqual(raised.exception.reason, "illness_hard")
        self.assertEqual(self.count("planned_units"), 0)

        result = self.service.approve(ARTIFACT_ID, accept=["illness_hard"])

        self.assertEqual(result["status"], "committed")
        self.assertEqual(self.guard.accepted, ["illness_hard"])

    def test_approve_of_an_unknown_draft_is_not_found(self) -> None:
        with self.assertRaises(AppError) as raised:
            self.service.approve("missing")

        self.assertEqual(raised.exception.reason, "artifact_not_found")

    def test_discard_closes_the_draft_without_a_plan(self) -> None:
        self.stage(conversation_id="mcp:credential-1")

        result = self.service.discard(ARTIFACT_ID)

        self.assertEqual(
            result, {"ok": True, "status": "discarded", "artifact_id": ARTIFACT_ID}
        )
        self.assertEqual(
            (self.row("SELECT status FROM coach_plan_artifacts") or {})["status"],
            "superseded",
        )
        self.assertEqual(self.count("training_plans"), 0)
        with self.assertRaises(AppError) as again:
            self.service.discard(ARTIFACT_ID)
        self.assertEqual(again.exception.reason, "artifact_not_available")
        with self.assertRaises(AppError) as unknown:
            self.service.discard("missing")
        self.assertEqual(unknown.exception.reason, "artifact_not_found")
        with self.assertRaises(AppError) as approved:
            self.service.approve(ARTIFACT_ID)
        self.assertEqual(approved.exception.reason, "artifact_not_available")


if __name__ == "__main__":
    unittest.main()
