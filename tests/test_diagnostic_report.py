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

from backend.config import DEFAULT_OPENAI_BASE_URL
from backend.diagnostics.report import (
    DiagnosticReportDependencies,
    DiagnosticReportService,
)
from backend.sync import session_rebundle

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
            "messages": 3,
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
        count = self.values[table]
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
                    openai_api_key="fake-openai-secret",
                    openai_base_url="https://proxy.invalid/fake-base-secret/v1",
                    anthropic_api_key="fake-claude-secret",
                    anthropic_base_url="https://claude-proxy.invalid/fake-claude-base",
                    wahoo_configured=False,
                    intervals_api_key="fake-intervals-secret",
                    calendar_ical_url="https://calendar.invalid/fake-token",
                    garmin_tokenstore="/does-not-exist/fake-token-store",
                    sync_history_earliest_date=date(2020, 1, 1),
                    in_app_coach=False,
                ),
                settings=SimpleNamespace(
                    selected_model=lambda: "gpt-test",
                    selected_provider=lambda: "openai",
                    selected_thinking_level=lambda: "medium",
                    task_settings=lambda: {"planning": {"model": "gpt-plan"}},
                    available_model_options=lambda: [{"id": "gpt-test"}],
                ),
                app_name="Test Coach",
                app_version="1.2.3",
                utc_now=lambda: "2026-09-23T10:00:00Z",
                garmin_projection=self.garmin_projection,
                garmin_client_factory=SimpleNamespace(available=lambda: True),
                garmin_fixture_loader=SimpleNamespace(path=lambda: None),
                provider_state=SimpleNamespace(
                    summary=lambda provider: {"provider": provider}
                ),
                coach_history=SimpleNamespace(
                    history=lambda: [{"status": "completed"}]
                ),
                redactor=self.redactor,
                provider_freshness=self.freshness,
                profile=self.profile,
                garmin_sync_state=SimpleNamespace(core_error_entries=list),
                external_calendar_sync=SimpleNamespace(running=lambda: False),
                external_calendar_reader=self.calendar_reader,
                morning_checkin=SimpleNamespace(state=lambda: {"status": "waiting"}),
                workout_library_sync_state=SimpleNamespace(
                    summary=lambda: {"local": 2}
                ),
                canonical_coverage=self.coverage,
                recent_logs=SimpleNamespace(report_entries=lambda: [{"event": "safe"}]),
                diagnostic_capture=self.capture,
                heavy_read_gate=lambda: {"waits_over_1s": 1, "timeouts": 0},
                offen_counts=lambda: {
                    "computed_at": "2026-09-23T09:00:00Z",
                    "as_of": "2026-09-23",
                    "kinds": {"missed_units": {"status": "ok", "count": 2}},
                },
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
        # The Offen list's last counts per kind: counts and status, no samples (#4678).
        self.assertEqual(
            {
                "computed_at": "2026-09-23T09:00:00Z",
                "as_of": "2026-09-23",
                "kinds": {"missed_units": {"status": "ok", "count": 2}},
            },
            report["offen"],
        )
        self.assertEqual(
            set(report),
            {
                "generated_at",
                "app",
                "runtime",
                "configuration",
                "openai",
                "coach_commands",
                "sync",
                "garmin",
                "provider_freshness",
                "external_calendar",
                "morning_checkin",
                "database",
                "energy_balance",
                "garmin_day_steps",
                "wahoo",
                "push_notifications",
                "coach_automatic_turns",
                "coach_current_performance",
                "plan_sync",
                "garmin_past_workout_removal",
                "garmin_daily_calories",
                "garmin_sleep_temperature_keys",
                "nutrition_expenditure_gaps",
                "canonical_coverage",
                "canonical_backfill",
                "canonical_read",
                "canonical_session_conflicts",
                "canonical_provider_composition",
                "local_load",
                "garmin_change_check",
                "lt1_ride_coverage",
                "curve_build",
                "garmin_body_push",
                "garmin_history_refetch",
                "wahoo_weight_push",
                "mcp",
                "offen",
                "competition_sync",
                "garmin_auto_send",
                "garmin_own_workouts",
                "garmin_strength_push",
                "recovery_copies",
                "backup",
                "stream_backfill",
                "fit_inventory",
                "dfa_series",
                "garmin_detail_fallback",
                "mapper_replay",
                "session_metrics",
                "activity_weather",
                "activity_routes",
                "session_analysis",
                "garmin_threshold_store",
                "first_threshold",
                "session_rebundle",
                "logs",
                "debug_capture",
                "note",
            },
        )
        self.assertEqual(
            report["garmin_past_workout_removal"],
            {
                "one_time_done": False,
                "checked": 0,
                "removed": 0,
                "last_run_at": None,
                "last_outcome": None,
                "past_links_pending": 0,
            },
        )
        self.assertEqual(
            report["canonical_coverage"], {"status": "available", "providers": []}
        )
        self.assertEqual(report["canonical_backfill"], {"status": "unavailable"})
        # Counts only, per recording origin and sport; empty before any file (#2220).
        self.assertEqual(report["fit_inventory"], {})
        # The retired value probe of #3374 is gone (#3396).
        self.assertNotIn("fit_value_probe", report)
        # Chest-strap runs by DFA-a1 method, counts only (#3273).
        self.assertEqual(
            report["dfa_series"],
            {
                "runs": 0,
                "with_series": 0,
                "unreadable_series": 0,
                "before_series": 0,
                "without_result": 0,
            },
        )
        # Fallback detail sets kept out or stored, counts only (#3122).
        self.assertEqual(report["garmin_detail_fallback"], {"kept": 0, "stored": 0})
        # Window records the next mapper bump downloads again, counts only (#2220).
        self.assertEqual(
            report["mapper_replay"],
            {
                "garmin": {
                    "window_days": 90,
                    "pending": 0,
                    "passed_over": 0,
                    "passed_over_empty": 0,
                    "passed_over_retries": 0,
                    "records": 0,
                    "strength": 0,
                    "daily_budget": 20,
                    "per_refresh": 20,
                    "replayed_today": 0,
                    "clean_today": True,
                    "issue_kinds": {},
                },
                "wahoo": {"window_days": 365, "records": 0},
            },
        )
        self.assertEqual(report["canonical_read"], {"status": "unavailable"})
        self.assertEqual(
            report["canonical_session_conflicts"],
            {
                "total": 0,
                "sessions": [],
                "link_kinds": {},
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
                "messages": 3,
                "workout_library": 4,
                "competitions": 5,
                "athlete_checkins": 6,
                "activity_feedback": 7,
                "change_history": 8,
                "nutrition_logs": 9,
                "entered_weights": 0,
                "entered_body_fats": 0,
                "adopted_zone_maximums": 0,
                "activity_sessions": 0,
                "activity_sessions_365d": 0,
                "activity_sessions_84d": 0,
                "stored_payload_bytes": {
                    "garmin_state": 4096,
                    "garmin_snapshot_legacy": 0,
                    "diagnostic_capture_entries": 12,
                },
                # No database path in this fake: storage is unknown (#2848).
                "file_bytes": None,
                "wal_bytes": None,
                "data_dir_free_bytes": None,
                "workout_library_state": {"local": 2},
                "workout_library_archive": {"waiting": 0, "last_purged": 0},
                "external_calendar_events": 400,
            },
        )
        self.assertEqual(report["external_calendar"]["events"], 320)
        self.assertEqual(report["sync"]["last_error"], "[REDACTED]")
        self.assertEqual(
            report["debug_capture"]["entries"], self.capture.entries.return_value
        )
        self.calendar_reader.event_counts.assert_called_once_with(self.db)
        self.calendar_reader.list_events.assert_not_called()
        self.profile.get.assert_called_once_with()
        self.assertEqual(
            self.freshness.current.call_args.kwargs["profile"],
            {"name": "private athlete"},
        )

        serialized = str(report)
        for private in (
            "fake-openai-secret",
            "fake-provider-secret",
            "fake-intervals-secret",
            "fake-token",
            "private athlete",
        ):
            self.assertNotIn(private, serialized)

    def test_note_states_what_the_capture_keeps(self):
        note = self.service.report()["note"]

        # Non-OpenAI requests and all responses: shape only. OpenAI requests may
        # carry Coach context. Entries expire after seven days.
        self.assertIn("nur als Form gespeichert", note)
        self.assertIn("Anfragen an OpenAI können", note)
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
        # The provider composition adds five reads (sessions, observations and
        # three domain tables) to the same snapshot; the stream backfill counts
        # add two (Garmin records, the stream cursor); the provider sync times add
        # two (refresh history, push jobs); the schema version adds one; the
        # Garmin past-workout removal adds its stored state; the strength push
        # counts add two reads: the remembered Garmin exercises and the linked
        # units (#2850); the plan push counts add three (jobs, items, stuck jobs;
        # #2878, #2953); the library archive counts add two (archived templates
        # and the last purge, #3141); the Garmin daily calorie counts add one read
        # of the stored daily summaries (#3157); the mapper replay size adds nine
        # (the Garmin window and its candidates, each for this and the next
        # mapper and once without empty marks, the records with outdated file
        # sets, and two Wahoo selections; #2220); the diary count adds one (#3234);
        # the DFA-a1 method counts of chest-strap runs add one (#3273); the
        # entered weights add one (#3252), the entered body fats one (#3402); the
        # Garmin body push adds its counts and its links (#3403); the Wahoo
        # weight push adds its state (#3559); the Garmin history re-read reads
        # the Garmin state (#3729); the competition sync reads its failure
        # record and last success (#3838); the sleep key names read the stored
        # nights once (#4017); the adopted zone maximums add one (#4161); the
        # one-time Garmin store counts its history rows (#4135); the app's own
        # Garmin workouts read their links, and the orphans their links and the
        # remembered exercises, and the automatic send its state and the units
        # removed on purpose (#4456); the dated LT1 reads its rows (#4523); the
        # SQLite and SQLCipher versions add two (#4571); the active sessions in
        # all, the last year and the last 12 weeks add three (#4623).
        self.assertEqual(len(self.db.queries), 64)
        self.assertEqual(
            [query.rsplit("FROM ", 1)[1] for query in count_queries],
            [
                "messages",
                "workout_library",
                "competitions",
                "athlete_checkins",
                "activity_feedback",
                "change_history",
                "nutrition_logs",
                "kv WHERE key IN (?, ?, ?)",
                # The last archive purge's count (#3141).
                "kv WHERE key = ?",
                "kv WHERE key = ?",
                # The Garmin body push counts (#3403).
                "kv WHERE key = ?",
                # The competition sync failure and last success (#3838).
                "kv WHERE key = ?",
                "kv WHERE key = ?",
                # The Wahoo weight push state (#3559).
                "kv WHERE key = ?",
                # The Garmin history re-read marker in the Garmin state (#3729).
                "kv WHERE key = ?",
                # The automatic Garmin send and its units left off (#4456).
                "kv WHERE key = ?",
                "kv WHERE key = ?",
                "provider_sync_cursors WHERE provider=? AND stream=?",
                # The one-time Garmin store's history rows (#4135).
                "change_history WHERE source = ?",
            ],
        )
        # Two extra reads: the Garmin configured signal checks the token blob and
        # the disconnect marker inside the same snapshot (see transactions above).
        # One more reads the local load state (card M6).
        # The stream backfill reads its state once (the read stops at the fake db).
        # The Wahoo block reads the token record and the last sync time and error.
        # The session rebundle state is one more read, the FIT inventory one more (#2220).
        # The newest app backup is one more (#2996), the Garmin detail fallback
        # counts one more (#3122), the mapper replay size the backfill state and the
        # mapping issue kinds (#2220); the retired FIT value probe no more (#3396).
        # Web Push reads its counts and subscriptions, two more (#3914).
        # The sleep key names read their state, one more (#4017), and the one-time
        # Garmin store its state, one more (#4135). The automatic Coach turns
        # read their counts, one more (#4274). The MCP credentials per level
        # (#4519), one more. The LT1 copy and the cap origin backfill states,
        # two more (#4523).
        self.assertEqual(self.key_values.get.call_count, 28)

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

    def test_strength_push_counts_start_on_the_athletes_local_day(self):
        # 10:00 UTC is already the next day at UTC+14 (#2850).
        self.assertEqual(self.service._local_today({}), "2026-09-23")
        self.assertEqual(
            self.service._local_today({"timezone": "Pacific/Kiritimati"}),
            "2026-09-24",
        )

    def test_payload_sizes_count_utf8_bytes_without_fetching_the_payload(self):
        with closing(sqlite3.connect(":memory:")) as db:
            db.row_factory = sqlite3.Row
            for table in self.db.values:
                db.execute(f"CREATE TABLE {table} (id INTEGER)")
            db.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT)")
            db.execute(
                "CREATE TABLE observations "
                "(metric TEXT, provider TEXT, source_kind TEXT, state TEXT)"
            )
            db.execute(
                "CREATE TABLE zone_configurations "
                "(provider TEXT, state TEXT, maximum REAL, details TEXT)"
            )
            db.execute("CREATE TABLE activity_sessions (state TEXT, local_date TEXT)")
            # The sessions the slow reads walk: active ones, by local day (#4623).
            db.executemany(
                "INSERT INTO activity_sessions VALUES (?, date('now', ?))",
                [
                    ("active", "-10 days"),
                    ("active", "-100 days"),
                    ("active", "-400 days"),
                    ("duplicate", "-1 days"),
                ],
            )
            counts = self.service._database_counts(db)
            self.assertEqual(
                (
                    counts["activity_sessions"],
                    counts["activity_sessions_365d"],
                    counts["activity_sessions_84d"],
                ),
                (3, 2, 1),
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
            # #4161: active adopted local zones with a maximum, never their values.
            db.executemany(
                "INSERT INTO zone_configurations VALUES (?, ?, ?, ?)",
                [
                    (None, "active", 192.0, '{"threshold_origin":"dfa_alpha1"}'),
                    (None, "active", None, '{"threshold_origin":"dfa_alpha1"}'),
                    (None, "active", 192.0, "{}"),
                    (None, "retired", 192.0, '{"threshold_origin":"garmin"}'),
                    ("garmin", "active", 192.0, "{}"),
                ],
            )
            counts = self.service._database_counts(db)
            self.assertEqual(counts["adopted_zone_maximums"], 1)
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
        self.assertIs(report["configuration"]["openai_base_url_custom"], True)
        self.assertIs(report["configuration"]["anthropic_configured"], True)
        self.assertIs(report["configuration"]["anthropic_base_url_custom"], True)
        serialized = json.dumps(report)
        for private in (
            "fake-claude-secret",
            "fake-claude-base",
            "claude-proxy.invalid",
            "fake-wahoo-access-secret",
            "fake-wahoo-refresh-secret",
            "fake-base-secret",
            "proxy.invalid",
            "2026-09-23T09:00:00+00:00",
        ):
            self.assertNotIn(private, serialized)

    def test_default_openai_endpoint_is_not_custom(self):
        self.service._deps.config.openai_base_url = DEFAULT_OPENAI_BASE_URL
        self.service._deps.config.anthropic_base_url = "https://api.anthropic.com"

        report = self.service.report()

        self.assertIs(report["configuration"]["openai_base_url_custom"], False)
        self.assertIs(report["configuration"]["anthropic_base_url_custom"], False)
        # IN_APP_COACH (#4404): whether the in-app Coach and its providers run.
        self.assertIs(report["configuration"]["in_app_coach"], False)
        self.assertEqual(report["configuration"]["model_provider"], "openai")
        self.assertEqual(
            report["configuration"]["tasks"], {"planning": {"model": "gpt-plan"}}
        )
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

    def test_a_failing_section_is_unavailable_and_the_report_still_builds(self):
        self.service._deps.morning_checkin.state = Mock(side_effect=RuntimeError("x"))
        self.service._deps.workout_library_sync_state.summary = Mock(
            side_effect=sqlite3.DatabaseError("malformed row")
        )
        # K-009: a malformed stored rebundle state fails only its own section.
        self.values[session_rebundle.STATE_KEY] = '{"counts": {"days": "malformed"}}'

        report = self.service.report()

        self.assertEqual(report["morning_checkin"], {"status": "unavailable"})
        self.assertEqual(report["database"], {"status": "unavailable"})
        self.assertEqual(report["session_rebundle"], {"status": "unavailable"})
        self.assertEqual(report["app"]["version"], "1.2.3")
        self.assertEqual(report["wahoo"]["connected"], False)

    def test_a_failing_garmin_section_keeps_the_configuration(self):
        self.garmin_projection.public_state.side_effect = RuntimeError("x")

        report = self.service.report()

        self.assertEqual(report["garmin"], {"status": "unavailable"})
        self.assertIsNone(report["configuration"]["garmin_configured"])
        self.assertIn("openai_base_url_custom", report["configuration"])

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
