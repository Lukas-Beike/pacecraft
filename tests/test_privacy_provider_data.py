"""Privacy export and deletion of the provider data kept since schema v36."""

import json
import logging
import sqlite3
import tempfile
import threading
import unittest
import zipfile
from contextlib import contextmanager, nullcontext
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.backup.automatic import AutomaticBackups
from backend.backup.export import (
    PRIVACY_EXPORT_FORMAT_VERSION,
    PRIVACY_EXPORT_JSONL_FILES,
    PrivacyArchiveExportConfig,
    PrivacyArchiveExportService,
)
from backend.backup.recovery_copies import RecoveryCopies
from backend.db.repositories import KeyValueRepository
from backend.db.schema import initialize_schema
from backend.diagnostics.logs import RecentLogEntriesService
from backend.errors import AppError
from backend.observability import REDACTED_VALUE, sanitized_provider_payload
from backend.privacy import (
    PRIVACY_DELETE_SCOPE,
    PrivacyDeleteDependencies,
    PrivacyDeleteService,
)
from backend.provider_credentials import WAHOO_TOKENS_KEY
from backend.providers.wahoo_oauth import WahooOAuthClient
from backend.sync.wahoo_connection import WahooConnectionService
from tests.test_wahoo_connection import make_config

STAMP = "2026-10-01T08:00:00+00:00"
PROVIDER_FILES = (
    "provider_records.jsonl",
    "garmin_activities.jsonl",
    "observations.jsonl",
    "remote_links.jsonl",
)
# The files of the tables schema v36 dropped (#4866).
RETIRED_FILES = (
    "activity_sessions.jsonl",
    "activity_records.jsonl",
    "activity_detail_sets.jsonl",
    "activity_stream_channels.jsonl",
    "activity_feedback.jsonl",
    "competitions.jsonl",
    "planned_units.jsonl",
    "workout_library.jsonl",
    "coach_plan_artifacts.jsonl",
    "sleep_periods.jsonl",
    "zone_configurations.jsonl",
    "gear_items.jsonl",
    "planning.json",
    "weather_cache.json",
)
SECRET_PAYLOAD = {
    "name": "Synthetic day",
    "access_token": "synthetic-secret-value",
    "nested": {
        "apiKey": "synthetic-key",
        "laps": [{"Cookie": "synthetic", "split": 1}],
    },
}
SIGNED_URL = "https://files.invalid/day.json?X-Amz-Signature=synthetic-signature"


class _Manager:
    def __init__(self, db):
        self.db = db

    @contextmanager
    def reader(self):
        yield self.db

    read_snapshot = reader

    @contextmanager
    def unit_of_work(self):
        yield self.db
        self.db.commit()

    def reclaim_space(self):
        return True


class _KeyValues:
    def __init__(self):
        self.values = {}

    def get(self, _db, key):
        return self.values.get(key)

    def set(self, _db, key, value):
        self.values[key] = value


class _Profile:
    def get_from_db(self, _db):
        return {}


class _Gate:
    @contextmanager
    def restore(self, before_wait=None):
        yield


def seed_provider_rows(db):
    """One Garmin health record, one Garmin activity and one weight."""
    db.execute(
        "INSERT INTO provider_records(provider, record_kind, source_record_id, payload, "
        "payload_hash, fetched_at, created_at, updated_at) "
        "VALUES ('garmin', 'health', 'rec-1', ?, ?, ?, ?, ?)",
        (json.dumps(SECRET_PAYLOAD), "a" * 64, STAMP, STAMP, STAMP),
    )
    db.execute(
        "INSERT INTO garmin_activities(garmin_activity_id, started_at, "
        "started_at_local, local_date, sport, moving_duration_s, distance_m, "
        "elevation_gain_m, avg_power, workout_rpe, high_zone_s, fetched_at) "
        "VALUES ('1001', ?, '2026-10-01T10:00:00', '2026-10-01', 'cycling', "
        "3600.0, 30000.0, 250.0, 210.0, 6.0, 600.0, ?)",
        (STAMP, STAMP),
    )
    db.execute(
        "INSERT INTO observations(natural_key, metric, value, unit, source_kind, "
        "recorded_by, provider, observed_on, mapper_version, details, created_at, "
        "updated_at) VALUES ('weight-1', 'weight', 72.5, 'kg', 'provider_reported', "
        "'garmin', 'garmin', '2026-10-01', 1, ?, ?, ?)",
        (json.dumps({"download": SIGNED_URL}), STAMP, STAMP),
    )
    db.commit()


