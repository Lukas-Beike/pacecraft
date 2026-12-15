"""Current SQLCipher schema contract and connection configuration."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from enum import StrEnum
from typing import Any

from backend.canonical.vocabulary import ProjectionState, ProviderRecordState

CURRENT_SCHEMA_VERSION = 42

# Provider-neutral canonical tables (schema version 6). Only closed lifecycle
# enums are CHECKed here; they are generated from backend.canonical.vocabulary so
# the SQL cannot drift from Python. Open vocabularies (provider, metric, unit,
# source kind) and numeric ranges are validated by backend.canonical before a
# row is written, so one invalid record is skipped and counted instead of
# aborting an ingest. tests/test_db_provider_schema.py checks the table shape.


def _sql_in_list(enum_type: type[StrEnum]) -> str:
    return ", ".join(f"'{member.value}'" for member in enum_type.__members__.values())


_PROVIDER_RECORD_STATES = _sql_in_list(ProviderRecordState)

PROVIDER_TABLES_DDL = f"""
    CREATE TABLE provider_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        provider TEXT NOT NULL CHECK (length(provider) BETWEEN 1 AND 64),
        record_kind TEXT NOT NULL CHECK (length(record_kind) BETWEEN 1 AND 64),
        source_record_id TEXT NOT NULL CHECK (length(source_record_id) BETWEEN 1 AND 256),
        payload TEXT NOT NULL DEFAULT '{{}}' CHECK (json_valid(payload) AND json_type(payload) = 'object'),
        payload_hash TEXT NOT NULL CHECK (length(payload_hash) = 64),
        fetched_at TEXT NOT NULL,
        mapped_version INTEGER,
        state TEXT NOT NULL DEFAULT 'active' CHECK (state IN ({_PROVIDER_RECORD_STATES})),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        observed_on TEXT,
        UNIQUE (provider, record_kind, source_record_id)
    );
    CREATE INDEX idx_provider_records_reprojection ON provider_records(provider, record_kind, mapped_version);
    CREATE INDEX idx_provider_records_observed ON provider_records(provider, record_kind, observed_on);
    CREATE TABLE observations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        natural_key TEXT NOT NULL UNIQUE CHECK (length(natural_key) BETWEEN 1 AND 512),
        metric TEXT NOT NULL CHECK (length(metric) BETWEEN 1 AND 64),
        value REAL NOT NULL,
        unit TEXT NOT NULL CHECK (length(unit) BETWEEN 1 AND 16),
        method TEXT,
        aggregation TEXT,
        source_kind TEXT NOT NULL CHECK (length(source_kind) BETWEEN 1 AND 64),
        recorded_by TEXT NOT NULL CHECK (length(recorded_by) BETWEEN 1 AND 64),
        provider TEXT CHECK (provider IS NULL OR length(provider) BETWEEN 1 AND 64),
        source_record_id TEXT CHECK (source_record_id IS NULL OR length(source_record_id) BETWEEN 1 AND 256),
        sport TEXT,
        observed_on TEXT NOT NULL,
        observed_at TEXT,
        retrieved_at TEXT,
        label TEXT,
        details TEXT NOT NULL DEFAULT '{{}}' CHECK (json_valid(details) AND json_type(details) = 'object'),
        mapper_version INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_observations_metric_date ON observations(metric, observed_on);
