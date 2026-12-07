"""Fresh-state regressions for Coach actions and recoverable outcomes."""

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import server_test_support as fixtures
from support import reset_application_state

from backend.errors import AppError
from backend.planning import workouts as planning_workouts

server = fixtures.server


class CoachReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="coach-review-test-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        for target, name, value in (
            (
                server.CONFIG_HOLDER,
                "value",
                replace(server.CONFIG_HOLDER.value, app_password=""),
            ),
            (server, "DATA_DIR", root),
            (server, "DB_PATH", root / "test.db"),
            (server, "LOG_PATH", root / "test.log"),
        ):
            context = patch.object(target, name, value)
            context.start()
            self.addCleanup(context.stop)
        server.initialise_database()
        reset_application_state(server)

    def intent(self, operation, scope, follow=()):
        return {
            "intent": "local_action",
            "operation": operation,
            "target_system": "local",
            "artifact_id": None,
            "ambiguities": [],
            "authorization_scope": list(scope),
            "follow_up_operations": list(follow),
        }

    def call(self, name, arguments, call_id="call-1"):
        return {
            "type": "function_call",
            "name": name,
            "call_id": call_id,
            "arguments": json.dumps(arguments),
        }

    def history_preview(self, change_id, session_csrf_hash="review-session"):
        preview = server.HISTORY.undo_service().preview(change_id)
        proposal = server.COACH_PROPOSALS.creation_service().create(
            preview.pop("proposal"), session_csrf_hash
        )
        return {**preview, "proposed_action": proposal["proposed_action"]}

    def workout(self, offset=0, sport="Run"):
        return {
            "date": (
                server.ATHLETE_CLOCK.now().date() + timedelta(days=50 + offset)
            ).isoformat(),
            "sport": sport,
            "name": "Synthetic session",
            "description": "- 30m 60% Easy session",
            "duration_minutes": 30,
            "target": "AUTO",
        }

    def test_plan_sport_survives_storage_and_provider_projection(self):
        sports = ["Run", "Swim", "WeightTraining", "VirtualRide", "Ride"]
        entries = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout(i, sport) for i, sport in enumerate(sports)]
        )
        stored = ["run", "swim", "strength", "ride", "ride"]
        environments = ["unknown", "unknown", "unknown", "virtual", "unknown"]
        self.assertEqual([entry["sport"] for entry in entries], stored)
        self.assertEqual([entry["environment"] for entry in entries], environments)
        self.assertTrue(all("type" not in entry for entry in entries))
        self.assertEqual(
            [
                entry["sport"]
                for entry in sorted(
                    server.PLANNING_DATA.planned_unit().list(), key=lambda x: x["date"]
                )
            ],
            stored,
        )
        self.assertEqual(
            [
                planning_workouts.workout_event_payload(
                    entry["id"], entry, today=server.ATHLETE_CLOCK.now().date()
                )["type"]
                for entry in entries
            ],
            sports,
        )

    def test_artifact_commits_complete_bounded_plan_and_replays_without_duplicates(
        self,
    ):
        for count in (28, 29, 56, 366):
            with self.subTest(count=count):
                self.setUp()
                payload = {
                    "plan_name": "Synthetic plan",
                    "workouts": [self.workout(i) for i in range(count)],
                }
                artifact = (
                    server.COACH_PLANNING_TOOLS.training_plan_artifact_service().stage(
                        {"payload": payload}, "review-conversation", "stage"
                    )
                )
                intent = self.intent(
                    "commit_training_plan", ["artifact:" + artifact["artifact_id"]]
                )
                intent["artifact_id"] = artifact["artifact_id"]
                kwargs = {
                    "intent": intent,
                    "conversation_id": "review-conversation",
                    "client_turn_id": "commit",
                    "session_csrf_hash": "review-session",
                    "sync_job_ids": [],
                }
                result = server.COACH_TOOL_DISPATCH.service().execute(
                    "commit_training_plan",
                    {"artifact_id": artifact["artifact_id"]},
                    **kwargs,
                )
                replay = server.COACH_TOOL_DISPATCH.service().execute(
                    "commit_training_plan",
                    {"artifact_id": artifact["artifact_id"]},
                    **kwargs,
                )
                self.assertEqual(len(result["library_entry_ids"]), count)
                self.assertEqual(
                    len(server.PLANNING_DATA.planned_unit().list(1000)), count
                )
                self.assertEqual(replay["status"], "already_applied")

    def test_artifact_late_failure_rolls_back_entire_plan_and_revision(self):
        workouts = [self.workout(i) for i in range(56)]
        artifact = server.COACH_PLANNING_TOOLS.training_plan_artifact_service().stage(
            {"payload": {"workouts": workouts, "plan_name": "Atomic"}},
            "review-conversation",
            "stage",
        )
        workouts[-1]["date"] = workouts[0]["date"]
        workouts[-1]["starts_at_local"] = workouts[0]["date"] + "T08:00:00"
        workouts[-1]["duration_minutes"] = 60
        workouts[0]["starts_at_local"] = workouts[0]["date"] + "T08:30:00"
        workouts[0]["duration_minutes"] = 30
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "UPDATE coach_plan_artifacts SET payload=? WHERE id=?",
                (
                    json.dumps({"workouts": workouts, "plan_name": "Atomic"}),
                    artifact["artifact_id"],
                ),
            )
        intent = self.intent(
            "commit_training_plan", ["artifact:" + artifact["artifact_id"]]
        )
        intent["artifact_id"] = artifact["artifact_id"]
        with self.assertRaises(AppError):
            server.COACH_TOOL_DISPATCH.service().execute(
                "commit_training_plan",
                {"artifact_id": artifact["artifact_id"]},
                intent=intent,
                conversation_id="review-conversation",
                client_turn_id="commit",
                session_csrf_hash="review-session",
                sync_job_ids=[],
            )
        self.assertEqual(server.PLANNING_DATA.planned_unit().list(), [])
        self.assertEqual(server.PLANNING_DATA.training_plan().list(), [])
        with server.database_manager().unit_of_work() as db:
            self.assertEqual(
                db.execute(
                    "SELECT status FROM coach_plan_artifacts WHERE id=?",
                    (artifact["artifact_id"],),
                ).fetchone()["status"],
                "draft",
            )

    def test_plan_draft_rejects_an_occupied_date_before_storing_artifact(self):
        workout = self.workout()
        server.PLANNING_DATA.competition().save(
            {"name": "Race", "event_date": workout["date"], "sport": "Ride"}
        )
        intent = self.intent(
            "stage_training_plan", ["local_plan"], ("commit_training_plan",)
        )
        with self.assertRaises(AppError) as error:
            server.COACH_TOOL_DISPATCH.service().execute(
                "stage_training_plan",
                {
                    "payload": {
                        "plan_name": "Conflict",
                        "goal": "Base",
                        "workouts": [workout],
                    }
                },
                intent=intent,
                conversation_id="review-conversation",
                client_turn_id="conflict",
                session_csrf_hash="review-session",
                sync_job_ids=[],
            )
        self.assertEqual(error.exception.reason, "plan_date_conflict")
        with server.database_manager().unit_of_work() as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) AS n FROM coach_plan_artifacts").fetchone()[
                    "n"
                ],
                0,
            )

    def test_template_batch_invalid_second_or_last_has_no_partial_writes(self):
        for position in (1, 2):
            with self.subTest(position=position):
                templates = [
                    {
                        "name": "Synthetic template",
                        "sport": "Run",
                        "duration_minutes": 30,
                    }
                    for _ in range(3)
                ]
                templates[position]["duration_minutes"] = "invalid"
                with self.assertRaises(AppError):
                    server.COACH_TOOL_DISPATCH.service().execute(
                        "manage_training_templates",
                        {"templates": templates},
                        intent=self.intent(
                            "manage_training_templates", ["local_template"]
                        ),
                        conversation_id="review-conversation",
                        client_turn_id="batch",
                        session_csrf_hash="review-session",
                        sync_job_ids=[],
                    )
                self.assertEqual(server.PLANNING_DATA.workout_library().list(), [])

    def test_created_refresh_job_is_readable_only_by_own_turn(self):
        intent = {
            **self.intent(
                "start_provider_refresh", ["garmin_refresh"], ("get_sync_job",)
            ),
            "intent": "remote_sync",
            "target_system": "garmin",
        }
        ids = []
        kwargs = {
            "intent": intent,
            "conversation_id": "review-conversation",
            "client_turn_id": "refresh",
            "session_csrf_hash": "review-session",
            "sync_job_ids": ids,
        }
        job = server.COACH_TOOL_DISPATCH.service().execute(
            "start_provider_refresh", {}, **kwargs
        )
        status = server.COACH_TOOL_DISPATCH.service().execute(
            "get_sync_job", {"job_id": job["sync_job_id"]}, **kwargs
        )
        self.assertEqual(status["job"]["id"], job["sync_job_id"])
        with self.assertRaises(AppError):
            server.COACH_TOOL_DISPATCH.service().execute(
                "get_sync_job",
                {"job_id": job["sync_job_id"]},
                **{**kwargs, "sync_job_ids": []},
            )

    def test_adaptive_apply_after_day_change_preserves_now_past_unit(self):
        today = server.ATHLETE_CLOCK.now().date().isoformat()
        planned = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [
                {
                    **self.workout(),
                    "date": today,
                    "description": "- 60m 60%",
                    "duration_minutes": 60,
                }
            ]
        )[0]
        server.ATHLETE_DATA.checkin().save({"soreness": 8})
        preview = server.PLANNING_WORKFLOWS.adaptive_replan_preview_service().preview()
        self.assertTrue(preview["changes"])
        advanced = server.ATHLETE_CLOCK.now() + timedelta(days=2)
        with patch.object(server.ATHLETE_CLOCK, "now", return_value=advanced):
            applied = server.SYNC_COMMANDS.illness_pause().apply(preview["id"])
        self.assertEqual(applied["status"], "stale")
        self.assertEqual(applied["updated"], 0)
        self.assertEqual(applied["stale"][0]["reason"], "past")
        self.assertEqual(
            server.PLANNING_DATA.planned_unit().list()[0]["duration_minutes"],
            planned["duration_minutes"],
        )
