from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from backend.athlete.profile import ProfileService
from backend.db import DatabaseManager, row_factory
from backend.db.key_value import KeyValueService
from backend.db.repositories import (
    KeyValueRepository,
    ProfileRepository,
)
from backend.db.schema import initialize_schema
from backend.http_api.state_versions import StateVersionService

NOW = "2026-09-20T12:00:00+00:00"


class TrackingDatabaseManager(DatabaseManager):
    def __init__(self, path: Path) -> None:
        super().__init__(path, sqlite3, row_factory=row_factory)
        self.reader_calls = 0
        self.unit_of_work_calls = 0

    def reader(self):
        self.reader_calls += 1
        return super().reader()

    def unit_of_work(self):
        self.unit_of_work_calls += 1
        return super().unit_of_work()


class StateVersionServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.manager = TrackingDatabaseManager(
            Path(self.temporary_directory.name) / "versions.sqlite"
        )
        with self.manager.unit_of_work() as db:
            initialize_schema(db)
        self.key_values = KeyValueRepository(lambda: NOW)
        self.profile = ProfileService(
            self.manager,
            ProfileRepository(self.key_values),
            self.key_values,
            mutation_coordinator=threading.RLock(),
        )
        self.service = StateVersionService(
            self.manager,
            KeyValueService(self.manager, self.key_values),
            self.profile,
        )

    def tearDown(self) -> None:
        self.manager.close()
        self.temporary_directory.cleanup()

    def test_versions_preserve_exact_public_markers_and_read_scope(self) -> None:
        with self.manager.unit_of_work() as db:
            db.execute(
                "INSERT INTO observations(natural_key, metric, value, unit, "
                "source_kind, recorded_by, observed_on, mapper_version, "
                "created_at, updated_at) VALUES ('weight:1', 'weight', 80, 'kg', "
                "'provider', 'garmin', '2026-09-20', 1, ?, ?)",
                (NOW, NOW),
            )
            db.execute(
                "INSERT INTO kv(key, value, updated_at) VALUES "
                "('last_garmin_sync_at', 'garmin-at', ?), "
                "('last_wahoo_sync_at', 'wahoo-at', ?), "
                "('profile', ?, ?)",
                (
                    NOW,
                    NOW,
                    json.dumps({"name": "Athlete", "timezone": "Europe/Berlin"}),
                    NOW,
                ),
            )
        profile = self.profile.get()
        expected_profile = hashlib.sha256(
            json.dumps(profile, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]

        self.manager.reader_calls = 0
        self.manager.unit_of_work_calls = 0
        actual = self.service.versions()

        self.assertEqual(
            actual,
            {
                "performance": "garmin-at:wahoo-at:1",
                "garmin": "garmin-at",
                "profile": expected_profile,
            },
        )
        self.assertEqual(self.manager.reader_calls, 1)
        self.assertEqual(self.manager.unit_of_work_calls, 0)

        # A Wahoo-only sync moves the marker the browser reloads the values on.
        with self.manager.unit_of_work() as db:
            self.key_values.set(db, "last_wahoo_sync_at", "wahoo-later")
        self.assertEqual(
            self.service.versions()["performance"], "garmin-at:wahoo-later:1"
        )

    def test_versions_keep_the_marker_fallbacks_of_an_empty_database(self) -> None:
        self.manager.reader_calls = 0
        self.manager.unit_of_work_calls = 0
        actual = self.service.versions()

        self.assertEqual(set(actual), {"performance", "garmin", "profile"})
        self.assertEqual(actual["performance"], "::0")
        self.assertEqual(actual["garmin"], "")
        self.assertEqual(self.manager.reader_calls, 1)
        self.assertEqual(self.manager.unit_of_work_calls, 0)

    def test_the_markers_name_no_training_area(self) -> None:
        for area in ("activities", "library", "checkins", "plan", "activity_feedback"):
            self.assertNotIn(area, self.service.versions())


if __name__ == "__main__":
    unittest.main()