"""

# Schema version 27: one canonical product table. ``origin`` tells an athlete's
# own product ('own') from a food saved automatically from a database lookup
# (the database's name, such as 'open_food_facts' or 'yazio'); ``fetched_at`` is
# when that database delivered the values. Origins are an open vocabulary checked
# in Python, so a further database needs no migration. An EAN belongs to at most
# one own product; database foods may share it, and an own product's EAN lists
# them under that product. ``details`` keeps the database's further fields and
# which empty fields of an own product were filled from where.
NUTRITION_PRODUCTS_DDL = """
    CREATE TABLE nutrition_products (
        id TEXT PRIMARY KEY,
        barcode TEXT,
        name TEXT NOT NULL,
        brand TEXT NOT NULL DEFAULT '',
        basis_amount REAL NOT NULL CHECK (basis_amount > 0),
        basis_unit TEXT CHECK (basis_unit IN ('g', 'ml', 'portion')),
        kcal REAL,
        carbs_g REAL,
        protein_g REAL,
        fat_g REAL,
        sugar_g REAL,
        fiber_g REAL,
        salt_g REAL,
        source TEXT NOT NULL CHECK (source IN ('packaging_label', 'manual', 'open_food_facts', 'yazio', 'bls', 'fddb_export')),
        source_url TEXT NOT NULL DEFAULT '',
        external_id TEXT NOT NULL DEFAULT '',
        provenance TEXT NOT NULL DEFAULT 'manual',
        extraction_confidence REAL,
        status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        favorite INTEGER NOT NULL DEFAULT 0 CHECK (favorite IN (0, 1)),
        origin TEXT NOT NULL DEFAULT 'own' CHECK (origin GLOB '[a-z]*' AND length(origin) <= 32),
        fetched_at TEXT,
        details TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(details) AND json_type(details) = 'object'),
        CHECK (origin <> 'own' OR basis_unit IS NOT NULL)
    );
    CREATE INDEX idx_nutrition_products_name ON nutrition_products(name COLLATE NOCASE);
    CREATE INDEX idx_nutrition_products_status ON nutrition_products(status, updated_at DESC);
    CREATE UNIQUE INDEX idx_nutrition_products_own_barcode ON nutrition_products(barcode) WHERE origin = 'own';
    CREATE INDEX idx_nutrition_products_database ON nutrition_products(barcode, fetched_at DESC) WHERE origin <> 'own'
"""

# Provider-neutral link between one local entity and its counterpart at one
# remote provider (schema version 8). The open vocabularies (entity kind,
# provider, state) are validated by backend.db.remote_links before a row is
# written, like the canonical tables.
REMOTE_LINKS_DDL = """
    CREATE TABLE remote_links (
        entity_kind TEXT NOT NULL CHECK (length(entity_kind) BETWEEN 1 AND 64),
        local_id TEXT NOT NULL CHECK (length(local_id) >= 1),
        provider TEXT NOT NULL CHECK (length(provider) BETWEEN 1 AND 64),
        remote_id TEXT,
        remote_external_id TEXT,
        baseline_hash TEXT,
        sync_state TEXT NOT NULL CHECK (length(sync_state) BETWEEN 1 AND 64),
        last_synced_at TEXT,
        PRIMARY KEY (entity_kind, local_id, provider)
    );
    CREATE UNIQUE INDEX idx_remote_links_remote_id
        ON remote_links(provider, entity_kind, remote_id) WHERE remote_id IS NOT NULL;