def seed_remote_link_rows(db):
    """The weight and body fat of one day at Garmin and at Wahoo."""
    for provider, remote_id in (("garmin", "weigh-1"), ("wahoo", "user-1")):
        db.execute(
            "INSERT INTO remote_links(entity_kind, local_id, provider, remote_id, "
            "sync_state) VALUES ('body_composition', '2026-10-01', ?, ?, 'synced')",
            (provider, remote_id),
        )
    db.commit()


class ProviderDataFixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database_path = self.root / "athlete.db"
        self.db = sqlite3.connect(self.database_path)
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys = ON")
        initialize_schema(self.db)
        self.db.commit()


class PrivacyExportProviderTests(ProviderDataFixture):
    def setUp(self):
        super().setUp()
        self.key_values_seed: dict[str, str] = {}

    def export(self):
        config = PrivacyArchiveExportConfig(
            data_dir=self.root,
            database_path=self.database_path,
            today=lambda: date(2026, 10, 1),
            utc_now=lambda: STAMP,
            maximum_bytes=10_000_000,
            minimum_free_bytes=0,
            time_limit_seconds=60,
            monotonic=lambda: 0.0,
            disk_usage=lambda _path: SimpleNamespace(free=10**12),
        )
        self.key_values = _KeyValues()
        self.key_values.values.update(self.key_values_seed)
        service = PrivacyArchiveExportService(
            _Manager(self.db), self.key_values, _Profile(), config
        )
        path = service.create_file()
        self.addCleanup(path.unlink, missing_ok=True)
        return zipfile.ZipFile(path)

    @staticmethod
    def lines(archive, name):
        return [json.loads(line) for line in archive.read(name).splitlines() if line]

    def test_format_version_lists_the_kept_provider_files_only(self):
        # Format 26 (#4866): the training tables' files go, the Garmin feed comes;
        # format 27 adds the race fuelling plans (#4913), format 28 the gut
        # tolerance of fuelled sessions (#4925), format 29 the marks of diary days
        # (#4922), format 30 the draft mark of diary entries (#4932), format 31
        # the cook of saved pots and the pot link of diary entries (#5000),
        # format 32 a product's saturated fat (#5045).
        self.assertEqual(PRIVACY_EXPORT_FORMAT_VERSION, 32)
        self.assertLessEqual(set(PROVIDER_FILES), PRIVACY_EXPORT_JSONL_FILES)
        self.assertFalse(set(RETIRED_FILES) & PRIVACY_EXPORT_JSONL_FILES)
        with self.export() as archive:
            manifest = json.loads(archive.read("manifest.json"))
            names = set(archive.namelist())
        self.assertEqual(manifest["format_version"], 32)
        self.assertLessEqual(set(PROVIDER_FILES), set(manifest["jsonl_files"]))
        self.assertLessEqual(set(PROVIDER_FILES), names)
        self.assertFalse(set(RETIRED_FILES) & names)

    def test_stored_non_secret_provider_fields_are_exported_without_secrets(self):
        self.key_values_seed = {
            "provider_credentials": json.dumps(
                {
                    "garmin_personal_api_key": "secret-personal-key",
                    "garmin_personal_api_key_expires": "2027-01-31",
                    "intervals_api_key": "secret-intervals-key",
                    "intervals_athlete_id": "i12345",
                    "wahoo_client_id": "wahoo-client-1",
                    "wahoo_client_secret": "secret-wahoo-client",
                    "garmin_email": "athlete@example.invalid",
                }
            )
        }
        with self.export() as archive:
            raw = archive.read("provider_settings.json").decode("utf-8")
            everything = b"".join(archive.read(name) for name in archive.namelist())
        self.assertEqual(
            json.loads(raw),
            {
                "garmin_personal_api_key_expires": "2027-01-31",
                "intervals_athlete_id": "i12345",
                "wahoo_client_id": "wahoo-client-1",
            },
        )
        for secret in (b"secret-", b"athlete@example.invalid"):
            self.assertNotIn(secret, everything)

    def test_provider_settings_are_empty_without_stored_credentials(self):
        with self.export() as archive:
            self.assertEqual(json.loads(archive.read("provider_settings.json")), {})

    def test_body_composition_links_are_exported(self):
        seed_remote_link_rows(self.db)
        with self.export() as archive:
            links = self.lines(archive, "remote_links.jsonl")
        self.assertEqual(
            [(row["entity_kind"], row["provider"], row["remote_id"]) for row in links],
            [
                ("body_composition", "garmin", "weigh-1"),
                ("body_composition", "wahoo", "user-1"),
            ],
        )
        self.assertEqual(links[0]["sync_state"], "synced")

    def test_provider_rows_are_exported_with_sanitized_payloads(self):
        seed_provider_rows(self.db)
        with self.export() as archive:
            records = self.lines(archive, "provider_records.jsonl")
            raw = archive.read("provider_records.jsonl")
            activities = self.lines(archive, "garmin_activities.jsonl")
            observations = self.lines(archive, "observations.jsonl")
            observations_raw = archive.read("observations.jsonl")
        self.assertEqual(
            [(row["source_record_id"], row["payload_hash"]) for row in records],
            [("rec-1", "a" * 64)],
        )
        self.assertEqual(
            records[0]["payload"],
            {"name": "Synthetic day", "nested": {"laps": [{"split": 1}]}},
        )
        for leaked in (b"synthetic-secret-value", b"synthetic-key", b"Cookie"):
            self.assertNotIn(leaked, raw)
        self.assertEqual(
            {key: activities[0][key] for key in ("garmin_activity_id", "local_date",
                                                 "sport", "avg_power", "high_zone_s")},
            {"garmin_activity_id": "1001", "local_date": "2026-10-01",
             "sport": "cycling", "avg_power": 210.0, "high_zone_s": 600.0},
        )  # fmt: skip
        self.assertIsNone(activities[0]["energy_kcal"])
        self.assertEqual(
            (observations[0]["metric"], observations[0]["value"]), ("weight", 72.5)
        )
        self.assertEqual(observations[0]["details"]["download"], REDACTED_VALUE)
        self.assertNotIn(b"X-Amz-Signature", observations_raw)

    def test_empty_provider_tables_export_empty_files(self):
        with self.export() as archive:
            for name in PROVIDER_FILES:
                with self.subTest(name=name):
                    self.assertEqual(archive.read(name), b"")


