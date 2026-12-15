"""Backup, restore, privacy export and privacy delete cover every stored data kind.

The guards fail when a table, an export column or a key/value family is added
without a decision: each one is either covered or listed below as excluded, with
its reason. They run on plain SQLite with the real schema, export and delete
services, so they need no SQLCipher. ``DataKindFixture`` seeds the data kinds
kept since schema v36 (#4866).
"""

from __future__ import annotations

import ast
import inspect
import json
import re
import sqlite3
import tempfile
import threading
import unittest
import zipfile
from contextlib import closing, contextmanager, nullcontext
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

from backend.athlete.body_entry import BodyEntryService
from backend.athlete.profile import ProfileService
from backend.backup import export as export_module
from backend.backup.database import DatabaseBackupConfig, DatabaseBackupService
from backend.backup.export import (
    PRIVACY_EXPORT_FORMAT_VERSION,
    PRIVACY_EXPORT_JSONL_FILES,
    PrivacyArchiveExportConfig,
    PrivacyArchiveExportService,
)
from backend.backup.restore_validation import (
    DatabaseRestoreValidationConfig,
    DatabaseRestoreValidationService,
)
from backend.db.manager import DatabaseManager
from backend.db.migrations import migrate_schema
from backend.db.repositories import KeyValueRepository, ProfileRepository
from backend.db.schema import (
    CURRENT_DATABASE_SCHEMA,
    CURRENT_SCHEMA_VERSION,
    database_schema_is_current,
    initialize_schema,
)
from backend.privacy import (
    PRIVACY_DELETE_CONFIRMATION_TEXT,
    PRIVACY_DELETE_SCOPE,
    PrivacyDeleteDependencies,
    PrivacyDeleteService,
)
from backend.provider_credentials import CREDENTIAL_KV_KEYS

STAMP = "2026-10-01T08:00:00+00:00"
SENTINEL_NOTE = "synthetic-note-sentinel"

# Export disposition of every table. A table is "exported" through the named
# archive member(s), or excluded with the reason.
EXPORTED_TABLE_MEMBERS: dict[str, tuple[str, ...]] = {
    "provider_records": ("provider_records.jsonl", "garmin_snapshot.json"),
    "garmin_activities": ("garmin_activities.jsonl",),
    "observations": ("observations.jsonl",),
    "remote_links": ("remote_links.jsonl",),
    "coach_commands": ("coach_commands.jsonl",),
    "snapshots": ("snapshots.jsonl",),
    "change_history": ("change_history.jsonl",),
    "provider_refresh_history": ("provider_refresh_history.jsonl",),
    "sync_jobs": ("sync_jobs.jsonl",),
    "sync_job_items": ("sync_job_items.jsonl",),
    "provider_sync_cursors": ("provider_sync_cursors.jsonl",),
    "nutrition_logs": ("nutrition_logs.jsonl",),
    "nutrition_sync_dates": ("nutrition_sync_dates.jsonl",),
    "nutrition_templates": ("nutrition_templates.jsonl",),
    "nutrition_products": ("nutrition_products.jsonl",),
    "race_fuelling_plans": ("race_fuelling_plans.jsonl",),
    "session_tolerance": ("session_tolerance.jsonl",),
    "diary_day_marks": ("diary_day_marks.jsonl",),
    "pot_cooks": ("pot_cooks.jsonl",),
    # Every key/value row except the excluded keys, in four members.
    "kv": (
        "application_state.json",
        "profile.json",
        "garmin_snapshot.json",
    ),
}
EXPORT_EXCLUDED_TABLES: dict[str, str] = {
    "sessions": "login sessions hold credential hashes; restore scrubs them too",
}
# Export columns left out of an explicit SELECT, with the reason. A new column of
# an explicitly selected table fails the guard until it is exported or listed.
EXPORT_COLUMNS_NOT_EXPORTED: dict[str, dict[str, str]] = {
    "provider_records": {"observed_on": "index copy of a day inside the payload"},
    "kv": {"updated_at": "bookkeeping"},
}
# Schema version -> export format version that documents it. Bump both together.
# Format 14 adds provider_settings.json without a schema change; format 17
# adds table bookkeeping and coach_action_proposals.jsonl, also without one.
EXPORT_FORMAT_FOR_SCHEMA = {
    22: 12,
    23: 14,
    24: 15,
    25: 17,
    26: 17,
    27: 18,
    28: 19,
    29: 20,
    30: 20,
    31: 21,
    32: 22,
    33: 23,
    34: 24,
    35: 25,
    # #4866: the training, planning and weather members leave, the Garmin feed comes.
    36: 26,
    # #4913: the race fuelling plans.
    37: 27,
    # #4925: the gut tolerance of fuelled sessions.
    38: 28,
    # #4922: the athlete's marks of diary days.
    39: 29,
    # #4932: the draft mark of diary entries.
    40: 30,
    # #5000: the cook of each saved pot and the pot link of a diary entry.
    41: 31,
    # #5045: a product's saturated fat.
    42: 32,
}