"""

# Schema version 26: the lookup that asks whether a backfill chain already continued
# to an end day. A partial expression index over backfill jobs only; no row changes.
SYNC_JOBS_BACKFILL_INDEX_DDL = """
    CREATE INDEX idx_sync_jobs_backfill_end
        ON sync_jobs(provider, type, json_extract(payload, '$.end_date'), created_at)
        WHERE requested_by = 'backfill'"""

# Schema version 21: the lifecycle of an observation. A sync that maps its owning
# raw record again (``owner_record_id``, the provider's source record id) and no
# longer emits it retires the row instead of deleting it; readers serve active
# rows only. Rows without an owner are never retired.
OBSERVATION_LIFECYCLE_DDL = f"""
    ALTER TABLE observations ADD COLUMN state TEXT NOT NULL DEFAULT 'active' CHECK (state IN ({_sql_in_list(ProjectionState)}));
    ALTER TABLE observations ADD COLUMN owner_record_id TEXT CHECK (owner_record_id IS NULL OR length(owner_record_id) BETWEEN 1 AND 256);
    CREATE INDEX idx_observations_owner ON observations(provider, owner_record_id)"""

# Schema version 32: the diary's meal before and during a session (#3234). Two
# session slots join the meal types; an entry may carry its drink volume in ml
# (NULL means not stated, never 0). Since schema version 36 no entry belongs to
# a session (#4866): ``session_id`` stays as a column and is always NULL.
NUTRITION_LOGS_DDL = """
    CREATE TABLE nutrition_logs (
        id TEXT PRIMARY KEY,
        nutrition_basis TEXT NOT NULL DEFAULT '{}',
        meal_date TEXT NOT NULL,
        logged_at TEXT NOT NULL,
        meal_type TEXT NOT NULL CHECK(meal_type IN ('breakfast', 'lunch', 'dinner', 'snack', 'pre_session', 'during_session')),
        description TEXT NOT NULL,
        kcal INTEGER NOT NULL CHECK(kcal >= 0),
        carbs_g REAL,
        protein_g REAL,
        fat_g REAL,
        source TEXT NOT NULL DEFAULT 'manual',
        sync_state TEXT NOT NULL DEFAULT 'local',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        logged_time_known INTEGER NOT NULL DEFAULT 1,
        volume_ml REAL CHECK(volume_ml IS NULL OR (typeof(volume_ml) IN ('integer', 'real') AND volume_ml >= 0)),
        session_id TEXT CHECK(session_id IS NULL OR (session_id <> '' AND meal_type IN ('pre_session', 'during_session')))
    );
    CREATE INDEX idx_nutrition_logs_date ON nutrition_logs(meal_date, logged_at DESC);
    CREATE INDEX idx_nutrition_logs_session ON nutrition_logs(session_id) WHERE session_id IS NOT NULL"""

# Schema version 33: an own product's usual portion and its package size
# (#3452), each an amount in g or ml or both NULL (not stated). Whether the unit
# matches the product's basis is checked in Python, where the editor refuses it.
PRODUCT_SIZES_DDL = """
    ALTER TABLE nutrition_products ADD COLUMN portion_amount REAL CHECK (portion_amount IS NULL OR (typeof(portion_amount) IN ('integer', 'real') AND portion_amount > 0));
    ALTER TABLE nutrition_products ADD COLUMN portion_unit TEXT CHECK ((portion_unit IS NULL) = (portion_amount IS NULL) AND (portion_unit IS NULL OR portion_unit IN ('g', 'ml')));
    ALTER TABLE nutrition_products ADD COLUMN package_amount REAL CHECK (package_amount IS NULL OR (typeof(package_amount) IN ('integer', 'real') AND package_amount > 0));
    ALTER TABLE nutrition_products ADD COLUMN package_unit TEXT CHECK ((package_unit IS NULL) = (package_amount IS NULL) AND (package_unit IS NULL OR package_unit IN ('g', 'ml')))"""

# Schema version 40: a draft meal of a meal plan (#4932). A planned entry is a
# diary entry that counts nowhere (balance, energy model, completeness, the
# Intervals.icu totals) until the athlete confirms it; every read but the
# diary's own draft list leaves it out.
PLANNED_ENTRIES_DDL = """
    ALTER TABLE nutrition_logs ADD COLUMN planned INTEGER NOT NULL DEFAULT 0 CHECK (planned IN (0, 1));
    CREATE INDEX idx_nutrition_logs_planned ON nutrition_logs(meal_date) WHERE planned = 1"""

# Schema version 36: the Coach's tool and action receipts without the retired
# plan drafts (#4866); ``artifact_id`` keeps the id a receipt once referenced.
COACH_COMMANDS_DDL = """
    CREATE TABLE coach_commands (
        id TEXT PRIMARY KEY,
        client_turn_id TEXT NOT NULL UNIQUE,
        conversation_id TEXT,
        intent TEXT NOT NULL,
        target_system TEXT NOT NULL,
        artifact_id TEXT,
        status TEXT NOT NULL,
        receipt TEXT,
        error_class TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )"""

# Schema version 36: the thin feed of Garmin activity summaries the energy model
# reads (athlete decisions F1/F4, #4866), one row per Garmin activity. Times are
# UTC ISO (``started_at``) and the athlete's local wall time; durations in s,
# distances and heights in m, energy in kcal, water in ml; ``high_zone_s`` is
# the time in heart-rate zones 4 and 5. NULL means Garmin did not report it.
GARMIN_ACTIVITIES_DDL = """
    CREATE TABLE garmin_activities (
        garmin_activity_id TEXT PRIMARY KEY CHECK (length(garmin_activity_id) BETWEEN 1 AND 64),
        started_at TEXT NOT NULL,
        started_at_local TEXT,
        local_date TEXT NOT NULL,
        sport TEXT NOT NULL CHECK (length(sport) BETWEEN 1 AND 64),
        environment TEXT,
        moving_duration_s REAL,
        elapsed_duration_s REAL,
        distance_m REAL,
        elevation_gain_m REAL,
        avg_hr REAL,
        avg_power REAL,
        avg_cadence REAL,
        steps REAL,
        step_length_m REAL,
        energy_kcal REAL,
        water_estimated_ml REAL,
        workout_rpe REAL,
        high_zone_s REAL,
        fetched_at TEXT NOT NULL
    );
    CREATE INDEX idx_garmin_activities_local_date ON garmin_activities(local_date)"""

# Schema version 37: one race fuelling plan per race day, written by an MCP
# client (#4913). ``items`` is a JSON array of at most 60 steps ({"minute",
# "product", "product_id", "carbs_g", "volume_ml", "sodium_mg"}); a negative
# minute lies before the start. Text in it is untrusted data.
RACE_FUELLING_PLANS_DDL = """
    CREATE TABLE race_fuelling_plans (
        race_date TEXT PRIMARY KEY CHECK (race_date IS date(race_date)),
        race_name TEXT NOT NULL CHECK (length(race_name) BETWEEN 1 AND 200),
        start_time TEXT CHECK (start_time IS NULL OR (length(start_time) = 5 AND start_time GLOB '[0-2][0-9]:[0-5][0-9]')),
        duration_s REAL CHECK (duration_s IS NULL OR (duration_s > 0 AND duration_s <= 86400)),
        target_carbs_g_per_h REAL CHECK (target_carbs_g_per_h IS NULL OR (target_carbs_g_per_h >= 0 AND target_carbs_g_per_h <= 150)),
        items TEXT NOT NULL CHECK (json_valid(items) AND json_type(items) = 'array' AND json_array_length(items) <= 60),
        updated_at TEXT NOT NULL
    )"""

# Schema version 38: the athlete's gut tolerance of one fuelled session, keyed by
# its Garmin activity id (#4925). ``symptoms`` is a JSON array of at most 5 of
# nausea, stitch, bloating, diarrhoea, reflux.
SESSION_TOLERANCE_DDL = """
    CREATE TABLE session_tolerance (
        garmin_activity_id TEXT PRIMARY KEY CHECK (length(garmin_activity_id) BETWEEN 1 AND 64),
        mark TEXT NOT NULL CHECK (mark IN ('good', 'mild', 'stopped')),
        symptoms TEXT NOT NULL CHECK (json_valid(symptoms) AND json_type(symptoms) = 'array' AND json_array_length(symptoms) <= 5),
        updated_at TEXT NOT NULL
    )"""

# Schema version 39: the athlete's own mark of one diary day, ``complete`` or
# ``exclude``, which replaces the energy model's completeness rule (#4922).
DIARY_DAY_MARKS_DDL = """
    CREATE TABLE diary_day_marks (
        day TEXT PRIMARY KEY CHECK (day IS date(day)),
        mark TEXT NOT NULL CHECK (mark IN ('complete', 'exclude')),
        updated_at TEXT NOT NULL
    )"""

# Schema version 41: the day a saved pot (a saved meal with ``cooked_weight_g``)
# was cooked and the weighed cooked weight of that cook, one row per saved meal
# (#5000); ``nutrition_logs.template_id`` names the pot a new entry was logged
# from (NULL for every entry before v41 and for meals not logged from a pot).
POT_COOKS_DDL = """
    CREATE TABLE pot_cooks (
        template_id TEXT PRIMARY KEY CHECK (length(template_id) BETWEEN 1 AND 64),
        cooked_on TEXT NOT NULL CHECK (cooked_on IS date(cooked_on)),
        cooked_weight_g REAL NOT NULL CHECK (typeof(cooked_weight_g) IN ('integer', 'real') AND cooked_weight_g > 0 AND cooked_weight_g <= 50000),
        updated_at TEXT NOT NULL
    );
    ALTER TABLE nutrition_logs ADD COLUMN template_id TEXT CHECK (template_id IS NULL OR length(template_id) BETWEEN 1 AND 64)"""

# Schema version 42: saturated fat per product basis from labels and databases
# (#5045); NULL is unknown, never 0, and every product before v42 keeps NULL.
SATURATED_FAT_DDL = """
    ALTER TABLE nutrition_products ADD COLUMN saturated_fat_g REAL CHECK (saturated_fat_g IS NULL OR (typeof(saturated_fat_g) IN ('integer', 'real') AND saturated_fat_g >= 0))"""


def execute_ddl(db: Any, ddl: str) -> None:
    """Run DDL statement by statement inside the caller's transaction.

    executescript() would commit first, so creation and migration could not
    stay atomic. None of the DDL constants contains a semicolon inside a string.
    """
    for statement in ddl.split(";"):
        if statement.strip():
            db.execute(statement)


def initialize_schema(db: Any) -> None:
    """Create the exact current schema on a new database connection, atomically.

    executescript() would commit each statement on its own, so an interrupted
    creation could leave a partial schema. The statements run in one transaction.
    """
    try:
        _create_schema_statements(db)
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def _create_schema_statements(db: Any) -> None:
    db.executescript(
        """
    PRAGMA journal_mode=WAL;
    BEGIN IMMEDIATE;
    CREATE TABLE kv (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL,
        synced_at TEXT NOT NULL DEFAULT '',
        recent_activity_count INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE sync_jobs (
        id TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        type TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'partial', 'failed')),
        payload TEXT NOT NULL,
        requested_by TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        progress_total INTEGER NOT NULL DEFAULT 0,
        progress_completed INTEGER NOT NULL DEFAULT 0,
        error_class TEXT,
        available_at TEXT,
        started_at TEXT,
        finished_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX idx_sync_jobs_status_available
        ON sync_jobs(status, available_at, created_at);
    CREATE TABLE sync_job_items (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        item_key TEXT NOT NULL,
        operation TEXT NOT NULL,
        payload_hash TEXT NOT NULL,
        remote_id TEXT,
        status TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        error_class TEXT,
        error_detail TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE(job_id, item_key),
        FOREIGN KEY (job_id) REFERENCES sync_jobs(id) ON DELETE CASCADE
    );
    CREATE INDEX idx_sync_job_items_status ON sync_job_items(job_id, status);
    CREATE TABLE provider_sync_cursors (
        provider TEXT NOT NULL,
        stream TEXT NOT NULL,
        cursor TEXT,
        high_water_mark TEXT,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (provider, stream)
    );
    CREATE TABLE change_history (
        id TEXT PRIMARY KEY,
        entity_type TEXT NOT NULL,
        entity_id TEXT NOT NULL,
        action TEXT NOT NULL,
        source TEXT NOT NULL,
        created_at TEXT NOT NULL,
        before_hash TEXT NOT NULL,
        after_hash TEXT NOT NULL,
        diff TEXT NOT NULL
    );
    CREATE INDEX idx_change_history_created_at ON change_history(created_at DESC);
    CREATE INDEX idx_change_history_entity ON change_history(entity_type, entity_id, created_at DESC);
    CREATE TABLE provider_refresh_history (
        id TEXT PRIMARY KEY,
        provider TEXT NOT NULL,
        area TEXT NOT NULL,
        operation_id TEXT NOT NULL,
        trigger TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        phase TEXT NOT NULL,
        status TEXT NOT NULL,
        error_code TEXT,
        next_retry_at TEXT
    );
    CREATE INDEX idx_provider_refresh_created_at ON provider_refresh_history(started_at DESC);
    CREATE INDEX idx_provider_refresh_area ON provider_refresh_history(provider, area, started_at DESC);
    CREATE TABLE nutrition_templates (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        payload TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE TABLE nutrition_sync_dates (
        meal_date TEXT PRIMARY KEY,
        revision INTEGER NOT NULL DEFAULT 1,
        sync_state TEXT NOT NULL DEFAULT 'pending' CHECK(sync_state IN ('pending', 'synced')),
        updated_at TEXT NOT NULL
    );
    CREATE TABLE sessions (
        token_hash TEXT PRIMARY KEY,
        csrf_hash TEXT NOT NULL,
        expires_at REAL NOT NULL,
        created_at TEXT NOT NULL,
        last_seen TEXT NOT NULL
    );
        """
    )
    execute_ddl(db, NUTRITION_PRODUCTS_DDL)
    execute_ddl(db, PROVIDER_TABLES_DDL)
    execute_ddl(db, REMOTE_LINKS_DDL)
    execute_ddl(db, OBSERVATION_LIFECYCLE_DDL)
    execute_ddl(db, SYNC_JOBS_BACKFILL_INDEX_DDL)
    execute_ddl(db, NUTRITION_LOGS_DDL)
    execute_ddl(db, PRODUCT_SIZES_DDL)
    execute_ddl(db, COACH_COMMANDS_DDL)
    execute_ddl(db, GARMIN_ACTIVITIES_DDL)
    execute_ddl(db, RACE_FUELLING_PLANS_DDL)
    execute_ddl(db, SESSION_TOLERANCE_DDL)
    execute_ddl(db, DIARY_DAY_MARKS_DDL)
    execute_ddl(db, PLANNED_ENTRIES_DDL)
    execute_ddl(db, POT_COOKS_DDL)
    execute_ddl(db, SATURATED_FAT_DDL)
    db.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")


def configure_cipher(db: Any, password: str) -> None:
    db.execute(f"PRAGMA key='{password.replace(chr(39), chr(39) * 2)}'")
    db.execute("PRAGMA cipher_compatibility = 4")
    # The database file stays encrypted. Memory security would mlock every
    # SQLCipher allocation; interleaved locked and unlocked heap ranges split
    # the process into tens of thousands of mappings until mmap fails near the
    # kernel's vm.max_map_count. Anyone able to read process memory or swap on
    # this host can also read APP_PASSWORD, so it adds little protection here.
    db.execute("PRAGMA cipher_memory_security = OFF")


def database_table_names(db: Any) -> set[str]:
    return {
        str(row["name"])
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        if not str(row["name"]).startswith("sqlite_")
    }


def database_index_names(db: Any) -> set[str]:
    return {
        str(row["name"])
        for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
        ).fetchall()
        if not str(row["name"]).startswith("sqlite_")
    }


def database_schema_signature(db: Any) -> tuple[tuple[str, str, str, str], ...]:
    """Compare all declared tables, constraints, indexes, triggers and views."""
    return tuple(
        (row["type"], row["name"], row["tbl_name"], " ".join(row["sql"].split()))
        for row in db.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master "
            "WHERE sql IS NOT NULL AND name NOT GLOB 'sqlite_*' ORDER BY type, name"
        )
    )


def database_schema_is_current(db: Any) -> bool:
    if (
        db.execute("PRAGMA user_version").fetchone()["user_version"]
        not in (0, CURRENT_SCHEMA_VERSION)
        or database_table_names(db) != set(CURRENT_DATABASE_SCHEMA)
        or database_index_names(db) != CURRENT_DATABASE_INDEXES
    ):
        return False
    return database_schema_signature(db) == _CURRENT_SIGNATURE and all(
        columns
        == {row["name"] for row in db.execute(f"PRAGMA table_info({table})").fetchall()}
        for table, columns in CURRENT_DATABASE_SCHEMA.items()
    )


def _reference_schema() -> tuple[
    tuple[tuple[str, str, str, str], ...], dict[str, set[str]], set[str]
]:
    """Read the signature, tables with columns and indexes of the live DDL.

    An empty in-memory reference contains schema only, never athlete data.
    """
    with closing(sqlite3.connect(":memory:")) as reference:
        reference.row_factory = sqlite3.Row
        initialize_schema(reference)
        tables = {
            table: {
                str(row["name"])
                for row in reference.execute(f"PRAGMA table_info({table})")
            }
            for table in database_table_names(reference)
        }
        return (
            database_schema_signature(reference),
            tables,
            database_index_names(reference),
        )


_CURRENT_SIGNATURE, CURRENT_DATABASE_SCHEMA, CURRENT_DATABASE_INDEXES = (
    _reference_schema()
)