class SanitizedProviderPayloadTests(unittest.TestCase):
    def test_credential_like_keys_are_removed_at_every_depth(self):
        value = {
            "a": [1, {"refresh_token": "x", "b": None}],
            "Secret": 1,
            "Authorization": "Bearer x",
            "password_hint": "x",
            "credentials": {},
            "ok": "y",
        }
        self.assertEqual(
            sanitized_provider_payload(value),
            {"a": [1, {"b": None}], "ok": "y"},
        )

    def test_signed_download_urls_are_redacted(self):
        for url in (
            "https://files.invalid/a?X-Amz-Signature=abc",
            "https://files.invalid/a?signature=abc",
            "https://files.invalid/a?token=abc",
        ):
            with self.subTest(url=url):
                self.assertEqual(sanitized_provider_payload([url]), [REDACTED_VALUE])

    def test_plain_text_and_unsigned_urls_pass_through(self):
        self.assertEqual(
            sanitized_provider_payload("token=not-a-url"), "token=not-a-url"
        )
        self.assertEqual(
            sanitized_provider_payload("https://files.invalid/a.fit"),
            "https://files.invalid/a.fit",
        )

    def test_scalars_pass_through_unchanged(self):
        self.assertEqual(sanitized_provider_payload("text"), "text")
        self.assertEqual(sanitized_provider_payload(3), 3)
        self.assertIsNone(sanitized_provider_payload(None))


