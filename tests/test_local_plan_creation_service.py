"""Focused tests for local plan creation orchestration."""

from __future__ import annotations

import ast
import inspect
import json
import sqlite3
import threading
import unittest
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest.mock import Mock

from backend import change_history
from backend.db import row_factory
from backend.db.repositories import (
    KeyValueRepository,
    PlanningStateRepository,
    TrainingPlanRepository,
)
from backend.db.schema import initialize_schema
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.planning.library_service import WorkoutLibraryService
from backend.planning.local_plan_creation_service import (
    LocalTrainingPlanCreationService,
)
from backend.planning.planned_unit_service import PlannedUnitService
from backend.planning.revision import PlanningRevisionService
from backend.planning.training_plans import TrainingPlanService

NOW = "2026-09-20T09:00:00+00:00"
TODAY = date(2026, 9, 20)
PLAN_ID = "00000000-0000-0000-0000-000000000001"
TEMPLATE_ID = "00000000-0000-0000-0000-000000000002"


class SQLiteUnitOfWork:
    def __init__(self, db: sqlite3.Connection) -> None:
        self.db = db
        self.calls = 0

    @contextmanager
    def reader(self):
        yield self.db

    @contextmanager
    def unit_of_work(self):
        self.calls += 1
        self.db.execute("BEGIN")
        try:
            yield self.db
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise


class RevisionSpy:
    def __init__(self) -> None:
        self.service = PlanningRevisionService(PlanningStateRepository(), lambda: NOW)
        self.calls = 0

    def bump(self, db: sqlite3.Connection) -> None:
        self.calls += 1
        self.service.bump(db)


class LocalPlanCreationServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = row_factory
        initialize_schema(self.db)
        self.db.execute(
            "INSERT INTO planning_state(id, revision, updated_at) VALUES (1, 0, ?)",
            (NOW,),
        )
        self.db.commit()
        self.database_manager = SQLiteUnitOfWork(self.db)
        self.revisions = RevisionSpy()
        self.calendar_conflicts = Mock()
        self.calendar_conflicts.conflicts.return_value = []
        self.calendar_conflicts.constraints.return_value = []
        self.library_service = WorkoutLibraryService(
            self.database_manager, lambda: NOW, lambda: TEMPLATE_ID, Mock()
        )
        self.planned_unit_service = PlannedUnitService(
            self.database_manager,
            self.revisions,
            lambda: NOW,
            lambda: TODAY,
            self._next_unit_id,
            lambda text: text,
            self.calendar_conflicts,
            Mock(),
        )
        self.service = LocalTrainingPlanCreationService(
            self.database_manager,
            TrainingPlanRepository(),
            self.planned_unit_service,
            self.library_service,
            self.calendar_conflicts,
            self.revisions,
            lambda: TODAY,
            lambda: NOW,
            lambda: PLAN_ID,
            Mock(),
        )
        self._unit_number = 10

    def tearDown(self) -> None:
        self.db.close()

    def _next_unit_id(self) -> str:
        value = f"00000000-0000-0000-0000-{self._unit_number:012d}"
        self._unit_number += 1
        return value

    @staticmethod
    def workout(
        workout_date: str = "2026-09-22",
        *,
        name: str = "Easy ride",
        description: str = "- 30m Z2",
        duration: int | str = 30,
        sport: str = "Ride",
        target: str = "POWER",
    ) -> dict[str, object]:
        return {
            "date": workout_date,
            "sport": sport,
            "name": name,
            "description": description,
            "duration_minutes": duration,
            "target": target,
            "rationale": "Build steadily",
        }

    def test_empty_input_keeps_existing_validation_contract(self) -> None:
        for workouts in ([], None, {}):
            with self.subTest(workouts=workouts):
                with self.assertRaises(AppError) as raised:
                    self.service.save(workouts)  # type: ignore[arg-type]
                self.assertEqual(raised.exception.status, 400)
                self.assertEqual(
                    raised.exception.message,
                    "Mindestens eine Einheit ist erforderlich.",
                )
        self.assertEqual(self.database_manager.calls, 0)

    def test_save_normalizes_workout_and_projects_timestamps(self) -> None:
        created = self.service.save(
            [
                {
                    **self.workout(sport="cycling", duration="30", target="bad"),
                    "description": "- 30m Zone 2",
                }
            ]
        )

        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["sport"], "ride")
        self.assertEqual(created[0]["duration_minutes"], 30)
        self.assertEqual(created[0]["planned_duration_s"], 1800)
        self.assertEqual(created[0]["target"], "AUTO")
        self.assertEqual(created[0]["description"], "- 30m Z2")
        self.assertEqual(created[0]["source"], "coach")
        self.assertEqual(created[0]["created_at"], NOW)
        self.assertEqual(created[0]["updated_at"], NOW)

    def test_validate_calendar_allows_multiple_workouts_on_same_date(self) -> None:
        w1 = self.workout(name="Morning Ride")
        w2 = self.workout(name="Evening Strength")

        self.service.validate_calendar([w1, w2])
        self.assertEqual(self.calendar_conflicts.conflicts.call_count, 2)

    def test_validate_calendar_rejects_overlapping_time_windows(self) -> None:
        w1 = {
            **self.workout(),
            "starts_at_local": "2026-09-22T08:00:00",
            "duration_minutes": 60,
        }
        w2 = {
            **self.workout(),
            "starts_at_local": "2026-09-22T08:30:00",
            "duration_minutes": 30,
        }

        with self.assertRaises(AppError) as raised:
            self.service.validate_calendar([w1, w2])

        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(raised.exception.reason, "plan_date_conflict")
        self.assertEqual(
            raised.exception.message,
            "Der Plan enthält zeitlich überschneidende Einheiten für den 2026-09-22.",
        )

    def test_save_creates_multiple_workouts_on_same_date(self) -> None:
        w1 = self.workout(name="Morning Ride", duration=45, description="- 45m Z2")
        w2 = self.workout(
            name="Evening Strength",
            sport="WeightTraining",
            duration=30,
            description="- 30m Core",
        )

        created = self.service.save([w1, w2], plan_name="Two-a-day plan")

        self.assertEqual(len(created), 2)
        self.assertEqual(created[0]["date"], "2026-09-22")
        self.assertEqual(created[1]["date"], "2026-09-22")
        rows = self.db.execute(
            "SELECT local_id, json_extract(payload, '$.name') AS name FROM planned_units WHERE json_extract(payload, '$.date') = '2026-09-22'"
        ).fetchall()
        self.assertEqual(len(rows), 2)

    def test_validate_calendar_rejects_existing_conflict_with_exact_contract(
        self,
    ) -> None:
        self.calendar_conflicts.conflicts.return_value = [
            {"source": "local_competition"}
        ]

        with self.assertRaises(AppError) as raised:
            self.service.validate_calendar([self.workout()])

        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(raised.exception.reason, "plan_date_conflict")
        self.assertEqual(
            raised.exception.message,
            "Für den 2026-09-22 existiert bereits eine lokale Kalendereinheit. Berücksichtige diesen Termin und plane zusätzliche Einheiten an freien Tagen.",
        )

    def test_matching_template_is_reused_with_library_mapping(self) -> None:
        self.db.execute(
            "INSERT INTO workout_library(id, local_id, payload, updated_at) VALUES (?, ?, ?, ?)",
            (
                TEMPLATE_ID,
                TEMPLATE_ID,
                json.dumps(
                    {
                        "id": TEMPLATE_ID,
                        "type": "Ride",
                        "name": "Easy ride",
                        "description": "- 35m Z2 HR",
                        "duration_minutes": 35,
                        "planned_duration_s": 2100,
                        "target": "HR",
                        "test_protocol": "run_step_test",
                    }
                ),
                NOW,
            ),
        )
        self.db.commit()

        created = self.service.save(
            [self.workout(description="- 35m Z2 HR", duration=35, target="HR")]
        )

        self.assertEqual(created[0]["source"], "library")
        self.assertIsNone(created[0]["external_id"])
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) AS n FROM workout_library").fetchone()[
                "n"
            ],
            1,
        )
        self.assertEqual(created[0]["name"], "Easy ride")
        self.assertEqual(created[0]["duration_minutes"], 35)
        self.assertEqual(created[0]["target"], "HR")
        # The unit keeps the template's test protocol itself (#3833).
        self.assertEqual(created[0]["test_protocol"], "run_step_test")
        self.assertTrue(self.service._logger.info.called)

    def test_no_template_match_keeps_coach_payload(self) -> None:
        created = self.service.save(
            [self.workout(name="Different workout", description="- 30m Z1")]
        )

        self.assertEqual(created[0]["source"], "coach")
        self.assertEqual(created[0]["name"], "Different workout")
        self.assertEqual(created[0]["target"], "POWER")
        self.assertNotIn("plan_id", created[0])

    def test_plan_metadata_history_bounds_and_single_revision_bump(self) -> None:
        created = self.service.save(
            [
                self.workout("2026-09-25"),
                self.workout("2026-09-22", name="Second", description="- 30m Z1"),
            ],
            f"  {'P' * 205}  ",
            f" {'G' * 2005} ",
        )

        plan = self.db.execute(
            "SELECT * FROM training_plans WHERE id=?", (PLAN_ID,)
        ).fetchone()
        self.assertEqual(plan["name"], "P" * 200)
        self.assertEqual(plan["goal"], "G" * 2000)
        self.assertEqual(plan["start_date"], "2026-09-22")
        self.assertEqual(plan["end_date"], "2026-09-25")
        self.assertEqual(plan["status"], "planned")
        self.assertEqual(plan["created_at"], NOW)
        self.assertEqual(plan["updated_at"], NOW)
        history = self.db.execute(
            "SELECT entity_type, entity_id, action, diff FROM change_history "
            "WHERE entity_type='training_plan'"
        ).fetchone()
        self.assertEqual(history["entity_id"], PLAN_ID)
        self.assertEqual(history["action"], "create")
        self.assertEqual(
            json.loads(history["diff"])["fields"]["name"]["after"], "P" * 200
        )
        self.assertEqual(len(created), 2)
        self.assertEqual(self.revisions.calls, 1)
        self.assertEqual(self.revisions.service.read(self.db), 1)

    def test_a_batch_undo_of_a_dated_plan_is_not_stale_when_its_units_go_first(
        self,
    ) -> None:
        # #4144: the units' restores follow the plan's days; the plan's own create entry still matches.
        plans = TrainingPlanService(
            self.database_manager,
            TrainingPlanRepository(),
            KeyValueRepository(lambda: NOW),
            self.revisions,
            Mock(),
            lambda: NOW,
        )
        units = PlannedUnitService(
            self.database_manager,
            self.revisions,
            lambda: NOW,
            lambda: TODAY,
            self._next_unit_id,
            lambda text: text,
            self.calendar_conflicts,
            Mock(),
            follow_plans=plans.update_bounds,
        )
        undo = HistoryUndoService(
            self.database_manager,
            ChangeHistoryService(self.database_manager, None),
            None,
            self.library_service,
            None,
            units,
            plans,
            self.revisions,
            profile_mutation_coordinator=threading.RLock(),
        )
        self.service.save(
            [self.workout("2026-09-22"), self.workout("2026-09-24", name="Second")],
            "Aufbau",
        )
        written = [
            {"id": row["id"], "after_hash": row["after_hash"]}
            for row in self.db.execute(
                "SELECT id, entity_type, after_hash FROM change_history ORDER BY rowid"
            ).fetchall()
        ]
        kinds = [
            row["entity_type"]
            for row in self.db.execute(
                "SELECT entity_type FROM change_history ORDER BY rowid"
            ).fetchall()
        ]
        # The plan's create entry is written before its units' entries, as the whole-turn undo reads them.
        self.assertEqual(("training_plan", 2), (kinds[0], kinds.count("planned_unit")))

        with self.database_manager.unit_of_work() as db:
            undo.apply_many(db, written)

        self.assertEqual(
            [], self.db.execute("SELECT id FROM training_plans").fetchall()
        )
        self.assertEqual(
            [], self.db.execute("SELECT local_id FROM planned_units").fetchall()
        )

    def _plan_services(self) -> tuple[TrainingPlanService, PlannedUnitService]:
        plans = TrainingPlanService(
            self.database_manager,
            TrainingPlanRepository(),
            KeyValueRepository(lambda: NOW),
            self.revisions,
            Mock(),
            lambda: NOW,
        )
        units = PlannedUnitService(
            self.database_manager,
            self.revisions,
            lambda: NOW,
            lambda: TODAY,
            self._next_unit_id,
            lambda text: text,
            self.calendar_conflicts,
            Mock(),
            follow_plans=plans.update_bounds,
        )
        return plans, units

    def _unit_rows(self) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT local_id, sync_state, payload FROM planned_units ORDER BY local_id"
        ).fetchall()

    def test_a_unit_naming_a_deleted_plan_reads_as_planless(self) -> None:
        # #4584: an earlier delete left the reference on the unit; reads resolve it against the plan rows.
        _plans, units = self._plan_services()
        self.service.save(
            [self.workout("2026-09-22"), self.workout("2026-09-23", name="Second")],
            "Aufbau",
        )
        self.assertEqual(
            {PLAN_ID}, {unit["plan_id"] for unit in units.list(future_only=True)}
        )

        self.db.execute("DELETE FROM training_plans WHERE id=?", (PLAN_ID,))

        stored = [json.loads(row["payload"]) for row in self._unit_rows()]
        self.assertEqual([PLAN_ID] * 2, [payload["plan_id"] for payload in stored])
        reads = (
            units.list(future_only=True),
            units.list_between(date(2026, 9, 22), date(2026, 9, 24)),
            units.list_for_coach()["local"],
        )
        for read in reads:
            self.assertEqual(2, len(read))
            for unit in read:
                self.assertNotIn("plan_id", unit)
                self.assertNotIn("plan_name", unit)

    def test_deleting_a_plan_clears_its_units_and_one_undo_restores_both(self) -> None:
        plans, units = self._plan_services()
        undo = HistoryUndoService(
            self.database_manager,
            ChangeHistoryService(self.database_manager, None),
            None,
            self.library_service,
            None,
            units,
            plans,
            self.revisions,
            profile_mutation_coordinator=threading.RLock(),
        )
        self.service.save(
            [self.workout("2026-09-22"), self.workout("2026-09-24", name="Second")],
            "Aufbau",
        )
        first, second = (row["local_id"] for row in self._unit_rows())
        # One unit is synced, the other archived: both lose the reference, neither changes its sync state.
        self.db.execute(
            "UPDATE planned_units SET sync_state='synced' WHERE local_id=?", (first,)
        )
        self.db.execute(
            "UPDATE planned_units SET payload=json_set(payload, '$.archived', 1) WHERE local_id=?",
            (second,),
        )
        self.db.commit()
        before = {row["local_id"]: row["sync_state"] for row in self._unit_rows()}

        with change_history.collect_changes() as changes:
            result = plans.update(PLAN_ID, {"action": "delete"})

        self.assertEqual("deleted", result["status"])
        self.assertEqual(3, len(changes))
        self.assertEqual("training_plan", changes[-1]["entity_type"])
        self.assertEqual(
            [], self.db.execute("SELECT id FROM training_plans").fetchall()
        )
        for row in self._unit_rows():
            payload = json.loads(row["payload"])
            self.assertNotIn("plan_id", payload)
            self.assertNotIn("plan_name", payload)
            self.assertEqual(before[row["local_id"]], row["sync_state"])
        self.assertTrue(json.loads(self._unit_rows()[1]["payload"])["archived"])

        with self.database_manager.unit_of_work() as db:
            undo.apply_many(
                db,
                [
                    {"id": item["id"], "after_hash": item["after_hash"]}
                    for item in changes
                ],
            )

        self.assertEqual(
            [PLAN_ID],
            [r["id"] for r in self.db.execute("SELECT id FROM training_plans")],
        )
        for row in self._unit_rows():
            payload = json.loads(row["payload"])
            self.assertEqual(PLAN_ID, payload["plan_id"])
            self.assertEqual("Aufbau", payload["plan_name"])
            self.assertEqual(before[row["local_id"]], row["sync_state"])

    def test_caller_owned_connection_is_not_committed_or_wrapped(self) -> None:
        self.db.execute("BEGIN")
        calls_before = self.database_manager.calls

        created = self.service.save([self.workout()], db=self.db)

        self.assertEqual(len(created), 1)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.database_manager.calls, calls_before)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) AS count FROM planned_units").fetchone()[
                "count"
            ],
            1,
        )
        self.db.rollback()
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) AS count FROM planned_units").fetchone()[
                "count"
            ],
            0,
        )

    def test_owned_transaction_rolls_back_every_write_after_mid_plan_failure(
        self,
    ) -> None:
        real_service = self.planned_unit_service

        class FailingAfterFirstCreate:
            def __init__(self) -> None:
                self.calls = 0

            def create(self, workout, db=None, *, bump_planning_revision=True):
                self.calls += 1
                if self.calls == 2:
                    raise RuntimeError("synthetic planned-unit failure")
                return real_service.create(
                    workout,
                    db=db,
                    bump_planning_revision=bump_planning_revision,
                )

        self.service._planned_unit_service = FailingAfterFirstCreate()

        with self.assertRaisesRegex(RuntimeError, "synthetic planned-unit failure"):
            self.service.save(
                [self.workout(), self.workout("2026-09-23", name="Second")],
                plan_name="Rollback plan",
            )

        for table in ("training_plans", "planned_units", "change_history"):
            with self.subTest(table=table):
                count = self.db.execute(
                    f"SELECT COUNT(*) AS count FROM {table}"
                ).fetchone()["count"]
                self.assertEqual(count, 0)
        self.assertEqual(self.revisions.service.read(self.db), 0)

    def test_ast_forbids_server_imports_and_callback_bundles(self) -> None:
        source = Path(inspect.getfile(LocalTrainingPlanCreationService))
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.assertFalse(any(alias.name == "server" for alias in node.names))
            elif isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, "server")

        service_class = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef)
            and node.name == "LocalTrainingPlanCreationService"
        )
        initializer = next(
            node
            for node in service_class.body
            if isinstance(node, ast.FunctionDef) and node.name == "__init__"
        )
        self.assertEqual(
            [argument.arg for argument in initializer.args.args],
            [
                "self",
                "database_manager",
                "training_plan_repository",
                "planned_unit_service",
                "workout_library_service",
                "calendar_conflict_service",
                "planning_revision_service",
                "today",
                "now",
                "id_factory",
                "logger",
            ],
        )
        self.assertFalse(
            {argument.arg for argument in initializer.args.args}
            & {"callbacks", "dependencies", "service_bundle"}
        )


if __name__ == "__main__":
    unittest.main()
