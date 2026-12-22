"""Focused contract tests for diagnostic report orchestration."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from backend.diagnostics.report import (
    DiagnosticReportDependencies,
    DiagnosticReportService,
)

_OTHER_TABLES = (
    "sync_jobs",
    "provider_refresh_history",
    "planned_units",
    "activity_records",
    "activity_sessions",
    "observations",
    "provider_records",
    "sleep_periods",
    "zone_configurations",
    "power_curve_points",
    # The archived templates no provider holds (#3141).
    "remote_links",
)


class _Zeros(dict):
    """A row whose every count column is 0, such as the DFA-a1 counts (#3273)."""

    def __missing__(self, key):
        return 0


class _Database:
    def __init__(self):
        self.queries = []
        # What the connection answers to PRAGMA cipher_version; none without SQLCipher.
        self.cipher_row = {"cipher_version": "4.9.0 community"}
        self.values = {
            "workout_library": 4,
            "competitions": 5,
            "athlete_checkins": 6,
            "activity_feedback": 7,
            "change_history": 8,
            "nutrition_logs": 9,
        }

    def execute(self, query, parameters=()):
        self.queries.append((query, parameters))
        if query == "PRAGMA user_version":
            return SimpleNamespace(fetchone=lambda: {"user_version": 25})
        if query == "SELECT sqlite_version() AS version":
            return SimpleNamespace(fetchone=lambda: {"version": "3.50.4"})
        if query == "PRAGMA cipher_version":
            return SimpleNamespace(fetchone=lambda: self.cipher_row)
        if any(table in query for table in _OTHER_TABLES):
            return SimpleNamespace(fetchall=list, fetchone=lambda: _Zeros(count=0))
        table = query.rsplit("FROM ", 1)[1]
        if table == "kv WHERE key = ?":
            return SimpleNamespace(fetchone=lambda: None)
        if table.startswith("kv WHERE key IN"):
            return SimpleNamespace(
                fetchall=lambda: [
                    {"key": "garmin_state", "bytes": 4096},
                    {"key": "diagnostic_capture_entries", "bytes": 12},
                ]
            )
        # The diary counts eaten entries only (#4932).
        count = self.values[table.removesuffix(" WHERE planned = 0")]
        return SimpleNamespace(fetchone=lambda: {"count": count})


class _DatabaseManager:
    def __init__(self, database):
        self.database = database
        self.transactions = 0

    @contextmanager
    def read_snapshot(self):
        self.transactions += 1
        yield self.database

    write_revision = 7

    @staticmethod
    def reader_slot_waits():
        return {"slots": 2, "waits_over_1s": 3, "longest_wait_s": 1.25}


class DiagnosticReportServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = _Database()
        self.manager = _DatabaseManager(self.db)
        self.values = {
            "last_sync_error": "fake-api-key-secret",
            "last_external_calendar_sync_at": "calendar-time",
            "last_external_calendar_sync_error": "",
        }
        self.key_values = Mock()
        self.key_values.get.side_effect = lambda _db, key: self.values.get(key)
        self.redactor = Mock()
        self.redactor.redact_text.side_effect = lambda value: value.replace(
            "fake-api-key-secret", "[REDACTED]"
        )
        self.garmin_projection = Mock()
        self.garmin_projection.public_state.return_value = {
            "configured": True,
            "status": "ready",
        }
        self.calendar_reader = Mock()
        self.calendar_reader.event_counts.return_value = {"total": 400, "upcoming": 320}
        self.profile = Mock()
        self.profile.get.return_value = {"name": "private athlete"}
        self.freshness = Mock()
        self.freshness.current.return_value = [
            {"provider": "intervals", "state": "fresh"}
        ]
        self.coverage = Mock()
        self.coverage.coverage.return_value = ()
        self.capture = Mock()
        self.capture.status.return_value = {"active": True, "entries": 1}
        self.capture.entries.return_value = [
            {"operation": "body_battery", "shape": ["bodyBattery"]}
        ]

        self.service = DiagnosticReportService(
            DiagnosticReportDependencies(
                database_manager=self.manager,
                key_values=self.key_values,
                config=SimpleNamespace(
                    wahoo_configured=False,
                    intervals_api_key="fake-intervals-secret",
                    garmin_tokenstore="/does-not-exist/fake-token-store",
                    sync_history_earliest_date=date(2020, 1, 1),
                ),
                app_name="Test Coach",
                app_version="1.2.3",
                utc_now=lambda: "2026-09-23T10:00:00Z",
                garmin_projection=self.garmin_projection,
                garmin_client_factory=SimpleNamespace(available=lambda: True),
                garmin_fixture_loader=SimpleNamespace(path=lambda: None),
                coach_history=SimpleNamespace(
                    history=lambda: [{"status": "completed"}]
                ),
                redactor=self.redactor,
                provider_freshness=self.freshness,
                profile=self.profile,
                garmin_sync_state=SimpleNamespace(error_entries=list),
                recent_logs=SimpleNamespace(report_entries=lambda: [{"event": "safe"}]),
                diagnostic_capture=self.capture,
                heavy_read_gate=lambda: {"waits_over_1s": 1, "timeouts": 0},
                energy_balance=lambda _db: {"windows_with_estimate": 3},
                garmin_day_steps=lambda _db: {"steps_days": 7},
            )
        )

    def test_a_plain_sqlite_build_reports_no_sqlcipher_version(self):
        self.db.cipher_row = None  # PRAGMA cipher_version answers nothing there
        libraries = self.service.report()["runtime"]["libraries"]
        self.assertEqual({"sqlite": "3.50.4", "sqlcipher": None}, libraries)

    def test_report_shape_counts_redaction_and_privacy(self):
        report = self.service.report()

        self.assertEqual(report["generated_at"], "2026-09-23T10:00:00Z")
        # Counts only, so slow reads after a start show in production (#2788).
        self.assertEqual(
            {"slots": 2, "waits_over_1s": 3, "longest_wait_s": 1.25},
            report["runtime"]["reader_slots"],
        )
        # Commit-keyed read caches and the committed revisions, counts only (#4623).
        self.assertEqual(
            {"hits", "fills", "waits", "write_revision"},
            set(report["runtime"]["read_caches"]),
        )
        self.assertEqual(7, report["runtime"]["read_caches"]["write_revision"])
        # The heavy view reads' gate, counts only (#3029).
        self.assertEqual(
            {"waits_over_1s": 1, "timeouts": 0}, report["runtime"]["heavy_read_gate"]
        )
        # The interpreter and the open connection's library versions (#4571).
        self.assertRegex(report["runtime"]["python"], r"^\d+\.\d+\.\d+$")
        self.assertEqual(
            {"sqlite": "3.50.4", "sqlcipher": "4.9.0"}, report["runtime"]["libraries"]
        )
        self.assertEqual(report["app"], {"name": "Test Coach", "version": "1.2.3"})
        # The adaptive expenditure basis, counts only (#3100).
        self.assertEqual(report["energy_balance"], {"windows_with_estimate": 3})
        self.assertEqual(report["garmin_day_steps"], {"steps_days": 7})
        # #4866: the training sections left the report.
        self.assertEqual(
            set(report),
            {
                "generated_at",
                "app",
                "runtime",
                "configuration",
                "coach_commands",
                "sync",
                "garmin",
                "provider_freshness",
                "garmin_errors",
                "garmin_calls",
                "database",
                "energy_balance",
                "garmin_day_steps",
                "wahoo",
                "push_notifications",
                "garmin_daily_calories",
                "garmin_summary_keys",
                "nutrition_expenditure_gaps",
                "garmin_change_check",
                "garmin_body_push",
                "wahoo_weight_push",
                "intervals_nutrition_push",
                "garmin_intervals_mirror",
                "mcp",
                "recovery_copies",
                "backup",
                "debug_capture",
                "logs",
                "note",
            },
        )
        self.assertEqual(set(report["sync"]), {"last_error", "providers"})
        self.assertEqual(
            report["sync"]["providers"],
            {
                provider: {"last_sync_at": None, "last_plan_sync_at": None}
                for provider in ("garmin", "wahoo", "intervals")
            },
        )
        self.assertEqual(
            report["database"],
            {
                "schema_version": 25,
                "change_history": 8,
                "nutrition_logs": 9,
                "entered_weights": 0,
                "entered_body_fats": 0,
                "stored_payload_bytes": {
                    "garmin_state": 4096,
                    "garmin_snapshot_legacy": 0,
                    "diagnostic_capture_entries": 12,
                },
                # No database path in this fake: storage is unknown (#2848).
                "file_bytes": None,
                "wal_bytes": None,
                "data_dir_free_bytes": None,
            },
        )
        self.assertEqual(report["sync"]["last_error"], "[REDACTED]")
        self.assertEqual(
            report["debug_capture"]["entries"], self.capture.entries.return_value
        )
        self.profile.get.assert_called_once_with()
        self.assertEqual(
            self.freshness.current.call_args.kwargs["profile"],
            {"name": "private athlete"},
        )

        serialized = str(report)
        for private in (
            "fake-provider-secret",
            "fake-intervals-secret",
            "fake-token",
            "private athlete",
        ):
            self.assertNotIn(private, serialized)

    def test_note_states_what_the_capture_keeps(self):
        note = self.service.report()["note"]

        # Requests and responses: shape only. Entries expire after seven days.
        self.assertIn("nur als Form gespeichert", note)
        self.assertNotIn("OpenAI", note)
        self.assertIn("7 Tage", note)
        self.assertNotIn("Athleteninhalte", note)

    def test_database_counts_and_kv_reads_share_one_read_snapshot(self):
        self.service.report()

        self.assertEqual(self.manager.transactions, 1)
        count_queries = [
            query
            for query, _parameters in self.db.queries
            if query
            not in (
                "PRAGMA user_version",
                "PRAGMA cipher_version",
                "SELECT sqlite_version() AS version",
            )
            and not any(table in query for table in _OTHER_TABLES)
        ]
        # The training counts left with #4866: the diary and the change
        # history, the stored payload sizes, the Garmin body push, the Wahoo
        # weight push, the Intervals.icu nutrition push (#4867: the freshness
        # mark, its counts and the backfill key, plus its links), the Garmin
        # mirror to Intervals.icu (#5132: its counts, registry and backfill key,
        # plus its links) and the Garmin call buckets.
        self.assertEqual(len(self.db.queries), 24)
        self.assertEqual(
            [query.rsplit("FROM ", 1)[1] for query in count_queries],
            [
                "kv WHERE key = ?",
                "change_history",
                # Eaten entries only: draft meals expire (#4932).
                "nutrition_logs WHERE planned = 0",
                "kv WHERE key IN (?, ?, ?)",
                "kv WHERE key = ?",
                "kv WHERE key = ?",
                "kv WHERE key = ?",
                "kv WHERE key = ?",
                # The Garmin mirror's counts, registry and backfill key (#5132).
                "kv WHERE key = ?",
                "kv WHERE key = ?",
                "kv WHERE key = ?",
                "kv WHERE substr(key, 1, ?) = ? AND key >= ?",
            ],
        )
        self.assertEqual(self.key_values.get.call_count, 10)

    def test_storage_and_recovery_copies_are_sizes_and_ages_only(self):
        # Stat only: sizes, free space and the newest copy's age; no name or path.
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "intervals-coach.db"
            database.write_bytes(b"x" * 4096)
            database.with_name("intervals-coach.db-wal").write_bytes(b"x" * 512)
            # The age is the name's UTC time (2 h), not the kept mtime (30 days).
            made = (datetime.now(UTC) - timedelta(hours=2)).strftime("%Y%m%d%H%M%S")
            copy = database.with_name(
                f"intervals-coach.db.pre-restore-{made}-" + "a" * 32
            )
            copy.write_bytes(b"x" * 2048)
            old = time.time() - 30 * 86400
            os.utime(copy, (old, old))
            database.with_name("intervals-purge-v1.done").write_text("")
            service = DiagnosticReportService(
                replace(self.service._deps, database_path=lambda: database)
            )
            storage = service._storage()
            copies = service._recovery_copies()
        self.assertEqual((storage["file_bytes"], storage["wal_bytes"]), (4096, 512))
        self.assertGreater(storage["data_dir_free_bytes"], 0)
        self.assertEqual((copies["count"], copies["total_bytes"]), (1, 2048))
        self.assertAlmostEqual(copies["newest_age_hours"], 2.0, places=1)
        self.assertEqual(  # no path: the fields say unknown
            self.service._storage(),
            {"file_bytes": None, "wal_bytes": None, "data_dir_free_bytes": None},
        )
        self.assertEqual(self.service._recovery_copies(), {"available": False})

    def test_payload_sizes_count_utf8_bytes_without_fetching_the_payload(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            for table in self.db.values:
                db.execute(
                    f"CREATE TABLE {table} (id INTEGER, planned INTEGER DEFAULT 0)"
                )
            db.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT)")
            db.execute(
                "CREATE TABLE observations "
                "(metric TEXT, provider TEXT, source_kind TEXT, state TEXT)"
            )
            db.execute(
                "CREATE TABLE zone_configurations "
                "(provider TEXT, state TEXT, maximum REAL, details TEXT)"
            )
            # Only the athlete's own active weigh-ins count (#3252).
            db.executemany(
                "INSERT INTO observations VALUES (?, ?, ?, ?)",
                [
                    ("weight", None, "athlete_entered", "active"),
                    ("weight", None, "athlete_entered", "retired"),
                    ("weight", "garmin", "device_measured", "active"),
                    ("body_fat", None, "athlete_entered", "active"),
                    ("body_fat", None, "athlete_entered", "retired"),
                    ("body_fat", "garmin", "device_measured", "active"),
                ],
            )
            self.assertEqual(self.service._database_counts(db)["entered_weights"], 1)
            # And the body fats the athlete entered as a percentage (#3402).
            counts = self.service._database_counts(db)
            self.assertEqual(counts["entered_body_fats"], 1)
            self.assertEqual(
                self.service._database_counts(db)["stored_payload_bytes"],
                {
                    "garmin_state": 0,
                    "garmin_snapshot_legacy": 0,
                    "diagnostic_capture_entries": 0,
                },
            )

            payload = '{"value":"\u00e4\U0001f6b2"}'
            db.executemany(
                "INSERT INTO kv (key, value) VALUES (?, ?)",
                [
                    ("garmin_state", payload),
                    ("garmin_snapshot_legacy", payload * 2),
                    ("diagnostic_capture_entries", "[]"),
                    # The retired key of the former byte count is not measured.
                    ("garmin_snapshot", payload),
                    ("synthetic_other_value", "x" * 10000),
                ],
            )
            sizes = self.service._database_counts(db)["stored_payload_bytes"]
            self.assertEqual(
                sizes,
                {
                    "garmin_state": len(payload.encode("utf-8")),
                    "garmin_snapshot_legacy": 2 * len(payload.encode("utf-8")),
                    "diagnostic_capture_entries": 2,
                },
            )
            self.assertGreater(sizes["garmin_state"], len(payload))
            self.key_values.get.assert_not_called()

    def test_removed_snapshot_fields_are_absent(self):
        report = self.service.report()

        self.assertNotIn("snapshot_counts", report["sync"])
        self.assertNotIn("last_success", report["sync"])
        self.assertNotIn("garmin_snapshot_bytes", report["database"])

    def test_clear_delegates_to_diagnostic_capture(self):
        self.capture.clear.return_value = {"ok": True, "entries": 0}

        result = self.service.clear()

        self.assertEqual(result, {"ok": True, "entries": 0})
        self.capture.clear.assert_called_once_with()

    def test_diagnostic_capture_is_snapshotted_before_the_read_snapshot(self):
        self.capture.entries.side_effect = lambda: (
            self.assertEqual(self.manager.transactions, 0)
            or [{"operation": "body_battery", "shape": ["bodyBattery"]}]
        )
        self.capture.status.side_effect = lambda: (
            self.assertEqual(self.manager.transactions, 0)
            or {
                "active": True,
                "entries": 1,
            }
        )

        self.service.report()

        self.assertEqual(self.manager.transactions, 1)

    def test_schema_version_wahoo_state_and_base_url_flag_carry_no_secrets(self):
        self.service._deps.config.wahoo_configured = True
        self.values["wahoo_oauth_tokens"] = json.dumps(
            {
                "access_token": "fake-wahoo-access-secret",
                "refresh_token": "fake-wahoo-refresh-secret",
                "expires_at": "2026-09-23T09:00:00+00:00",
                "scope": "workouts_read user_read",
                "connected_at": "2026-09-01T09:00:00+00:00",
            }
        )
        self.values["last_wahoo_sync_at"] = "2026-09-23T08:00:00+00:00"
        self.values["last_wahoo_sync_error"] = "fake-api-key-secret rejected"

        report = self.service.report()

        self.assertEqual(report["database"]["schema_version"], 25)
        self.assertEqual(
            report["wahoo"],
            {
                "configured": True,
                "connected": True,
                "scope": "workouts_read user_read",
                "access_token": "expired",
                "last_wahoo_sync_at": "2026-09-23T08:00:00+00:00",
                "last_wahoo_sync_error": "[REDACTED] rejected",
            },
        )
        serialized = json.dumps(report)
        for private in (
            "fake-wahoo-access-secret",
            "fake-wahoo-refresh-secret",
            "2026-09-23T09:00:00+00:00",
        ):
            self.assertNotIn(private, serialized)

    def test_the_configuration_names_no_model_provider(self):
        report = self.service.report()

        for retired in ("openai_configured", "anthropic_configured", "model", "tasks"):
            self.assertNotIn(retired, report["configuration"])
        self.assertEqual(
            report["wahoo"],
            {
                "configured": False,
                "connected": False,
                "scope": None,
                "access_token": None,
                "last_wahoo_sync_at": None,
                "last_wahoo_sync_error": None,
            },
        )

    def test_a_failing_garmin_section_keeps_the_configuration(self):
        self.garmin_projection.public_state.side_effect = RuntimeError("x")

        report = self.service.report()

        self.assertEqual(report["garmin"], {"status": "unavailable"})
        self.assertIsNone(report["configuration"]["garmin_configured"])
        self.assertIn("intervals_configured", report["configuration"])

    def test_log_files_are_read_before_the_read_snapshot(self):
        self.service._deps = replace(
            self.service._deps,
            recent_logs=SimpleNamespace(
                report_entries=lambda: (
                    self.assertEqual(self.manager.transactions, 0)
                    or [{"event": "safe"}]
                )
            ),
        )

        report = self.service.report()

        self.assertEqual(report["logs"], [{"event": "safe"}])
        self.assertEqual(self.manager.transactions, 1)


if __name__ == "__main__":
    unittest.main()