# Key/value families (exact key or prefix ending in ":") and what the privacy
# export does with them. "exported": application_state.json; "excluded": never
# exported, with the reason; "dropped": removed by the _running/_status rule.
KV_EXPORT_DISPOSITION: dict[str, str] = {
    "provider_credentials": "excluded: API keys and the Personal API key; only the non-secret fields leave, in provider_settings.json",
    "garmin_oauth_tokens": "excluded: Garmin tokens",
    "garmin_tokenstore_state": "excluded: connection state of the Garmin token file",
    "wahoo_oauth_tokens": "excluded: Wahoo tokens",
    "wahoo_oauth_state": "excluded: Wahoo OAuth state",
    "profile": "excluded: exported as profile.json",
    "garmin_snapshot": "excluded: rebuilt as garmin_snapshot.json",
    "garmin_state": "excluded: rebuilt as garmin_snapshot.json",
    "garmin_snapshot_legacy": "excluded: retired copy of garmin_snapshot.json",
    "weather_cache": "excluded: a retired cache (#4866)",
    "garmin_personal_key_rejected": "exported",
    "garmin_body_push_counts": "exported",
    "wahoo_weight_push": "exported",
    "intervals_nutrition_push_counts": "exported",
    "intervals_nutrition_backfill_done": "exported",
    "intervals_nutrition_push_ok_at": "exported",
    "intervals_ingest_enabled": "exported",
    "intervals_purge_state": "exported",
    "mcp_snapshot:": "exported",
    "garmin_full_resync_status": "dropped: _status suffix",
    "sync_running": "dropped: _running suffix",
}
KV_SECRET_NAME = re.compile(
    r"token|secret|password|credential|oauth|api_key", re.IGNORECASE
)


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


class _Lock:
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class _Gate:
    @contextmanager
    def restore(self, before_wait=None):
        yield


