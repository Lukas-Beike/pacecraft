"""Planning, profile and sync scenarios of the MCP write tools (#4404).

The scripted calls run through the MCP surface of a writing credential, the
path every client uses since the in-app dialogue is gone: the atomic training
patch, the plan replace, the profile patch and the selected sync keep their
guards. The coverage matrix of every offered tool is in
``test_coach_tool_coverage``; the MCP authority's denials are in
``test_mcp_writes``.
"""

import json
import unittest
from unittest.mock import patch

from dialogue_harness import McpDialogueHarness, server
from support import athlete_checkin

from backend.coach.authorization import validate_request


class McpPlanningScenarioTests(McpDialogueHarness, unittest.TestCase):
    def test_request_period_matches_existing_730_day_plan_contract(self):
        request = {
            "summary": "Sparse long plan",
            "source_message_ids": [1],
            "target": "local",
            "scope": ["local_plan"],
            "period": {"start": "2026-09-07", "end": "2028-09-06"},
            "constraints": [],
            "remote_write": False,
            "sync_scope": None,
        }
        self.assertEqual(
            validate_request(request, {1}, 1)["period"]["end"], "2028-09-06"
        )
        request["period"]["end"] = "2028-09-07"
        with self.assertRaises(ValueError):
            validate_request(request, {1}, 1)

    def test_a_follow_up_moves_and_adds_atomically(self):
        existing = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout()], plan_name="September"
        )[0]
        before = self.state()
        result, _ = self.turn(
            "Morgen die Oberkörper Kraft + Mobility Einheit. Mittwoch ein Lauf.",
            [
                lambda _: self.call(
                    "apply_training_patch",
                    {
                        "changes": [
                            {
                                "local_id": existing["id"],
                                "action": "update",
                                "date": "2026-09-08",
                                "expected_payload_hash": before["planned_units"][0][
                                    "expected_payload_hash"
                                ],
                            }
                        ],
                        "workouts": [
                            self.workout(name="Lockerer 10-km-Lauf", sport="Run")
                        ],
                        "expected_revision": before["planning_revision"],
                    },
                    [f"planned_unit:{existing['id']}", "local_plan"],
                    {"start": "2026-09-08", "end": "2026-09-09"},
                ),
                {"output_text": "Oberkörper ist Dienstag, der Lauf Mittwoch."},
            ],
        )
        self.assertEqual(
            result["status"],
            "completed",
            [entry["result"].get("error") for entry in result["command_receipts"]],
        )
        units = self.state()["planned_units"]
        self.assertEqual(
            [(item["date"], item["name"]) for item in units],
            [
                ("2026-09-08", "Oberkörper moderat + Core"),
                ("2026-09-09", "Lockerer 10-km-Lauf"),
            ],
        )
        self.assertEqual(units[0]["local_id"], existing["id"])

    def test_a_failed_addition_rolls_back_the_move_and_the_revision(self):
        existing = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [
                {
                    **self.workout(),
                    "starts_at_local": "2026-09-09T08:30:00",
                    "duration_minutes": 30,
                }
            ]
        )[0]
        before = self.state()

        result, _ = self.turn(
            "Dann Dienstag beides",
            [
                lambda _: self.call(
                    "apply_training_patch",
                    {
                        "changes": [
                            {
                                "local_id": existing["id"],
                                "action": "update",
                                "date": "2026-09-08",
                                "starts_at_local": "2026-09-08T08:30:00",
                                "expected_payload_hash": before["planned_units"][0][
                                    "expected_payload_hash"
                                ],
                            }
                        ],
                        "workouts": [
                            {
                                **self.workout("2026-09-08", "Collision"),
                                "starts_at_local": "2026-09-08T08:00:00",
                                "duration_minutes": 60,
                            }
                        ],
                        "expected_revision": before["planning_revision"],
                    },
                    [f"planned_unit:{existing['id']}", "local_plan"],
                    {"start": "2026-09-08", "end": "2026-09-09"},
                ),
                {"output_text": "Gespeichert."},
            ],
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.state(), before)

    def test_a_stale_hash_rolls_back_the_whole_patch(self):
        existing = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout()]
        )[0]
        before = self.state()
        result, _ = self.turn(
            "Dann morgen",
            [
                lambda _: self.call(
                    "apply_training_patch",
                    {
                        "changes": [
                            {
                                "local_id": existing["id"],
                                "date": "2026-09-08",
                                "action": "update",
                                "expected_payload_hash": "0" * 64,
                            }
                        ],
                        "workouts": [],
                        "expected_revision": before["planning_revision"],
                    },
                    [f"planned_unit:{existing['id']}"],
                    {"start": "2026-09-08", "end": "2026-09-09"},
                ),
                {"output_text": "Bitte erneut prüfen."},
            ],
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.state(), before)

    def test_a_bounded_rebuild_preserves_the_units_after_its_period(self):
        entries = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout(), self.workout("2026-10-05", "Nach dem Giro")],
            plan_name="Alter Plan",
        )
        old_plan = server.PLANNING_DATA.training_plan().list()[0]
        before = self.state()
        result, _ = self.turn(
            "Bitte bis zum Giro durchplanen.",
            [
                lambda _: self.call(
                    "replace_training_plan",
                    {
                        "expected_revision": before["planning_revision"],
                        "payload": {
                            "plan_name": "Bis zum Giro",
                            "goal": "Tapering",
                            "workouts": [
                                self.workout("2026-09-08"),
                                self.workout("2026-09-11"),
                            ],
                        },
                    },
                    ["local_plan", "training_plan:" + old_plan["id"]],
                    {"start": "2026-09-07", "end": "2026-10-03"},
                ),
                {"output_text": "Der Zeitraum ist geplant."},
            ],
        )
        self.assertEqual(result["status"], "completed", result)
        units = self.state()["planned_units"]
        self.assertTrue(any(item["local_id"] == entries[1]["id"] for item in units))
        self.assertEqual(
            sorted(item["date"] for item in units),
            ["2026-09-08", "2026-09-11", "2026-10-05"],
        )
        self.assertIn(
            "Bis zum Giro",
            [plan["name"] for plan in server.PLANNING_DATA.training_plan().list()],
        )

    def test_a_change_outside_the_request_period_is_rejected(self):
        existing = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout("2026-10-05")]
        )[0]
        before = self.state()
        result, _ = self.turn(
            "Bis zum Giro",
            [
                lambda _: self.call(
                    "apply_training_patch",
                    {
                        "changes": [
                            {
                                "local_id": existing["id"],
                                "action": "delete",
                                "expected_payload_hash": before["planned_units"][0][
                                    "expected_payload_hash"
                                ],
                            }
                        ],
                        "expected_revision": before["planning_revision"],
                    },
                    [f"planned_unit:{existing['id']}"],
                    {"start": "2026-09-07", "end": "2026-10-03"},
                ),
                {"output_text": "Nicht geändert."},
            ],
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.state(), before)

    def test_a_different_target_id_cannot_escape_the_action_scope(self):
        # Two days: a second race of the sport on one day needs a reason (#3080).
        for name, day in (("First", "2026-10-03"), ("Second", "2026-10-04")):
            server.PLANNING_DATA.competition().save(
                {"name": name, "event_date": day, "sport": "Ride", "priority": "A"}
            )
        one, two = server.PLANNING_DATA.competition().list()
        result, _ = self.turn(
            "Den ersten Wettkampf entfernen",
            [
                lambda _: self.call(
                    "delete_competition",
                    {"competition_id": two["id"]},
                    [f"competition:{one['id']}"],
                ),
                {"output_text": "Nicht entfernt."},
            ],
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(server.PLANNING_DATA.competition().list()), 2)

    def test_a_new_workout_requires_the_local_creation_scope(self):
        self.workout()  # its library template exists before the snapshot
        before = self.state()
        result, _ = self.turn(
            "Morgen Oberkörper",
            [
                lambda _: self.call(
                    "apply_training_patch",
                    {
                        "workouts": [self.workout("2026-09-08")],
                        "expected_revision": before["planning_revision"],
                    },
                    [],
                    {"start": "2026-09-08", "end": "2026-09-08"},
                ),
                {"output_text": "Nicht gespeichert."},
            ],
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.state(), before)

    def test_an_archived_plan_cannot_be_replaced_as_the_current_plan(self):
        server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout()], plan_name="Archived"
        )
        plan = server.PLANNING_DATA.training_plan().list()[0]
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "UPDATE training_plans SET status='archived' WHERE id=?", (plan["id"],)
            )
        before = self.state()
        result, _ = self.turn(
            "Diesen Plan ersetzen",
            [
                lambda _: self.call(
                    "replace_training_plan",
                    {
                        "payload": {
                            "plan_name": "New",
                            "workouts": [self.workout("2026-09-08")],
                        },
                        "expected_revision": before["planning_revision"],
                    },
                    [f"training_plan:{plan['id']}"],
                    {"start": "2026-09-08", "end": "2026-09-09"},
                ),
                {"output_text": "Nicht ersetzt."},
            ],
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.state(), before)

    def test_a_revision_conflict_is_corrected_after_reading_the_current_state(self):
        before = self.state()

        def apply(revision):
            return self.call(
                "apply_training_patch",
                {
                    "expected_revision": revision,
                    "workouts": [self.workout()],
                    "changes": [],
                },
                ["local_plan"],
                {"start": "2026-09-09", "end": "2026-09-09"},
            )

        result, _ = self.turn(
            "Dann Mittwoch Oberkörper",
            [
                lambda _: apply(before["planning_revision"] + 1),
                lambda _: self.call("read_training_state"),
                lambda _: apply(before["planning_revision"]),
                {"output_text": "Gespeichert."},
            ],
        )
        self.assertEqual(
            [step["result"]["ok"] for step in result["command_receipts"]],
            [False, True, True],
        )
        self.assertEqual(len(self.state()["planned_units"]), 1)

    def test_a_repeated_read_fetches_the_current_revision(self):
        initial = self.state()["planning_revision"]

        def reread(_):
            with server.database_manager().unit_of_work() as db:
                server.PLANNING_REVISION_SERVICE.bump(db)
            return self.call("read_training_state")

        result, _ = self.turn(
            "Bitte den aktuellen Stand prüfen",
            [
                lambda _: self.call("read_training_state"),
                reread,
                {"output_text": "Aktuellen Stand gelesen."},
            ],
        )
        self.assertEqual(
            [
                step["result"]["planning_revision"]
                for step in result["command_receipts"]
            ],
            [initial, initial + 1],
        )

    def test_a_plan_is_created_and_then_synced_by_two_separate_calls(self):
        before = self.state()
        result, _ = self.turn(
            "Morgen Oberkörper, danach zu Intervals übertragen",
            [
                lambda _: self.call(
                    "apply_training_patch",
                    {
                        "changes": [],
                        "workouts": [self.workout("2026-09-08", sport="VirtualRide")],
                        "expected_revision": before["planning_revision"],
                    },
                    ["local_plan"],
                    {"start": "2026-09-08", "end": "2026-09-08"},
                ),
                lambda _: self.call(
                    "start_intervals_plan_sync",
                    {},
                    ["intervals_sync"],
                    target="intervals",
                    remote_write=True,
                    sync_scope="created",
                ),
                {"output_text": "Lokal gespeichert, Synchronisierung beauftragt."},
            ],
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(
            [arguments["_request"]["target"] for _, arguments, _ in self.executed],
            ["local", "intervals"],
        )
        job_ids = result["command_receipts"][-1]["result"]["sync_job_ids"]
        self.assertEqual(len(job_ids), 1)
        with server.database_manager().unit_of_work() as db:
            job = db.execute(
                "SELECT payload FROM sync_jobs WHERE id=?", (job_ids[0],)
            ).fetchone()
        self.assertEqual(len(json.loads(job["payload"])["entries"]), 1)

    def test_a_selected_sync_validates_the_hash_before_changing_state(self):
        unit = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout()]
        )[0]
        before = self.state()
        result, _ = self.turn(
            "Diese Einheit übertragen",
            [
                lambda _: self.call(
                    "start_intervals_plan_sync",
                    {
                        "entries": [
                            {
                                "library_workout_id": unit["id"],
                                "expected_payload_hash": "0" * 64,
                            }
                        ]
                    },
                    ["intervals_sync", f"planned_unit:{unit['id']}"],
                    target="intervals",
                    remote_write=True,
                    sync_scope="selected",
                ),
                {"output_text": "Nicht übertragen."},
            ],
        )
        self.assertEqual(self.state()["planned_units"], before["planned_units"])
        self.assertEqual(
            result["command_receipts"][-1]["result"].get("sync_job_ids", []), []
        )
        self.assertEqual(server.SYNC_JOB_QUEUE.service().list(), [])

    def test_a_sync_with_an_invalid_id_is_repaired_and_queues_only_the_selected_unit(
        self,
    ):
        units = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [
                self.workout("2026-09-09", sport="VirtualRide"),
                self.workout("2026-09-11", sport="VirtualRide"),
            ]
        )
        entry = next(
            item
            for item in server.SYNC_COMMANDS.authority().pending_plan_push_entries()
            if item["library_workout_id"] == units[0]["id"]
        )
        scope = ["intervals_sync", f"planned_unit:{units[0]['id']}"]
        result, _ = self.turn(
            "Bitte zu intervals.icu synchronisieren",
            [
                lambda _: self.call(
                    "start_intervals_plan_sync",
                    {
                        "entries": [
                            {
                                "local_id": units[0]["id"],
                                "expected_payload_hash": entry["expected_payload_hash"],
                            }
                        ]
                    },
                    scope,
                    target="intervals",
                    remote_write=True,
                    sync_scope="selected",
                ),
                lambda _: self.call("read_training_state"),
                lambda _: self.call(
                    "start_intervals_plan_sync",
                    {"entries": [entry]},
                    list(reversed(scope)),
                    target="intervals",
                    remote_write=True,
                    sync_scope="selected",
                ),
                {"output_text": "Synchronisierung beauftragt."},
            ],
        )
        self.assertEqual(
            [step["result"]["ok"] for step in result["command_receipts"]],
            [False, True, True],
        )
        job_ids = result["command_receipts"][-1]["result"]["sync_job_ids"]
        with server.database_manager().unit_of_work() as db:
            job = db.execute(
                "SELECT payload FROM sync_jobs WHERE id=?", (job_ids[0],)
            ).fetchone()
        self.assertEqual(
            [
                item["library_workout_id"]
                for item in json.loads(job["payload"])["entries"]
            ],
            [units[0]["id"]],
        )

    def test_a_sync_after_a_conflict_queues_the_hash_of_the_validated_payload(self):
        unit = server.PLANNING_WORKFLOWS.local_plan_creation_service().save(
            [self.workout()]
        )[0]
        with server.database_manager().unit_of_work() as db:
            row = db.execute(
                "SELECT payload FROM planned_units WHERE local_id=?", (unit["id"],)
            ).fetchone()
            payload = json.loads(row["payload"])
            payload["sync_status"] = "conflict"
            db.execute(
                "UPDATE planned_units SET payload=?, sync_state='conflict' WHERE local_id=?",
                (json.dumps(payload), unit["id"]),
            )
        before = self.state()["planned_units"][0]
        result, _ = self.turn(
            "Diese lokale Einheit zu Intervals übertragen",
            [
                lambda _: self.call(
                    "start_intervals_plan_sync",
                    {
                        "entries": [
                            {
                                "library_workout_id": unit["id"],
                                "expected_payload_hash": before[
                                    "expected_payload_hash"
                                ],
                            }
                        ]
                    },
                    ["intervals_sync", f"planned_unit:{unit['id']}"],
                    target="intervals",
                    remote_write=True,
                    sync_scope="selected",
                ),
                {"output_text": "Beauftragt."},
            ],
        )
        self.assertEqual(result["status"], "completed")
        job_ids = result["command_receipts"][-1]["result"]["sync_job_ids"]
        with server.database_manager().unit_of_work() as db:
            job = db.execute(
                "SELECT payload FROM sync_jobs WHERE id=?", (job_ids[0],)
            ).fetchone()
        queued = json.loads(job["payload"])["entries"][0]["expected_payload_hash"]
        # Resolving rewrites only the sync status, so the content hash stays.
        self.assertEqual(queued, before["expected_payload_hash"])
        self.assertEqual(
            queued, self.state()["planned_units"][0]["expected_payload_hash"]
        )