class PrivacyDeleteProviderTests(ProviderDataFixture):
    def service(self, **extra):
        self.key_values = _KeyValues()
        return PrivacyDeleteService(
            PrivacyDeleteDependencies(
                profile_mutation_coordinator=threading.RLock(),
                database_manager=_Manager(self.db),
                key_value_repository=self.key_values,
                maintenance_gate=_Gate(),
                logger=logging.getLogger("test.privacy.provider"),
                diagnostics_suspended=nullcontext,
                **extra,
            )
        )

    def test_delete_cancels_a_pending_garmin_login(self):
        cancelled: list[bool] = []
        self.service(cancel_garmin_login=lambda: cancelled.append(True)).delete(
            "LOKALE DATEN LÖSCHEN"
        )
        self.assertEqual(cancelled, [True])

    def test_delete_clears_every_garmin_capability_pause(self):
        for key in (
            "garmin_capability_body_push",
            "garmin_capability_wellness_backfill_sleep",
        ):
            self.db.execute(
                "INSERT INTO kv(key, value, updated_at) VALUES (?, '{\"count\":3}', ?)",
                (key, STAMP),
            )
        self.service().delete("LOKALE DATEN LÖSCHEN")
        remaining = self.db.execute(
            "SELECT key FROM kv WHERE instr(key, 'capability') > 0"
        ).fetchall()
        self.assertEqual(remaining, [])

    def connected_wahoo(self, request):
        """A real Wahoo connection service over the fixture database, already connected."""
        config = make_config()
        service = WahooConnectionService(
            config=lambda: config,
            oauth=lambda: WahooOAuthClient(lambda: config, request),
            database_manager=lambda: _Manager(self.db),
            key_values=KeyValueRepository(lambda: "2026-11-09T08:00:00+00:00"),
            utc_now=lambda: "2026-11-09T08:00:00+00:00",
            token_factory=lambda: "state-1",
        )
        service.start_authorization()
        request.return_value = {
            "access_token": "access-synthetic",
            "refresh_token": "refresh-synthetic",
            "expires_in": 3600,
        }
        self.assertEqual(
            service.complete_authorization("code-1", "state-1"), "connected"
        )
        request.reset_mock()
        return service

    def wahoo_tokens_stored(self):
        return (
            self.db.execute(
                "SELECT 1 FROM kv WHERE key = ?", (WAHOO_TOKENS_KEY,)
            ).fetchone()
            is not None
        )

    def test_delete_revokes_the_wahoo_grant_before_wiping_the_tokens(self):
        request = Mock()
        wahoo = self.connected_wahoo(request)
        self.assertTrue(self.wahoo_tokens_stored())
        result = self.service(disconnect_wahoo=wahoo.disconnect).delete(
            "LOKALE DATEN LÖSCHEN"
        )
        self.assertEqual(request.call_args.args[0], "DELETE")
        self.assertTrue(result["wahoo_revoke_attempted"])
        self.assertTrue(result["wahoo_revoked"])
        self.assertFalse(self.wahoo_tokens_stored())
        self.assertFalse(wahoo.status()["connected"])
        self.assertTrue(
            any("Wahoo" in line for line in result["remote_untouched"]),
        )
        self.assertNotIn("synthetic", json.dumps(result))

    def test_a_failed_wahoo_revoke_is_reported_and_the_purge_completes(self):
        request = Mock()
        wahoo = self.connected_wahoo(request)
        request.side_effect = AppError(502, "down", upstream_status=500)
        result = self.service(disconnect_wahoo=wahoo.disconnect).delete(
            "LOKALE DATEN LÖSCHEN"
        )
        self.assertTrue(result["local_data_deleted"])
        self.assertTrue(result["wahoo_revoke_attempted"])
        self.assertFalse(result["wahoo_revoked"])
        self.assertFalse(self.wahoo_tokens_stored())

    def test_a_crashing_wahoo_disconnect_does_not_block_the_purge(self):
        def explode():
            raise RuntimeError("synthetic")

        result = self.service(disconnect_wahoo=explode).delete("LOKALE DATEN LÖSCHEN")
        self.assertTrue(result["local_data_deleted"])
        self.assertTrue(result["wahoo_revoke_attempted"])
        self.assertFalse(result["wahoo_revoked"])

    def test_a_purge_without_a_wahoo_grant_attempts_no_revoke(self):
        request = Mock()
        wahoo = self.connected_wahoo(request)
        wahoo.disconnect()
        request.reset_mock()
        result = self.service(disconnect_wahoo=wahoo.disconnect).delete(
            "LOKALE DATEN LÖSCHEN"
        )
        request.assert_not_called()
        self.assertFalse(result["wahoo_revoke_attempted"])
        self.assertFalse(result["wahoo_revoked"])

    def seed_recovery_files(self):
        stamp = "20261101120000-" + "a" * 32
        names = (
            f"{self.database_path.name}.pre-restore-{stamp}",
            f"{self.database_path.name}.pre-intervals-purge-v1-{stamp}",
            "intervals-purge-v1.done",
        )
        for name in names:
            (self.root / name).write_bytes(b"synthetic")
        # The server log files beside the database (#2137, G-209).
        for name in ("intervals-coach.log", "intervals-coach.log.1"):
            (self.root / name).write_text('{"message":"synthetic"}\n')
        return names

    def log_files(self):
        return RecentLogEntriesService(
            self.root / "intervals-coach.log", Mock(), lambda: "2026-11-11"
        )

    def test_the_preview_counts_recovery_copies_and_the_delete_erases_them(self):
        names = self.seed_recovery_files()
        keep = self.root / "unrelated.txt"
        keep.write_text("keep")
        copies = RecoveryCopies(self.root, self.database_path.name)
        service = self.service(recovery_copies=copies, log_files=self.log_files())
        counts = {
            item["id"]: item["records"] for item in service.preview()["categories"]
        }
        self.assertEqual((counts["recovery_copies"], counts["server_logs"]), (3, 2))
        result = service.delete("LOKALE DATEN LÖSCHEN")
        self.assertEqual(result["deleted_categories"]["recovery_copies"], 3)
        self.assertEqual(result["deleted_categories"]["server_logs"], 2)
        self.assertEqual(result["recovery_copies_failed"], 0)
        self.assertFalse(result["log_files_failed"])
        for name in names:
            self.assertFalse((self.root / name).exists())
        self.assertFalse((self.root / "intervals-coach.log.1").exists())
        self.assertEqual((self.root / "intervals-coach.log").read_text(), "")
        self.assertTrue(keep.exists())
        self.assertTrue(self.database_path.exists())

    def test_the_preview_counts_automatic_backups_and_the_delete_erases_them(self):
        # Athlete decision 2026-11-20 (#3760): the purge also deletes them.
        directory = self.root / "automatic-backups"
        directory.mkdir()
        name = self.database_path.name
        for stamp in ("20261119033000", "20261120033000"):
            (directory / f"{name}.auto-nightly-{stamp}").write_bytes(b"copy")
        (directory / "unrelated.txt").write_text("keep")
        backups = AutomaticBackups(directory, name, Mock(), Mock())
        service = self.service(automatic_backups=backups)
        counts = {
            item["id"]: item["records"] for item in service.preview()["categories"]
        }
        self.assertEqual(counts["automatic_backups"], 2)

        result = service.delete("LOKALE DATEN LÖSCHEN")

        self.assertEqual(result["deleted_categories"]["automatic_backups"], 2)
        self.assertEqual(result["automatic_backups_failed"], 0)
        self.assertEqual([path.name for path in directory.iterdir()], ["unrelated.txt"])

    def test_a_recovery_copy_that_cannot_be_removed_is_reported_not_raised(self):
        self.seed_recovery_files()
        service = self.service(
            recovery_copies=RecoveryCopies(self.root, self.database_path.name),
            log_files=self.log_files(),
        )
        with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            result = service.delete("LOKALE DATEN LÖSCHEN")
        self.assertEqual(result["recovery_copies_failed"], 3)
        self.assertTrue(result["log_files_failed"])
        self.assertNotIn("server_logs", result["deleted_categories"])
        self.assertEqual(result["deleted_categories"]["recovery_copies"], 0)
        self.assertTrue(result["local_data_deleted"])

    def test_the_scope_names_every_table_of_the_schema_once(self):
        # Everything of the athlete goes, the Garmin activity feed included.
        listed = [
            table for _id, _label, tables in PRIVACY_DELETE_SCOPE for table in tables
        ]
        self.assertEqual(len(listed), len(set(listed)))
        stored = {
            row[0]
            for row in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        }
        self.assertEqual(set(listed), stored)
        scope = {category: tables for category, _label, tables in PRIVACY_DELETE_SCOPE}
        self.assertEqual(
            set(scope["provider_data"]),
            {"observations", "garmin_activities", "provider_records", "remote_links"},
        )

    def test_preview_counts_provider_rows_and_links(self):
        seed_provider_rows(self.db)
        seed_remote_link_rows(self.db)
        preview = self.service().preview()
        counts = {item["id"]: item["records"] for item in preview["categories"]}
        self.assertEqual(counts["provider_data"], 5)

    def test_delete_removes_every_provider_row_and_link(self):
        seed_provider_rows(self.db)
        seed_remote_link_rows(self.db)
        result = self.service().delete("LOKALE DATEN LÖSCHEN")
        self.assertEqual(result["deleted_categories"]["provider_data"], 5)
        for table in (
            "observations",
            "garmin_activities",
            "provider_records",
            "remote_links",
        ):
            with self.subTest(table=table):
                self.assertEqual(
                    self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0],
                    0,
                )


if __name__ == "__main__":
    unittest.main()