class DataKindFixture(unittest.TestCase):
    """A schema-initialized SQLite file with the data kinds kept since schema v36."""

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
        self.key_values = KeyValueRepository(lambda: STAMP)

    def kv_set(self, key: str, value: str) -> None:
        self.key_values.set(self.db, key, value)

    def seed_garmin_activity(self) -> None:
        """A Garmin day record and one activity of the thin feed (#4866)."""
        self.db.execute(
            "INSERT INTO provider_records(provider, record_kind, source_record_id, "
            "payload, payload_hash, fetched_at, mapped_version, created_at, "
            "updated_at, observed_on) VALUES ('garmin', 'health', 'daily:2026-10-01', "
            "?, ?, ?, 1, ?, ?, '2026-10-01')",
            (json.dumps({"totalSteps": 9000}), "a" * 64, STAMP, STAMP, STAMP),
        )
        self.db.execute(
            "INSERT INTO garmin_activities(garmin_activity_id, started_at, "
            "started_at_local, local_date, sport, environment, moving_duration_s, "
            "elapsed_duration_s, distance_m, elevation_gain_m, avg_hr, avg_power, "
            "avg_cadence, steps, step_length_m, energy_kcal, water_estimated_ml, "
            "workout_rpe, high_zone_s, fetched_at) VALUES ('1001', ?, "
            "'2026-10-01T10:00:00', '2026-10-01', 'running', 'outdoor', 3000, 3100, "
            "10000, 80, 150, NULL, 170, 8500, 1.1, 700, 600, 6, 600, ?)",
            (STAMP, STAMP),
        )

    def _seed_bookkeeping_rows(self) -> None:
        self.db.execute(
            "INSERT INTO snapshots(payload, created_at, synced_at, recent_activity_count) "
            "VALUES ('{\"marker\": 1}', ?, ?, 3)",
            (STAMP, STAMP),
        )
        self.db.commit()

    def _seed_everything(self) -> None:
        self.seed_garmin_activity()
        # An entered weight: an observation of its own (#3252).
        BodyEntryService(
            cast(Any, _Manager(self.db)), lambda: STAMP, lambda: date(2026, 10, 1)
        ).save({"date": "2026-09-30", "kg": 80})
        for entity_kind, local_id, provider in (
            ("body_composition", "2026-09-30", "garmin"),
            ("body_composition", "2026-09-30", "wahoo"),
        ):
            self.db.execute(
                "INSERT INTO remote_links(entity_kind, local_id, provider, remote_id, "
                "sync_state) VALUES (?, ?, ?, ?, 'synced')",
                (entity_kind, local_id, provider, f"remote-{local_id}"),
            )
        self.db.execute(
            "INSERT INTO change_history(id, entity_type, entity_id, action, source, "
            "created_at, before_hash, after_hash, diff) VALUES "
            "('chg-1', 'nutrition_entry', 'meal-1', 'update', 'api', ?, 'a', 'b', ?)",
            (
                STAMP,
                json.dumps(
                    {
                        "fields": {"kcal": {"before": 100, "after": 250}},
                        "before_present": True,
                        "after_present": True,
                    }
                ),
            ),
        )
        for stream in ("rating_history", "wellness_history"):
            self.db.execute(
                "INSERT INTO provider_sync_cursors(provider, stream, cursor, "
                "updated_at) VALUES ('garmin', ?, '2026-09-01', ?)",
                (stream, STAMP),
            )
        self.kv_set("profile", json.dumps({"name": "Synthetic", "sex": "female"}))
        self.kv_set("intervals_purge_state", json.dumps({"status": "done"}))
        self.kv_set("intervals_ingest_enabled", "0")
        self.kv_set("wahoo_weight_push", json.dumps({"state": "synced"}))
        self.db.commit()

    def profile_service(self) -> ProfileService:
        return ProfileService(
            _Manager(self.db),
            ProfileRepository(self.key_values),
            self.key_values,
            mutation_coordinator=threading.RLock(),
        )

    def _export_archive(self) -> zipfile.ZipFile:
        config = PrivacyArchiveExportConfig(
            data_dir=self.root,
            database_path=self.database_path,
            today=lambda: date(2026, 10, 1),
            utc_now=lambda: STAMP,
            maximum_bytes=50_000_000,
            minimum_free_bytes=0,
            time_limit_seconds=60,
            monotonic=lambda: 0.0,
            disk_usage=lambda _path: SimpleNamespace(free=10**12),
        )
        service = PrivacyArchiveExportService(
            cast(Any, _Manager(self.db)),
            self.key_values,
            self.profile_service(),
            config,
        )
        path = service.create_file()
        self.addCleanup(path.unlink, missing_ok=True)
        archive = zipfile.ZipFile(path)
        self.addCleanup(archive.close)
        return archive

    def _delete_service(self) -> PrivacyDeleteService:
        return PrivacyDeleteService(
            PrivacyDeleteDependencies(
                database_manager=cast(Any, _Manager(self.db)),
                key_value_repository=self.key_values,
                maintenance_gate=cast(Any, _Gate()),
                profile_mutation_coordinator=threading.RLock(),
                logger=Mock(),
                diagnostics_suspended=nullcontext,
            )
        )

    @staticmethod
    def lines(archive: zipfile.ZipFile, name: str) -> list[dict]:
        return [json.loads(line) for line in archive.read(name).splitlines() if line]


