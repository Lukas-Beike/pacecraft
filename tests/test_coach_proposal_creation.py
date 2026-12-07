"""Tests for binding Coach remote writes to stored state and their manifests."""

from __future__ import annotations

import hashlib
import json
import unittest
from typing import Any

from support import temp_database

from backend.coach import proposal_creation
from backend.coach.proposal_creation import (
    CoachProposalCreationService,
    remote_removal_lines,
)
from backend.db import row_factory
from backend.db.repositories import CompetitionRepository
from backend.errors import AppError
from backend.planning.planned_units import plan_push_payload_hash

_LOCAL_IDS = {"act_wahoo": "wahoo-1", "act_garmin": "garmin-1"}


class _LocalIds:
    def resolve(self, reference: object) -> object:
        if not isinstance(reference, str):
            return reference
        return _LOCAL_IDS.get(reference, reference)

    def local_ids(self, provider_activity_ids: object) -> dict[str, str]:
        return {}


class CoachProposalCreationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.database_manager = temp_database(
            self, "coach-proposals.sqlite", row_factory=row_factory, schema=True
        )

    def _prepare(
        self, tool: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        return CoachProposalCreationService(self.database_manager).prepare_remote_write(
            tool,
            arguments,
            intent,
            conversation_id="conversation-1",
            client_turn_id="turn-1",
            session_csrf_hash="session-1",
        )

    def test_competition_remote_write_binds_dirty_rows_and_tombstones_to_approval(
        self,
    ) -> None:
        with self.database_manager.unit_of_work() as db:
            db.execute(
                "INSERT INTO competitions (id, name, event_date, sport, priority, distance, target, "
                "course_profile, notes, created_at, updated_at) "
                "VALUES ('race-1', 'Race', '2026-10-01', 'Run', 'A', '', '', '', '', 'now', 'now')"
            )
            db.execute(
                "INSERT INTO competition_sync_tombstones (id, intervals_event_id, external_id, created_at) "
                "VALUES ('deleted-1', 'remote-1', NULL, 'now')"
            )
        intent = {
            "operation": "sync_competitions",
            "intent": "remote_sync",
            "target_system": "intervals",
            "authorization_scope": ["local_competitions", "intervals_sync"],
            "request": {"remote_write": True, "source_message_ids": [7]},
        }

        prepared = self._prepare(
            "sync_competitions", {"reason": "approved request"}, intent
        )

        manifest = prepared["payload"]["arguments"]["_approval_manifest"]
        self.assertEqual(
            {(item["type"], item["id"]) for item in manifest},
            {("competition", "race-1"), ("tombstone", "deleted-1")},
        )
        self.assertTrue(all(len(item["sha256"]) == 64 for item in manifest))
        self.assertEqual(
            prepared["details"],
            [
                {"name": "Race", "date": "2026-10-01", "sport": "Run", "id": "race-1"},
                {
                    "name": "Remote-Wettkampfeintrag löschen",
                    "date": "Freigegebene Löschmarkierung",
                    "id": "remote-1",
                },
            ],
        )

    def test_competition_tombstone_card_names_the_deleted_race(self) -> None:
        with self.database_manager.unit_of_work() as db:
            CompetitionRepository().add_tombstone(
                db,
                "deleted-1",
                "remote-1",
                None,
                "now",
                name="Frühjahrsklassiker",
                event_date="2026-04-12",
            )
        intent = {
            "operation": "sync_competitions",
            "intent": "remote_sync",
            "target_system": "intervals",
            "authorization_scope": ["local_competitions", "intervals_sync"],
            "request": {"remote_write": True, "source_message_ids": [7]},
        }

        prepared = self._prepare(
            "sync_competitions", {"reason": "approved request"}, intent
        )

        self.assertEqual(
            prepared["details"],
            [
                {
                    "name": "Frühjahrsklassiker",
                    "date": "2026-04-12",
                    "sport": "Wird bei Intervals.icu entfernt",
                    "id": "remote-1",
                }
            ],
        )
        # The receipt names the same deletion (#2342).
        self.assertEqual(
            remote_removal_lines(prepared["details"]),
            ["Wird bei Intervals.icu entfernt: Frühjahrsklassiker 2026-04-12"],
        )
        self.assertEqual(
            prepared["receipt"],
            {
                "remote_removals": [
                    "Wird bei Intervals.icu entfernt: Frühjahrsklassiker 2026-04-12"
                ]
            },
        )
        # A deletion marker gone or changed before approval reads German (#2134).
        with self.database_manager.reader() as db:
            for item in (
                {"type": "tombstone", "id": "missing", "sha256": "0" * 64},
                {"type": "tombstone", "id": "deleted-1", "sha256": "0" * 64},
            ):
                with self.subTest(id=item["id"]), self.assertRaises(AppError) as raised:
                    proposal_creation._competition_detail(db, item)
                self.assertEqual(
                    (raised.exception.status, raised.exception.message),
                    (409, "Der Wettkampfbestand hat sich vor der Freigabe geändert."),
                )

    def _stored_preview(self, **pause: Any) -> None:
        payload = {
            "changes": [{"library_workout_id": "unit-1"}, {"library_workout_id": "u2"}],
            "illness_pause": {
                "illness": "Synthetic cold",
                "start_date": "2026-09-23",
                "end_date": "2026-09-27",
                **pause,
            },
        }
        with self.database_manager.unit_of_work() as db:
            db.execute(
                "INSERT INTO plan_adjustments (id, payload, status, created_at) "
                "VALUES ('adjustment-1', ?, 'preview', '2026-09-23T10:00:00+00:00')",
                (json.dumps(payload),),
            )

    def _illness_sync(self, **arguments: Any) -> dict[str, Any]:
        intent = {
            "operation": "apply_adaptive_replan",
            "intent": "remote_sync",
            "target_system": "intervals",
            "authorization_scope": ["adaptive_replan:adjustment-1", "intervals_sync"],
            "request": {"remote_write": True, "source_message_ids": [7]},
        }
        return self._prepare(
            "apply_adaptive_replan",
            {"adjustment_id": "adjustment-1", "sync_illness_to_intervals": True}
            | arguments,
            intent,
        )

    def test_illness_sync_is_built_from_the_stored_preview(self) -> None:
        self._stored_preview()
        prepared = self._illness_sync(
            illness_pause={"start_date": "2030-01-01", "end_date": "2030-12-31"},
            changes=[{"library_workout_id": "other"}],
            sync_all=True,
        )

        self.assertEqual(
            prepared["payload"]["arguments"],
            {
                "adjustment_id": "adjustment-1",
                "sync_illness_to_intervals": True,
                "_approval_manifest": {
                    "adjustment_id": "adjustment-1",
                    "changes": 2,
                    "illness_pause": {
                        "start_date": "2026-09-23",
                        "end_date": "2026-09-27",
                    },
                },
            },
        )
        self.assertNotIn("2030", json.dumps(prepared))

    def test_illness_sync_rejects_a_preview_that_is_not_the_latest(self) -> None:
        self._stored_preview()
        with self.assertRaises(AppError) as raised:
            self._illness_sync(adjustment_id="adjustment-older")
        self.assertEqual(raised.exception.status, 409)

    def test_illness_sync_needs_a_pending_pause_in_the_preview(self) -> None:
        self._stored_preview(approved=True)
        with self.assertRaises(AppError) as raised:
            self._illness_sync()
        self.assertEqual(raised.exception.status, 409)

    def test_plan_approval_shows_each_concrete_workout(self) -> None:
        raw_payload = json.dumps(
            {"name": "Tempo ride", "date": "2026-10-02", "sport": "Ride"}
        )
        with self.database_manager.unit_of_work() as db:
            db.execute(
                "INSERT INTO planned_units(id, local_id, payload, created_at, updated_at) "
                "VALUES ('11111111-1111-4111-8111-111111111111', '11111111-1111-4111-8111-111111111111', ?, 'now', 'now')",
                (raw_payload,),
            )
        intent = {
            "operation": "start_intervals_plan_sync",
            "intent": "remote_sync",
            "target_system": "intervals",
            "authorization_scope": ["intervals_sync"],
            "request": {
                "remote_write": True,
                "source_message_ids": [7],
                "sync_scope": "selected",
            },
        }
        prepared = self._prepare(
            "start_intervals_plan_sync",
            {
                "entries": [
                    {
                        "library_workout_id": "11111111-1111-4111-8111-111111111111",
                        "expected_payload_hash": hashlib.sha256(
                            raw_payload.encode()
                        ).hexdigest(),
                    }
                ]
            },
            intent,
        )
        self.assertEqual(
            prepared["details"],
            [
                {
                    "name": "Tempo ride",
                    "date": "2026-10-02",
                    "sport": "Ride",
                    "id": "11111111-1111-4111-8111-111111111111",
                }
            ],
        )
        self.assertEqual(
            ["intervals_sync", "planned_unit:11111111-1111-4111-8111-111111111111"],
            prepared["payload"]["intent"]["authorization_scope"],
        )
        self.assertEqual(["intervals_sync"], intent["authorization_scope"])

    def test_all_pending_plan_approval_freezes_and_displays_pending_entries(
        self,
    ) -> None:
        raw_payload = json.dumps(
            {"name": "Recovery run", "date": "2999-10-03", "sport": "Run"}
        )
        with self.database_manager.unit_of_work() as db:
            db.execute(
                "INSERT INTO planned_units(id, local_id, payload, created_at, updated_at) "
                "VALUES ('unit-2', 'unit-2', ?, 'now', 'now')",
                (raw_payload,),
            )
        intent = {
            "operation": "start_intervals_plan_sync",
            "intent": "remote_sync",
            "target_system": "intervals",
            "authorization_scope": ["intervals_sync"],
            "request": {
                "remote_write": True,
                "source_message_ids": [8],
                "sync_scope": "all_pending",
            },
            "_sync_all_pending": True,
        }
        prepared = self._prepare("start_intervals_plan_sync", {}, intent)
        self.assertEqual(
            prepared["payload"]["arguments"]["entries"],
            [
                {
                    "library_workout_id": "unit-2",
                    "expected_payload_hash": plan_push_payload_hash(raw_payload),
                },
            ],
        )
        self.assertEqual(
            prepared["details"],
            [
                {
                    "name": "Recovery run",
                    "date": "2999-10-03",
                    "sport": "Run",
                    "id": "unit-2",
                },
            ],
        )

    def test_a_remote_write_needs_its_session_binding_and_request(self) -> None:
        service = CoachProposalCreationService(self.database_manager)
        for session, source_ids in (("", [7]), ("session-1", [])):
            intent = {
                "operation": "sync_competitions",
                "intent": "remote_sync",
                "target_system": "intervals",
                "authorization_scope": ["local_competitions", "intervals_sync"],
                "request": {"remote_write": True, "source_message_ids": source_ids},
            }
            with self.subTest(session=session), self.assertRaises(AppError) as raised:
                service.prepare_remote_write(
                    "sync_competitions",
                    {},
                    intent,
                    conversation_id="conversation-1",
                    client_turn_id="turn-1",
                    session_csrf_hash=session,
                )
            self.assertEqual(raised.exception.status, 403)


if __name__ == "__main__":
    unittest.main()
