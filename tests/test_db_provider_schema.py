"""Canonical provider tables: lifecycle CHECKs, keys and indexes.

Open vocabularies (provider, metric, unit, source kind, ...) and numeric
ranges are validated in Python by backend.canonical, so the database keeps them
open. The tests below pin the closed lifecycle enums and the structural rules.
Since schema v36 (#4866) the raw provider records and the observations stay.
"""

import re
import sqlite3
import unittest

from backend.canonical.vocabulary import ProviderRecordState
from backend.db.schema import (
    CURRENT_DATABASE_INDEXES,
    CURRENT_SCHEMA_VERSION,
    PROVIDER_TABLES_DDL,
    database_schema_is_current,
    initialize_schema,
)

STAMP = "2026-10-01T08:00:00+00:00"
PROVIDER = "test-provider"
PROVIDER_INDEXES = {
    "idx_observations_metric_date",
    "idx_provider_records_observed",
    "idx_provider_records_reprojection",
}
PROVIDER_TABLES = ("provider_records", "observations")


def valid_observation(**overrides):
    row = {
        "natural_key": "observation-1",
        "metric": "weight",
        "value": 72.5,
        "unit": "kg",
        "source_kind": "provider_reported",
        "recorded_by": "manual",
        "provider": PROVIDER,
        "observed_on": "2026-10-01",
        "mapper_version": 1,
        "created_at": STAMP,
        "updated_at": STAMP,
    }
    row.update(overrides)
    return row


def valid_provider_record(**overrides):
    row = {
        "provider": PROVIDER,
        "record_kind": "health",
        "source_record_id": "record-1",
        "payload": '{"name":"Synthetic"}',
        "payload_hash": "a" * 64,
        "fetched_at": STAMP,
        "created_at": STAMP,
        "updated_at": STAMP,
    }
    row.update(overrides)
    return row


class ProviderSchemaTests(unittest.TestCase):
    def fresh(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        db.execute("PRAGMA foreign_keys = ON")
        initialize_schema(db)
        return db

    def insert(self, db, table, row):
        columns = ",".join(row)
        placeholders = ",".join("?" for _ in row)
        db.execute(
            f"INSERT INTO {table}({columns}) VALUES ({placeholders})",
            tuple(row.values()),
        )

    def count(self, db, table):
        return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_fresh_database_is_current_schema_with_empty_provider_tables(self):
        db = self.fresh()
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION
        )
        self.assertEqual(CURRENT_SCHEMA_VERSION, 37)
        self.assertTrue(database_schema_is_current(db))
        for table in PROVIDER_TABLES:
            with self.subTest(table=table):
                self.assertEqual(self.count(db, table), 0)
        present = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
        self.assertLessEqual(PROVIDER_INDEXES, present)
        self.assertLessEqual(PROVIDER_INDEXES, CURRENT_DATABASE_INDEXES)

    def test_provider_ddl_names_no_provider_identifier(self):
        self.assertNotIn("'intervals'", PROVIDER_TABLES_DDL)
        self.assertNotIn("'garmin'", PROVIDER_TABLES_DDL)

    def test_closed_lifecycle_checks_mirror_the_vocabulary_enums(self):
        lists = {
            (match.group(1), frozenset(re.findall(r"'([^']*)'", match.group(2))))
            for match in re.finditer(r"(\w+) IN \(('[^)]*')\)", PROVIDER_TABLES_DDL)
        }
        self.assertEqual(
            lists,
            {("state", frozenset(member.value for member in ProviderRecordState))},
        )

    def test_no_open_vocabulary_or_range_checks_remain_in_sql(self):
        for fragment in ("sport IN", "metric IN", "recorded_by IN", "source_kind IN"):
            with self.subTest(fragment=fragment):
                self.assertNotIn(fragment, PROVIDER_TABLES_DDL)
        self.assertNotIn("CASE", PROVIDER_TABLES_DDL)

    def test_open_vocabularies_are_accepted_by_the_database(self):
        db = self.fresh()
        self.insert(
            db,
            "observations",
            valid_observation(
                metric="a_future_metric",
                unit="furlong",
                source_kind="future_source",
                recorded_by="carrier_pigeon",
                sport="a_future_sport",
            ),
        )
        self.insert(
            db, "provider_records", valid_provider_record(record_kind="future_kind")
        )
        self.assertEqual(self.count(db, "observations"), 1)
        self.assertEqual(self.count(db, "provider_records"), 1)

    def test_provider_records_require_object_payload_state_and_unique_source(self):
        invalid = (
            {"payload": "not json"},
            {"payload": "[]"},
            {"state": "invalid"},
            {"payload_hash": "a" * 63},
            {"record_kind": ""},
            {"source_record_id": "x" * 257},
        )
        for overrides in invalid:
            with self.subTest(overrides=overrides):
                db = self.fresh()
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert(
                        db, "provider_records", valid_provider_record(**overrides)
                    )

        db = self.fresh()
        self.insert(db, "provider_records", valid_provider_record())
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(db, "provider_records", valid_provider_record())
        self.insert(
            db,
            "provider_records",
            valid_provider_record(source_record_id="record-2"),
        )
        state = db.execute(
            "SELECT state FROM provider_records WHERE source_record_id='record-2'"
        ).fetchone()[0]
        self.assertEqual(state, ProviderRecordState.ACTIVE.value)

    def test_identifier_length_guards_reject_empty_and_overlong_text(self):
        for row in (
            valid_observation(natural_key=""),
            valid_observation(natural_key="n" * 513),
            valid_observation(metric=""),
            valid_observation(unit="u" * 17),
            valid_observation(provider=""),
        ):
            with self.subTest(row=row):
                db = self.fresh()
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert(db, "observations", row)

    def test_json_detail_columns_must_be_objects(self):
        for details in ("[]", "not json"):
            with self.subTest(details=details):
                db = self.fresh()
                with self.assertRaises(sqlite3.IntegrityError):
                    self.insert(db, "observations", valid_observation(details=details))

        db = self.fresh()
        self.insert(db, "observations", valid_observation())
        self.assertEqual(
            db.execute("SELECT details FROM observations").fetchone()[0], "{}"
        )

    def test_observation_natural_key_is_unique(self):
        db = self.fresh()
        self.insert(db, "observations", valid_observation())
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(db, "observations", valid_observation())
        self.insert(db, "observations", valid_observation(natural_key="observation-2"))
        self.assertEqual(self.count(db, "observations"), 2)

    def test_provider_record_lifecycle_accepts_only_active_or_deleted(self):
        db = self.fresh()
        self.insert(db, "provider_records", valid_provider_record(state="deleted"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.insert(
                db,
                "provider_records",
                valid_provider_record(source_record_id="record-2", state="invalid"),
            )


if __name__ == "__main__":
    unittest.main()