class CoverageGuardTests(DataKindFixture):
    def test_every_table_is_exported_or_excluded_with_a_reason(self):
        schema_tables = set(CURRENT_DATABASE_SCHEMA)
        created = {
            row[0]
            for row in self.db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        }
        self.assertEqual(created, schema_tables)
        decided = set(EXPORTED_TABLE_MEMBERS) | set(EXPORT_EXCLUDED_TABLES)
        self.assertEqual(
            schema_tables - decided,
            set(),
            "a new table needs an export decision in this test and in backend/backup/export.py",
        )
        self.assertEqual(decided - schema_tables, set(), "a decided table is gone")
        self.assertFalse(set(EXPORTED_TABLE_MEMBERS) & set(EXPORT_EXCLUDED_TABLES))
        for table, reason in EXPORT_EXCLUDED_TABLES.items():
            self.assertTrue(reason, table)

    def test_every_export_member_is_decided_and_present_in_a_real_archive(self):
        jsonl = {
            member
            for members in EXPORTED_TABLE_MEMBERS.values()
            for member in members
            if member.endswith(".jsonl")
        }
        self.assertEqual(jsonl, set(PRIVACY_EXPORT_JSONL_FILES))
        archive = self._export_archive()
        names = set(archive.namelist())
        for members in EXPORTED_TABLE_MEMBERS.values():
            self.assertLessEqual(set(members), names)
        manifest = json.loads(archive.read("manifest.json"))
        self.assertEqual(manifest["format_version"], PRIVACY_EXPORT_FORMAT_VERSION)
        self.assertEqual(set(manifest["jsonl_files"]), set(PRIVACY_EXPORT_JSONL_FILES))

    def test_export_format_version_follows_the_schema_version(self):
        self.assertEqual(
            EXPORT_FORMAT_FOR_SCHEMA.get(CURRENT_SCHEMA_VERSION),
            PRIVACY_EXPORT_FORMAT_VERSION,
            "a schema change needs an export format decision: add the new pair here",
        )

    def test_exported_rows_carry_every_live_column_but_the_listed_ones(self):
        self._seed_everything()
        self._seed_bookkeeping_rows()
        archive = self._export_archive()
        checked = set()
        for table, members in EXPORTED_TABLE_MEMBERS.items():
            if len(members) != 1 or not members[0].endswith(".jsonl"):
                continue
            lines = archive.read(members[0]).splitlines()
            if not lines:
                continue
            keys = set(json.loads(lines[0]))
            allowed = set(EXPORT_COLUMNS_NOT_EXPORTED.get(table, {}))
            with self.subTest(table=table):
                self.assertEqual(
                    CURRENT_DATABASE_SCHEMA[table] - keys - allowed,
                    set(),
                    "an exported row lacks a live column that is not listed",
                )
                self.assertEqual(keys & allowed, set(), "a listed column is exported")
            checked.add(table)
        self.assertLessEqual(
            {"snapshots", "garmin_activities", "observations", "remote_links"}, checked
        )

    def test_explicit_export_columns_cover_every_column_but_the_listed_ones(self):
        source = _export_source()
        joined = re.sub(r'"\s*\n\s*"', "", source)
        checked = set()
        for match in re.finditer(r'"SELECT (.*?) FROM (\w+)', joined):
            columns, table = match.group(1), match.group(2)
            if columns.strip() == "*" or table not in CURRENT_DATABASE_SCHEMA:
                continue
            selected = {part.strip().split(" AS ")[-1] for part in columns.split(",")}
            allowed = set(EXPORT_COLUMNS_NOT_EXPORTED.get(table, {}))
            with self.subTest(table=table):
                self.assertEqual(
                    CURRENT_DATABASE_SCHEMA[table] - selected - allowed,
                    set(),
                    "a column is neither exported nor listed as excluded",
                )
                self.assertEqual(selected - CURRENT_DATABASE_SCHEMA[table], set())
            checked.add(table)
        # The listed exclusions only name columns that exist and are really missing.
        for table, columns in EXPORT_COLUMNS_NOT_EXPORTED.items():
            if table in checked:
                self.assertLessEqual(set(columns), CURRENT_DATABASE_SCHEMA[table])
        # #2710: column lists that moved into the persistence owners stay checked.
        self.assertLessEqual(
            {
                "observations",
                "provider_records",
                "provider_sync_cursors",
                "coach_commands",
            },
            checked,
        )

    def test_delete_scope_lists_every_table_exactly_as_the_schema_does(self):
        scoped = {
            table
            for _category, _label, tables in PRIVACY_DELETE_SCOPE
            for table in tables
        }
        self.assertEqual(scoped, set(CURRENT_DATABASE_SCHEMA))

    def test_the_listed_kv_families_are_exported_or_excluded_with_a_reason(self):
        for key, disposition in KV_EXPORT_DISPOSITION.items():
            with self.subTest(key=key):
                self.assertRegex(disposition, r"^(exported|excluded: .+|dropped: .+)$")
                self.kv_set(key, json.dumps({"value": 1}))
        self.db.commit()
        state = PrivacyArchiveExportService._application_state(self.db)
        for key, disposition in KV_EXPORT_DISPOSITION.items():
            with self.subTest(key=key):
                self.assertEqual(key in state, disposition == "exported")
        # Every credential key the application defines stays excluded.
        self.assertFalse(set(state) & CREDENTIAL_KV_KEYS)

    def test_literal_secret_named_kv_keys_in_the_code_are_excluded_from_the_export(
        self,
    ):
        names: set[str] = set()
        pattern = re.compile(r"^[a-z][a-z0-9_]*$")
        for path in Path("backend").rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                targets = (
                    node.targets
                    if isinstance(node, ast.Assign)
                    else [node.target]
                    if isinstance(node, ast.AnnAssign)
                    else []
                )
                value = getattr(node, "value", None)
                if not (
                    isinstance(value, ast.Constant)
                    and isinstance(value.value, str)
                    and pattern.match(value.value)
                ):
                    continue
                if any(
                    isinstance(target, ast.Name)
                    and re.search(r"(STATE|_KEY|TOKENS?|CREDENTIALS?)$", target.id)
                    for target in targets
                ):
                    names.add(value.value)
        secret_named = {name for name in names if KV_SECRET_NAME.search(name)}
        # Payload field names, not key/value rows.
        secret_named -= {"garmin_personal_api_key", "garmin_personal_api_key_expires"}
        self.assertIn("provider_credentials", secret_named)
        unexcluded = {name for name in secret_named if name not in CREDENTIAL_KV_KEYS}
        self.assertEqual(
            unexcluded,
            set(),
            "a secret-named key/value key must be added to CREDENTIAL_KV_KEYS",
        )