class McpProfileScenarioTests(McpDialogueHarness, unittest.TestCase):
    def test_a_profile_patch_conflict_is_atomic_and_can_be_repaired(self):
        server.ATHLETE_DATA.profile().save(
            {"name": "Synthetic", "training_background": "Current facts"}
        )
        original = server.ATHLETE_DATA.profile().get()
        changes = [
            {"field": "name", "expected_value": "Synthetic", "value": "Updated"},
            {
                "field": "training_background",
                "expected_value": "Old facts",
                "value": "New facts",
            },
        ]

        def repair(_):
            self.assertEqual(server.ATHLETE_DATA.profile().get(), original)
            return self.call(
                "update_profile",
                {
                    "changes": [
                        changes[0],
                        {
                            "field": "training_background",
                            "expected_value": "Current facts",
                            "value": "Current facts. Daily walking.",
                        },
                    ]
                },
                ["local_profile"],
            )

        result, _ = self.turn(
            "Bitte dauerhaft im Profil merken",
            [
                lambda _: self.call(
                    "update_profile", {"changes": changes}, ["local_profile"]
                ),
                lambda _: self.call("read_profile"),
                repair,
                {"output_text": "Gespeichert."},
            ],
        )
        self.assertEqual(
            [step["result"]["ok"] for step in result["command_receipts"]],
            [False, True, True],
        )
        profile = server.ATHLETE_DATA.profile().get()
        self.assertEqual(profile["name"], "Updated")
        self.assertEqual(
            profile["training_background"], "Current facts. Daily walking."
        )

    def test_a_conflict_in_one_field_does_not_hide_an_independent_save(self):
        server.ATHLETE_DATA.profile().save(
            {"name": "Synthetic", "training_background": "Current facts"}
        )
        result, _ = self.turn(
            "Bitte speichere beide Profilangaben",
            [
                lambda _: self.call(
                    "update_profile",
                    {
                        "changes": [
                            {
                                "field": "training_background",
                                "expected_value": "Old facts",
                                "value": "New facts",
                            },
                        ]
                    },
                    ["local_profile"],
                ),
                lambda _: self.call(
                    "update_profile",
                    {
                        "changes": [
                            {
                                "field": "name",
                                "expected_value": "Synthetic",
                                "value": "Updated",
                            },
                        ]
                    },
                    ["local_profile"],
                ),
                {"output_text": "Teilweise gespeichert."},
            ],
        )
        self.assertEqual(result["status"], "partial")
        self.assertEqual(server.ATHLETE_DATA.profile().get()["name"], "Updated")
        self.assertEqual(
            server.ATHLETE_DATA.profile().get()["training_background"], "Current facts"
        )

    def test_the_profile_rejects_unknown_duplicate_invalid_and_unscoped_changes(self):
        good = {"field": "name", "expected_value": "", "value": "Synthetic"}
        cases = [
            ([good], ["local_checkin"]),
            ([good, good], ["local_profile"]),
            ([{**good, "field": "api_key"}], ["local_profile"]),
            ([{**good, "value": None}], ["local_profile"]),
            ([{**good, "value": "x" * 4001}], ["local_profile"]),
            (
                [
                    good,
                    {
                        "field": "timezone",
                        "expected_value": server.ATHLETE_DATA.profile().get()[
                            "timezone"
                        ],
                        "value": "Mars/Test",
                    },
                ],
                ["local_profile"],
            ),
        ]
        before = server.ATHLETE_DATA.profile().get()
        for changes, scope in cases:
            result, _ = self.turn(
                "Bitte im Profil speichern",
                [
                    lambda _, c=changes, s=scope: self.call(
                        "update_profile", {"changes": c}, s
                    ),
                    {"output_text": "Nicht gespeichert."},
                ],
            )
            self.assertEqual(result["status"], "failed")
            self.assertEqual(server.ATHLETE_DATA.profile().get(), before)

    def test_the_same_write_rephrased_in_its_request_runs_once(self):
        service = server.ATHLETE_DATA.checkin()
        arguments = {
            "payload": {"notes": "Synthetic tired"},
            "_request": self.request(["local_checkin"]),
        }
        with (
            athlete_checkin(server, service),
            patch.object(service, "save_coach", wraps=service.save_coach) as save,
        ):
            first = self.mcp("save_checkin", arguments)
            # The client rewords the summary and retries within the window.
            again = self.writes.call(
                "a1b2c3d4",
                "192.168.1.30",
                "save_checkin",
                {
                    **arguments,
                    "_request": {
                        **arguments["_request"],
                        "summary": "Same request rephrased by the client",
                    },
                },
            )
        self.assertTrue(first["ok"], first)
        self.assertTrue(again["replayed"])
        save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
