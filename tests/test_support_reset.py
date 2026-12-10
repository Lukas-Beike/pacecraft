"""Regression tests for the shared test reset helper and its table discovery."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import server_test_support as fixtures
from support import application_tables, isolated_server, reset_application_state

server = fixtures.server

TIMESTAMP = "2026-10-01T08:00:00+00:00"
SHA256 = "a" * 64


class ResetApplicationStateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.enterContext(isolated_server(server, Path(temporary.name)))

    def _seed_populated_state(self):
        """Insert one row per table family, including a parent-child chain.

        sync_job_items -> sync_jobs forms an FK chain that the alphabetical
        delete order cannot satisfy without deferred checks.
        """
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "INSERT INTO provider_records(provider, record_kind, source_record_id, payload, payload_hash, fetched_at, state, created_at, updated_at) "
                "VALUES ('garmin', 'weight', 'w1', '{}', ?, ?, 'active', ?, ?)",
                (SHA256, TIMESTAMP, TIMESTAMP, TIMESTAMP),
            )
            db.execute(
                "INSERT INTO observations(natural_key, metric, value, unit, source_kind, recorded_by, observed_on, mapper_version, created_at, updated_at) "
                "VALUES ('synthetic-observation', 'weight', 80.0, 'kg', 'provider', 'sync', '2026-10-01', 1, '2026-10-01T08:00:00+00:00', '2026-10-01T08:00:00+00:00')"
            )
            db.execute(
                "INSERT INTO nutrition_logs(id, meal_date, logged_at, meal_type, description, kcal, created_at, updated_at) "
                "VALUES ('synthetic-meal', '2026-10-01', ?, 'lunch', 'synthetic meal', 500, ?, ?)",
                (TIMESTAMP, TIMESTAMP, TIMESTAMP),
            )
            db.execute(
                "INSERT INTO sync_jobs(id, provider, type, status, payload, requested_by, created_at, updated_at) "
                "VALUES ('synthetic-job', 'garmin', 'refresh', 'completed', '{}', 'test', ?, ?)",
                (TIMESTAMP, TIMESTAMP),
            )
            db.execute(
                "INSERT INTO sync_job_items(id, job_id, item_key, operation, payload_hash, status, created_at, updated_at) "
                "VALUES ('synthetic-item', 'synthetic-job', 'garmin:refresh', 'refresh', 'hash', 'completed', ?, ?)",
                (TIMESTAMP, TIMESTAMP),
            )
            db.execute(
                "INSERT INTO kv(key, value, updated_at) VALUES ('synthetic-key', 'synthetic-value', ?)",
                (TIMESTAMP,),
            )

    def _non_empty_tables(self):
        with server.database_manager().unit_of_work() as db:
            non_empty = []
            for table in application_tables(db):
                count = db.execute(f'SELECT COUNT(*) AS n FROM "{table}"').fetchone()[
                    "n"
                ]
                if count:
                    non_empty.append(table)
            return set(non_empty)

    def test_discovery_matches_raw_schema_tables_without_internal_tables(self):
        with server.database_manager().unit_of_work() as db:
            raw = {
                row["name"]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            discovered = application_tables(db)

        self.assertEqual(
            set(discovered), {name for name in raw if not name.startswith("sqlite_")}
        )
        self.assertNotIn("sqlite_sequence", discovered)
        self.assertEqual(discovered, sorted(discovered))
        for table in ("sync_job_items", "nutrition_logs", "kv"):
            self.assertIn(table, discovered)

    def test_reset_clears_populated_state_across_every_table_family(self):
        self._seed_populated_state()
        self.assertIn("sync_job_items", self._non_empty_tables())

        reset_application_state(server)

        self.assertEqual(self._non_empty_tables(), {"kv"})

    def test_reset_keeps_foreign_keys_consistent_after_populated_state(self):
        self._seed_populated_state()

        reset_application_state(server)

        with server.database_manager().unit_of_work() as db:
            violations = db.execute("PRAGMA foreign_key_check").fetchall()
        self.assertEqual(violations, [])

    def test_reset_removes_synthetic_kv_rows_but_writes_profile(self):
        self._seed_populated_state()

        reset_application_state(server)

        with server.database_manager().unit_of_work() as db:
            marker = db.execute(
                "SELECT COUNT(*) AS n FROM kv WHERE key = 'synthetic-key'"
            ).fetchone()["n"]
        self.assertEqual(marker, 0)
        self.assertIn("kv", self._non_empty_tables())

    def test_reset_is_repeatable_on_an_already_empty_database(self):
        reset_application_state(server)
        reset_application_state(server)

        self.assertEqual(self._non_empty_tables(), {"kv"})


if __name__ == "__main__":
    unittest.main()