class DataKindDeleteTests(DataKindFixture):
    def test_the_privacy_delete_removes_every_new_data_kind(self):
        self._seed_everything()
        tables = {
            table: self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in CURRENT_DATABASE_SCHEMA
        }
        for table in (
            "observations",
            "provider_records",
            "garmin_activities",
            "remote_links",
            "change_history",
            "provider_sync_cursors",
        ):
            self.assertGreater(tables[table], 0, table)
        result = self._delete_service().delete(PRIVACY_DELETE_CONFIRMATION_TEXT)
        self.assertTrue(result["local_data_deleted"])
        for table in set(CURRENT_DATABASE_SCHEMA) - {"kv"}:
            with self.subTest(table=table):
                self.assertEqual(
                    self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0
                )
        keys = {row[0] for row in self.db.execute("SELECT key FROM kv")}
        self.assertEqual(keys, {"profile", "garmin_tokenstore_state"})
        profile = json.loads(
            self.db.execute("SELECT value FROM kv WHERE key = 'profile'").fetchone()[0]
        )
        self.assertEqual(profile["sex"], "")

    def test_the_privacy_preview_counts_every_remote_link_it_deletes(self):
        # The body composition links of Garmin and Wahoo count as provider data.
        self._seed_everything()
        preview = self._delete_service().preview()
        counted = {item["id"]: item["records"] for item in preview["categories"]}
        links = self.db.execute("SELECT COUNT(*) FROM remote_links").fetchone()[0]
        self.assertEqual(links, 2)
        provider_tables = next(
            tables
            for category, _label, tables in PRIVACY_DELETE_SCOPE
            if category == "provider_data"
        )
        self.assertIn("remote_links", provider_tables)
        provider_rows = sum(
            self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in provider_tables
        )
        self.assertEqual(counted["provider_data"], provider_rows)
        self.assertEqual(
            self._delete_service().delete(PRIVACY_DELETE_CONFIRMATION_TEXT)[
                "deleted_categories"
            ]["provider_data"],
            counted["provider_data"],
        )
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM remote_links").fetchone()[0], 0
        )


class BackupRestoreRoundTripTests(DataKindFixture):
    def test_backup_restore_keeps_every_table_row_for_row(self):
        self._seed_everything()
        self.db.execute(
            "INSERT INTO sessions(token_hash, csrf_hash, expires_at, created_at, "
            "last_seen) VALUES ('t', 'c', 9e12, ?, ?)",
            (STAMP, STAMP),
        )
        self.db.commit()
        manager = DatabaseManager(self.database_path, sqlite3, timeout=1.0)
        self.addCleanup(manager.close)
        backup = DatabaseBackupService(
            manager,
            DatabaseBackupConfig(
                database_path=self.database_path,
                data_dir=self.root,
                maximum_bytes=50_000_000,
                minimum_free_bytes=0,
                time_limit_seconds=30,
                monotonic=lambda: 0.0,
                disk_usage=lambda _path: SimpleNamespace(free=10**12),
            ),
            Mock(),
        ).read_bytes()
        staged = self.root / "restore.db"
        staged.write_bytes(backup)
        DatabaseRestoreValidationService(
            DatabaseRestoreValidationConfig(
                data_dir=self.root,
                maximum_bytes=50_000_000,
                app_password="",
                sqlcipher_available=False,
                sqlite_backend=sqlite3,
                configure_cipher=Mock(),
                row_factory=sqlite3.Row,
                schema_is_current=database_schema_is_current,
                startup_invariants=lambda _db: None,
                migrate_schema=migrate_schema,
            )
        ).validate(staged)
        with closing(sqlite3.connect(staged)) as restored:
            restored.row_factory = sqlite3.Row
            self.assertEqual(
                restored.execute("PRAGMA user_version").fetchone()[0],
                CURRENT_SCHEMA_VERSION,
            )
            for table in sorted(CURRENT_DATABASE_SCHEMA):
                with self.subTest(table=table):
                    order = "key" if table == "kv" else "rowid"
                    query = f"SELECT * FROM {table} ORDER BY {order}"
                    original = [tuple(row) for row in self.db.execute(query)]
                    kept = [tuple(row) for row in restored.execute(query)]
                    if table == "sessions":
                        self.assertEqual(kept, [], "restore scrubs sessions")
                        self.assertEqual(len(original), 1)
                    else:
                        self.assertEqual(kept, original)
        self.assertGreater(
            self.db.execute("SELECT COUNT(*) FROM garmin_activities").fetchone()[0], 0
        )


def _export_source() -> str:
    """The export module plus every *_export_rows function it calls (#2710)."""
    source = Path(export_module.__file__).read_text(encoding="utf-8")
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            owner, name = node.value.id, node.attr
        elif isinstance(node, ast.Name):
            owner, name = None, node.id
        else:
            continue
        if name.endswith("export_rows"):
            module = getattr(export_module, owner) if owner else export_module
            source += inspect.getsource(getattr(module, name))
    return source


if __name__ == "__main__":
    unittest.main()
