"""Versioned, transactional upgrades of supported encrypted application schemas.

The only supported baseline is schema version 26, written by release 2.0.5
and frozen as a test fixture. Older databases and backups are rejected unchanged; upgrade
them with release 2.0.5 first. The baseline keeps its frozen fixture in
tests/fixtures and its digest in backend.db.schema_history; each later schema
adds one upgrade step here, so the baseline reaches the current schema.
Released later schemas (v27 to v35) keep only their digests and enter the
chain there.
"""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any, Final

from backend.db.schema import (
    CURRENT_SCHEMA_VERSION,
    database_schema_is_current,
    database_schema_signature,
    execute_ddl,
)
from backend.db.schema_history import (
    ACCEPTED_SHAPES_BY_VERSION,
    OLDEST_SUPPORTED_SCHEMA_VERSION,
    SHAPE_CURRENT,
    SHAPE_SCHEMA_V26,
    SHAPE_SCHEMA_V27,
    SHAPE_SCHEMA_V28,
    SHAPE_SCHEMA_V29,
    SHAPE_SCHEMA_V30,
    SHAPE_SCHEMA_V31,
    SHAPE_SCHEMA_V32,
    SHAPE_SCHEMA_V33,
    SHAPE_SCHEMA_V34,
    SHAPE_SCHEMA_V35,
    SHAPE_SCHEMA_V36,
    SHAPE_SCHEMA_V37,
    SHAPE_SCHEMA_V38,
    SHAPE_SCHEMA_V39,
    SHAPE_SCHEMA_V40,
    SHAPE_SCHEMA_V41,
    released_shape,
)
from backend.errors import SchemaRefusedError

_LOGGER = logging.getLogger("intervals_coach")

_UNSUPPORTED_SCHEMA_MESSAGE = (
    "Die vorhandene Datenbank entspricht keinem unterstützten Schema. "
    "Der Datenbestand bleibt erhalten; bitte ein kompatibles Release verwenden."
)
_OLDER_SCHEMA_MESSAGE = (
    "Die Datenbank stammt aus einem Release vor 2.0.5 (Schema älter als 26) "
    "und wird nicht mehr unterstützt. Bitte zuerst mit Release 2.0.5 öffnen; "
    "der Datenbestand bleibt unverändert."
)


class OlderSchemaError(SchemaRefusedError):
    """The database predates the oldest supported schema; nothing was changed."""


def migrate_schema(
    db: Any, before_upgrade: Callable[[int], None] | None = None
) -> None:
    """Upgrade a supported schema to the current one, or reject it unchanged.

    The stored version and the frozen shape of the database are checked before
    any write. A supported shape is then upgraded step by step inside one
    savepoint. The caller owns the commit. DDL runs statement by statement,
    because executescript() would commit implicitly and break rollback.
    ``before_upgrade`` gets the stored version right before an upgrade starts
    (the pre-migration backup, #3760); when it raises, nothing is written.
    """
    version = db.execute("PRAGMA user_version").fetchone()["user_version"]
    if 0 < version < OLDEST_SUPPORTED_SCHEMA_VERSION:
        raise OlderSchemaError(_OLDER_SCHEMA_MESSAGE)
    if version not in ACCEPTED_SHAPES_BY_VERSION:
        raise SchemaRefusedError(
            "Die Datenbankversion wird von diesem Release nicht unterstützt."
        )
    current = database_schema_is_current(db)
    shape = SHAPE_CURRENT if current else released_shape(database_schema_signature(db))
    if shape is None or shape not in ACCEPTED_SHAPES_BY_VERSION[version]:
        raise SchemaRefusedError(_UNSUPPORTED_SCHEMA_MESSAGE)
    if shape == SHAPE_CURRENT:
        return
    if before_upgrade is not None:
        before_upgrade(version)
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    db.execute("SAVEPOINT schema_migration")
    try:
        _upgrade_from_shape(db, shape)
        db.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")
        if not database_schema_is_current(db):
            raise RuntimeError("Die Datenbankmigration konnte nicht validiert werden.")
    except Exception:
        _abandon_migration_savepoint(db)
        raise
    db.execute("RELEASE schema_migration")


def _abandon_migration_savepoint(db: Any) -> None:
    # Errors such as SQLITE_FULL can roll the whole transaction back and drop
    # the savepoint. Cleanup must never replace the original error; the
    # caller's rollback still discards whatever this could not undo.
    if not db.in_transaction:
        return
    with contextlib.suppress(Exception):
        db.execute("ROLLBACK TO schema_migration")
        db.execute("RELEASE schema_migration")


def _upgrade_from_shape(db: Any, shape: str) -> None:
    pending = shape
    while pending != SHAPE_CURRENT:
        next_shape, step = UPGRADE_STEPS[pending]
        step(db)
        pending = next_shape


# Own product columns of schema v26, copied unchanged into the canonical table.
_V26_PRODUCT_COLUMNS: Final = (
    "id, barcode, name, brand, basis_amount, basis_unit, kcal, carbs_g, protein_g, "
    "fat_g, sugar_g, fiber_g, salt_g, source, source_url, external_id, provenance, "
    "extraction_confidence, status, created_at, updated_at, favorite"
)


# Frozen copy of the v27 product table (#2364): later schemas add their own step.
_V27_PRODUCTS_DDL: Final = """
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
_V27_NUTRIENTS: Final = (
    "kcal",
    "carbs_g",
    "protein_g",
    "fat_g",
    "sugar_g",
    "fiber_g",
    "salt_g",
)
_V27_ORIGINS: Final = {"off": "open_food_facts", "yazio": "yazio", "bls": "bls"}
_V27_FOOD_COLUMN_FIELDS: Final = frozenset(
    {
        "id",
        "name",
        "brands",
        "basis_amount",
        "basis_unit",
        "per_100",
        "source_url",
        "barcode",
    }
)


def _v27_origin(food_id: str) -> str:
    return _V27_ORIGINS[food_id.split(":", 1)[0]]


def _v27_store_food(
    db: Any, food: dict[str, Any], fetched_at: str, updated_at: str
) -> bool:
    """Store a mirrored food as a product of its database; an own product of its id wins."""
    payload = {key: value for key, value in food.items() if key != "fetched_at"}
    food_id = str(payload["id"])
    origin = _v27_origin(food_id)
    barcode = (
        str(payload.get("barcode") or "")
        if origin == "yazio"
        else food_id.removeprefix("off:")
    ) or None
    per_100 = payload.get("per_100")
    per_100 = per_100 if isinstance(per_100, dict) else {}
    details = {
        key: value
        for key, value in payload.items()
        if key not in _V27_FOOD_COLUMN_FIELDS
    }
    if absent := [key for key in _V27_NUTRIENTS if key not in per_100]:
        details["absent_nutrients"] = absent
    for field in ("brands", "source_url"):
        if field not in payload:
            details.setdefault("absent_fields", []).append(field)
        elif not isinstance(payload[field], str):
            details[field] = payload[field]
    refreshed = {
        "name": payload["name"],
        "brand": str(payload.get("brands") or ""),
        "basis_amount": payload.get("basis_amount") or 100,
        "basis_unit": payload.get("basis_unit"),
        **{key: per_100.get(key) for key in _V27_NUTRIENTS},
        "source_url": str(payload.get("source_url") or ""),
        "details": json.dumps(details, ensure_ascii=False),
        "fetched_at": fetched_at,
        "updated_at": updated_at or fetched_at,
    }
    values = {
        "id": food_id,
        "barcode": barcode,
        **refreshed,
        "source": origin,
        "external_id": food_id,
        "provenance": json.dumps({"kind": origin}),
        "origin": origin,
        "created_at": updated_at or fetched_at,
    }
    return (
        db.execute(
            "INSERT INTO nutrition_products("
            + ", ".join(values)
            + ") VALUES ("
            + ", ".join("?" for _ in values)
            + ") ON CONFLICT(id) DO UPDATE SET "
            "barcode=COALESCE(excluded.barcode, barcode), "
            + ", ".join(f"{column}=excluded.{column}" for column in refreshed)
            + " WHERE nutrition_products.origin <> 'own'",
            tuple(values.values()),
        ).rowcount
        > 0
    )


def _v27_fill_own(
    db: Any, product_id: str, food: Mapping[str, Any], fetched_at: str
) -> bool:
    """Fill an own product's empty brand and nutrients from a food; existing values win."""
    row = db.execute(
        "SELECT brand, basis_amount, basis_unit, details, "
        + ", ".join(_V27_NUTRIENTS)
        + " FROM nutrition_products WHERE id=?",
        (product_id,),
    ).fetchone()
    per_100 = food.get("per_100")
    same_unit = (
        food.get("basis_unit") is not None
        and food.get("basis_unit") == row["basis_unit"]
    )
    values = per_100 if same_unit and isinstance(per_100, dict) else {}
    scale = row["basis_amount"] / (food.get("basis_amount") or 100)
    updates: dict[str, Any] = {
        key: value if scale == 1 else round(value * scale, 3)
        for key in _V27_NUTRIENTS
        if row[key] is None
        and isinstance(value := values.get(key), int | float)
        and not isinstance(value, bool)
    }
    if not row["brand"] and food.get("brands"):
        updates["brand"] = str(food["brands"])
    if not updates:
        return False
    origin = _v27_origin(str(food["id"]))
    passed_on = food.get("filled_fields") or {}
    details = json.loads(row["details"])
    details.setdefault("filled_fields", {}).update(
        {
            key: passed_on.get(key) or {"origin": origin, "fetched_at": fetched_at}
            for key in updates
        }
    )
    db.execute(
        "UPDATE nutrition_products SET "
        + ", ".join(f"{key}=?" for key in updates)
        + ", details=? WHERE id=?",
        (*updates.values(), json.dumps(details, ensure_ascii=False), product_id),
    )
    return True


def _v27_fill_own_from_foods(db: Any, product_id: str, barcode: str) -> bool:
    """Fill an own product from the stored foods of its EAN, newest first."""
    filled = False
    for row in db.execute(
        "SELECT id, brand, basis_amount, basis_unit, details, fetched_at, "
        + ", ".join(_V27_NUTRIENTS)
        + " FROM nutrition_products WHERE origin <> 'own' AND barcode=? "
        "ORDER BY fetched_at DESC LIMIT 5",
        (barcode,),
    ).fetchall():
        food = {
            "id": row["id"],
            "brands": row["brand"],
            "basis_amount": row["basis_amount"],
            "basis_unit": row["basis_unit"],
            "per_100": {key: row[key] for key in _V27_NUTRIENTS},
            "filled_fields": json.loads(row["details"]).get("filled_fields"),
        }
        filled |= _v27_fill_own(db, product_id, food, row["fetched_at"])
    return filled


def _canonical_products(db: Any) -> None:
    """Schema v27: own products and mirrored foods in one canonical product table.

    Every own product keeps its row and id as origin 'own'. Every mirrored food
    becomes a product of its database's origin with its fetch time, id and all
    fields. An own product with the EAN of mirrored foods wins: only its empty
    fields are filled, newest food first, and the foods stay stored. The step
    uses its own frozen copy of the v27 table and row move (#2364), so later
    changes to the live product DDL or repositories never change its result.
    """
    db.execute("DROP INDEX idx_nutrition_products_name")
    db.execute("DROP INDEX idx_nutrition_products_status")
    db.execute("ALTER TABLE nutrition_products RENAME TO nutrition_products_v26")
    execute_ddl(db, _V27_PRODUCTS_DDL)
    db.execute(
        f"INSERT INTO nutrition_products({_V26_PRODUCT_COLUMNS}) "
        f"SELECT {_V26_PRODUCT_COLUMNS} FROM nutrition_products_v26"
    )
    db.execute("DROP TABLE nutrition_products_v26")
    moved = 0
    for row in db.execute(
        "SELECT food_id, barcode, payload, fetched_at, updated_at "
        "FROM food_database_entries ORDER BY fetched_at DESC, food_id"
    ).fetchall():
        food = json.loads(row["payload"])
        if row["barcode"]:
            food["barcode"] = row["barcode"]
        if _v27_store_food(db, food, row["fetched_at"], row["updated_at"]):
            moved += 1
        else:
            # An own product already holds the food's id: it wins.
            _v27_fill_own(db, row["food_id"], food, row["fetched_at"])
    db.execute("DROP TABLE food_database_entries")
    merged = sum(
        _v27_fill_own_from_foods(db, own["id"], own["barcode"])
        for own in db.execute(
            "SELECT id, barcode FROM nutrition_products "
            "WHERE origin = 'own' AND barcode IS NOT NULL"
        ).fetchall()
    )
    _LOGGER.info(
        "Schema v27: %s database foods moved into the product table; "
        "%s own products filled from foods with their EAN.",
        moved,
        merged,
    )


# Frozen copy of the v28 decision table; the live DDL may change later.
_V28_CALENDAR_DECISIONS_DDL: Final = """
    CREATE TABLE external_calendar_decisions (
        uid TEXT NOT NULL CHECK (length(uid) BETWEEN 1 AND 500),
        occurrence_start TEXT NOT NULL DEFAULT '' CHECK (length(occurrence_start) <= 40),
        impact TEXT NOT NULL CHECK (impact IN ('block', 'short', 'easy', 'none')),
        decided_at TEXT NOT NULL,
        PRIMARY KEY (uid, occurrence_start)
    )"""


def _calendar_decisions(db: Any) -> None:
    """Schema v28: an empty table for the athlete's calendar event decisions."""
    execute_ddl(db, _V28_CALENDAR_DECISIONS_DDL)


# Frozen copy of the v29 location column; the live DDL may change later.
_V29_COMPETITION_LOCATION_DDL: Final = (
    "ALTER TABLE competitions ADD COLUMN location TEXT NOT NULL DEFAULT '' "
    "CHECK (length(location) <= 200)"
)


def _competition_location(db: Any) -> None:
    """Schema v29: every competition gains an empty location (#2803)."""
    execute_ddl(db, _V29_COMPETITION_LOCATION_DDL)


# Frozen copy of the v30 curve table; the live DDL may change later.
_V30_SESSION_CURVES_DDL: Final = """
    CREATE TABLE session_curves (
        activity_id TEXT PRIMARY KEY REFERENCES activity_sessions(activity_id),
        fingerprint TEXT NOT NULL CHECK (length(fingerprint) = 64),
        payload TEXT NOT NULL CHECK (json_valid(payload) AND json_type(payload) = 'object'),
        computed_at TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )"""


def _session_curves(db: Any) -> None:
    """Schema v30: an empty table for each session's stored curves (#2821)."""
    execute_ddl(db, _V30_SESSION_CURVES_DDL)


# Frozen copy of the v31 columns; the live DDL may change later.
_V31_DEVICE_WORKOUT_DDL: Final = """
    ALTER TABLE activity_laps ADD COLUMN workout_step_index INTEGER CHECK (workout_step_index IS NULL OR workout_step_index BETWEEN 0 AND 999);
    ALTER TABLE activity_laps ADD COLUMN lap_trigger TEXT CHECK (lap_trigger IS NULL OR length(lap_trigger) BETWEEN 1 AND 32);
    ALTER TABLE activity_laps ADD COLUMN avg_respiration_rate_brpm REAL;
    ALTER TABLE activity_laps ADD COLUMN max_respiration_rate_brpm REAL;
    ALTER TABLE activity_laps ADD COLUMN avg_grade_adjusted_speed_mps REAL;
    ALTER TABLE activity_detail_sets ADD COLUMN workout_steps TEXT CHECK (workout_steps IS NULL OR (detail_kind = 'laps' AND json_valid(workout_steps) AND json_type(workout_steps) = 'array'));
    ALTER TABLE activity_detail_sets ADD COLUMN device_zones TEXT CHECK (device_zones IS NULL OR (detail_kind = 'streams' AND json_valid(device_zones) AND json_type(device_zones) = 'object'))"""


def _device_workout(db: Any) -> None:
    """Schema v31: every lap and detail set gains empty watch workout columns (#2220)."""
    execute_ddl(db, _V31_DEVICE_WORKOUT_DDL)


# The v31 diary columns, copied unchanged into the v32 table.
_V31_NUTRITION_LOG_COLUMNS: Final = (
    "id, nutrition_basis, meal_date, logged_at, meal_type, description, kcal, "
    "carbs_g, protein_g, fat_g, source, sync_state, created_at, updated_at, "
    "logged_time_known"
)
# Frozen copy of the v32 diary table (#2364); the live DDL may change later.
_V32_NUTRITION_LOGS_DDL: Final = """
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


def _session_fuelling(db: Any) -> None:
    """Schema v32: the diary gains session slots, a drink volume and a session.

    SQLite cannot change a CHECK, so the table is rebuilt the v27 way: the old
    table is renamed, the frozen v32 table created and every row copied with
    explicit columns; the new columns stay NULL (#3234).
    """
    db.execute("DROP INDEX idx_nutrition_logs_date")
    db.execute("ALTER TABLE nutrition_logs RENAME TO nutrition_logs_v31")
    execute_ddl(db, _V32_NUTRITION_LOGS_DDL)
    db.execute(
        f"INSERT INTO nutrition_logs({_V31_NUTRITION_LOG_COLUMNS}) "
        f"SELECT {_V31_NUTRITION_LOG_COLUMNS} FROM nutrition_logs_v31"
    )
    copied, kept = (
        db.execute(f"SELECT COUNT(*) AS row_count FROM {table}").fetchone()["row_count"]
        for table in ("nutrition_logs", "nutrition_logs_v31")
    )
    if copied != kept:
        raise RuntimeError(
            "Die Ernährungseinträge wurden nicht vollständig übernommen."
        )
    db.execute("DROP TABLE nutrition_logs_v31")


# Frozen copy of the v33 product sizes (#3452); the live DDL may change later.
_V33_PRODUCT_SIZES_DDL: Final = """
    ALTER TABLE nutrition_products ADD COLUMN portion_amount REAL CHECK (portion_amount IS NULL OR (typeof(portion_amount) IN ('integer', 'real') AND portion_amount > 0));
    ALTER TABLE nutrition_products ADD COLUMN portion_unit TEXT CHECK ((portion_unit IS NULL) = (portion_amount IS NULL) AND (portion_unit IS NULL OR portion_unit IN ('g', 'ml')));
    ALTER TABLE nutrition_products ADD COLUMN package_amount REAL CHECK (package_amount IS NULL OR (typeof(package_amount) IN ('integer', 'real') AND package_amount > 0));
    ALTER TABLE nutrition_products ADD COLUMN package_unit TEXT CHECK ((package_unit IS NULL) = (package_amount IS NULL) AND (package_unit IS NULL OR package_unit IN ('g', 'ml')))"""


def _product_sizes(db: Any) -> None:
    """Schema v33: products gain a portion and a package size, empty for every
    stored product (#3452)."""
    execute_ddl(db, _V33_PRODUCT_SIZES_DDL)


# Frozen copy of the v34 feel column (#4199); the live DDL may change later.
_V34_FEEDBACK_FEEL_DDL: Final = """
    ALTER TABLE activity_feedback ADD COLUMN feel INTEGER CHECK (feel IS NULL OR (typeof(feel) = 'integer' AND feel BETWEEN 1 AND 5))"""


def _feedback_feel(db: Any) -> None:
    """Schema v34: session feedback gains the athlete's own feel, empty for
    every stored note (#4199)."""
    execute_ddl(db, _V34_FEEDBACK_FEEL_DDL)


_V35_CREDENTIAL_FIELDS: Final = (
    "openai_api_key",
    "openai_base_url",
    "anthropic_api_key",
    "anthropic_base_url",
)
_V35_CAPTURE_SERVICES: Final = frozenset(
    {"openai", "anthropic", "openai-check", "anthropic-check"}
)
# What the turn undo, the retention purge and the change list read of an
# in-app receipt; everything else is conversation text or provider state.
_V35_RECEIPT_FIELDS: Final = ("status", "change_summary")
_V35_STEP_FIELDS: Final = ("tool", "changes", "record_ids", "snapshot")
_V35_RESULT_FIELDS: Final = ("ok", "status")


def _v35_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _v35_loaded(text: Any) -> Any:
    try:
        return json.loads(text)
    except TypeError, ValueError:
        return None


def _v35_step(step: dict[str, Any]) -> dict[str, Any]:
    kept: dict[str, Any] = {key: step[key] for key in _V35_STEP_FIELDS if key in step}
    result = step.get("result")
    if isinstance(result, dict):
        kept["result"] = {
            key: result[key] for key in _V35_RESULT_FIELDS if key in result
        }
    return kept


def _v35_receipt(text: Any) -> str:
    """An in-app receipt by allowlist; one that is no JSON object keeps nothing."""
    receipt = _v35_loaded(text)
    receipt = receipt if isinstance(receipt, dict) else {}
    kept: dict[str, Any] = {
        key: receipt[key] for key in _V35_RECEIPT_FIELDS if key in receipt
    }
    steps = receipt.get("command_receipts")
    if isinstance(steps, list):
        kept["command_receipts"] = [
            _v35_step(step) for step in steps if isinstance(step, dict)
        ]
    return _v35_json(kept)


def _v35_kv_value(db: Any, key: str) -> Any:
    row = db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return None if row is None else _v35_loaded(row["value"])


def _v35_credentials(db: Any) -> None:
    """Drop the model fields; the rest is written as ``provider_credentials`` writes it."""
    stored = _v35_kv_value(db, "provider_credentials")
    if not isinstance(stored, dict) or not set(_V35_CREDENTIAL_FIELDS) & set(stored):
        return
    kept = {k: v for k, v in stored.items() if k not in _V35_CREDENTIAL_FIELDS}
    if not kept:
        db.execute("DELETE FROM kv WHERE key = 'provider_credentials'")
        return
    db.execute(
        "UPDATE kv SET value = ? WHERE key = 'provider_credentials'",
        (json.dumps(kept, separators=(",", ":"), sort_keys=True),),
    )


def _v35_model_capture(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    event, details = entry.get("event"), entry.get("details")
    return (isinstance(event, str) and event.startswith(("openai_", "anthropic_"))) or (
        isinstance(details, dict) and details.get("service") in _V35_CAPTURE_SERVICES
    )


def _v35_captures(db: Any) -> None:
    """Drop the captured model requests; every other entry stays in order."""
    entries = _v35_kv_value(db, "diagnostic_capture_entries")
    if not isinstance(entries, list):
        return
    kept = [entry for entry in entries if not _v35_model_capture(entry)]
    if len(kept) != len(entries):
        db.execute(
            "UPDATE kv SET value = ? WHERE key = 'diagnostic_capture_entries'",
            (_v35_json(kept),),
        )


def _retire_coach_conversations(db: Any) -> None:
    """Schema v35: the retired in-app Coach's conversations go (#4404, BR-R1).

    Messages with their attachments, the chat cards, the provider state and
    usage, the model credential fields, the captured model requests and the
    conversation text of in-app receipts are deleted; each in-app receipt keeps
    its change list for undo. A conversation id that does not start with
    ``mcp:`` becomes NULL. MCP turns (``mcp:`` ids) stay byte-identical.
    """
    db.execute("DROP TABLE messages")
    db.execute("DROP TABLE coach_action_proposals")
    _v35_rows(db)


def _v35_rows(db: Any) -> None:
    """The v35 step's rewrite of the rows that stay (key/value, receipts, drafts)."""
    # The provider state, model selection, usage and automatic turns, each key
    # by its exact name, never by a pattern.
    db.execute(
        "DELETE FROM kv WHERE key IN ("
        "'openai_conversation_id', 'chat_generation', 'last_chat_reset_at', "
        "'coach_pending_request', 'last_coach_ai_provider', "
        "'morning_checkin_date', 'morning_checkin_status', "
        "'openai_status', 'anthropic_status', 'openai_usage', 'anthropic_usage', "
        "'openai_rate_limits', 'claude_models', "
        "'selected_model_openai', 'selected_model_planning', "
        "'selected_model_nutrition', 'selected_thinking_level', "
        "'selected_thinking_level_planning', 'selected_thinking_level_nutrition', "
        "'selected_service_tier', 'coach_automatic_turns', "
        "'coach_automatic_sessions', 'coach_automatic_turn_counts', "
        "'morning_checkin_running', 'morning_checkin_attempted', "
        "'morning_checkin_attempted_at', 'morning_checkin_error', "
        "'morning_checkin_attempt_count', 'selected_model', 'selected_ai_provider')"
    )
    _v35_credentials(db)
    commands = db.execute(
        "SELECT id, receipt FROM coach_commands WHERE client_turn_id IS NULL "
        "OR substr(client_turn_id, 1, 4) <> 'mcp:'"
    ).fetchall()
    for command in commands:
        receipt = command["receipt"]
        db.execute(
            "UPDATE coach_commands SET receipt = ?, conversation_id = NULL WHERE id = ?",
            (None if receipt is None else _v35_receipt(receipt), command["id"]),
        )
    db.execute(
        "UPDATE coach_plan_artifacts SET conversation_id = NULL "
        "WHERE conversation_id IS NOT NULL AND substr(conversation_id, 1, 4) <> 'mcp:'"
    )
    # The MCP undo copies (``mcp_snapshot:*``) stay as they are: an MCP receipt
    # keeps the hash of its copy, so a rewrite would break that turn's undo.
    _v35_captures(db)


# Frozen copies of the v36 tables (#4866); the live DDL may change later.
_V36_COACH_COMMANDS_DDL: Final = """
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
_V36_COACH_COMMAND_COLUMNS: Final = (
    "id, client_turn_id, conversation_id, intent, target_system, artifact_id, "
    "status, receipt, error_class, created_at, updated_at"
)
_V36_GARMIN_ACTIVITIES_DDL: Final = """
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
# The retired training tables (#4866), each child before the table it
# references, so every drop also passes with foreign keys on.
_V36_RETIRED_TABLES: Final = (
    "activity_stream_channels",
    "activity_laps",
    "activity_zone_times",
    "activity_strength_sets",
    "activity_detail_sets",
    "activity_detail_analysis",
    "session_curves",
    "activity_feedback",
    "activity_records",
    "activity_sessions",
    "coach_plan_artifacts",
    "public_event_candidates",
    "public_event_sources",
    "external_calendar_events",
    "external_calendar_decisions",
    "workout_library",
    "planned_units",
    "planning_state",
    "training_plans",
    "plan_adjustments",
    "competitions",
    "competition_sync_tombstones",
    "athlete_checkins",
    "zone_configurations",
    "power_curve_points",
    "power_curve_fetches",
    "gear_activity_links",
    "gear_items",
    "sleep_periods",
    "categorical_observations",
)
# The key/value prefix of an MCP turn's undo copy (``snapshot_rows``).
_V36_SNAPSHOT_PREFIX: Final = "mcp_snapshot:"
# The key/value state of the retired features, each by its exact name.
_V36_RETIRED_KV_KEYS: Final = (
    "activity_routes", "activity_routes_state", "activity_weather_state",
    "calendar_weather_history", "canonical_backfill_state",
    "cap_origin_backfill_state", "competition_weather", "first_threshold_seed_state",
    "fit_inventory", "fit_value_probe", "garmin_activity_detail_backfill",
    "garmin_app_workout_cleanup", "garmin_auto_off", "garmin_auto_send",
    "garmin_capability_illness_push", "garmin_capability_nutrition_push",
    "garmin_capability_sleep_push", "garmin_detail_fallback",
    "garmin_detail_issue_kinds", "garmin_equipment_initialized",
    "garmin_illness_push_counts", "garmin_metric_export_enabled",
    "garmin_metric_export_fields", "garmin_nutrition_backfill_done",
    "garmin_nutrition_meals_shape", "garmin_nutrition_push_counts",
    "garmin_own_cleanup", "garmin_rating_backfill_state", "garmin_sleep_first_push",
    "garmin_sleep_push_counts", "garmin_threshold_store_state", "gps_tracks_enabled",
    "infection_hint_dismissed", "intervals_competition_sync_failure",
    "intervals_last_output_failed_at", "intervals_last_output_ok_at",
    "last_competition_sync_at", "last_competition_sync_error",
    "last_external_calendar_sync_at", "last_external_calendar_sync_error",
    "last_external_calendar_sync_skipped", "last_garmin_metric_export_status",
    "last_library_push_at", "last_library_sync_error", "last_wahoo_sync_at",
    "last_wahoo_sync_error", "local_load_state", "local_load_strength_gaps",
    "morning_body_battery_history", "rating_backfill_removal_state",
    "session_analysis_state", "session_metrics_state", "session_rebundle_state",
    "stream_backfill_state:garmin", "stream_backfill_state:wahoo",
    "threshold_offer_dismissals", "wahoo_activity_detail_state", "weather_cache",
    "weather_failure", "workout_library_archive_purged",
    # The sync bookkeeping of the retired sources (Intervals.icu reads, Wahoo
    # activities, the calendar feed, the weather).
    "sync_intervals_last_success_at", "sync_intervals_last_attempt_at",
    "intervals_sync_days", "intervals_full_resync_running",
    "intervals_full_resync_status", "sync_wahoo_last_success_at",
    "sync_wahoo_last_attempt_at", "wahoo_sync_days", "wahoo_full_resync_running",
    "wahoo_full_resync_status", "sync_calendar_last_success_at",
    "sync_calendar_last_attempt_at", "calendar_sync_days",
    "calendar_full_resync_running", "calendar_full_resync_status",
    "sync_weather_last_success_at", "sync_weather_last_attempt_at",
    "weather_sync_days", "weather_full_resync_running", "weather_full_resync_status",
    # Garmin state that no kept code writes or reads any more.
    "garmin_sdk_skipped", "garmin_sdk_threshold_failures",
    "garmin_sleep_temperature_keys",
)  # fmt: skip
# Per-record key/value state of the retired features, by its exact prefix.
_V36_RETIRED_KV_PREFIXES: Final = (
    "checkin_complaints:", "checkin_day_status:", "checkin_symptoms:",
    "checkin_tags:", "coach_plan_constraints:", "competition_tombstone:",
    "equipment:", "equipment_assignment:", "equipment_maintenance:",
    "equipment_planned:", "equipment_rule:", "equipment_rule_apply:",
    "garmin_run_sent:", "metric_export_baseline:intervals:", "race_caffeine:",
    "threshold_zone_preview:",
)  # fmt: skip
# Garmin's capability pauses (``garmin_capability_<source>`` and the backfill's
# ``garmin_capability_wellness_backfill_<source>``) of the retired sources go;
# the pauses of the sources the refresh still reads, the weight push and the
# rate-limit wait stay.
_V36_CAPABILITY_PREFIX: Final = "garmin_capability_"
_V36_KEPT_CAPABILITY_KEYS: Final = (
    "garmin_capability__rate_limited_until",
    "garmin_capability_body_push",
    "garmin_capability_activities",
    "garmin_capability_daily_stats",
    "garmin_capability_weight",
    "garmin_capability_wellness_backfill_daily_stats",
    "garmin_capability_wellness_backfill_weight",
)  # fmt: skip
# Raw provider records the kept features read: the Garmin health records of the
# weigh-ins and the daily summaries (a record id is ``section/key``).
_V36_KEPT_PROVIDER_RECORD: Final = ("garmin", "health")
_V36_KEPT_HEALTH_SECTIONS: Final = ("daily_stats", "weight", "weigh_ins", "weighIns")
# The Garmin state blob (``garmin_state``): top-level keys and the sync
# bookkeeping of the retired reads.
_V36_RETIRED_GARMIN_STATE_KEYS: Final = ("morning_body_battery",)
_V36_RETIRED_PROVIDER_SYNC_KEYS: Final = (
    "sdk_read_on", "daily_metrics_retry", "daily_metrics_retry_other",
    "daily_metrics_attempts", "daily_families", "body_battery_reconciled_on",
    "training_refetch", "daily_training_refetch", "device_synced_at",
    "device_sync_read_at", "skipped_sources", "weight_refetch",
)  # fmt: skip
# Links of the retired remote writes; body composition (Garmin, Wahoo) stays.
_V36_RETIRED_LINK_KINDS: Final = (
    "library_workout", "planned_unit", "competition", "observation",
    "nutrition_entry", "lifestyle_illness", "sleep_schedule",
)  # fmt: skip
# Training and recovery metrics no kept feature reads or writes.
_V36_RETIRED_METRICS: Final = (
    "ftp", "threshold_hr", "threshold_pace", "run_threshold_power", "indoor_ftp",
    "eftp", "w_prime", "zone2_pace", "first_threshold_hr", "ctl", "atl", "form",
    "training_load", "session_load", "intensity_factor", "efficiency_factor",
    "variability_index", "mechanical_work", "aerobic_decoupling", "vo2max",
    "readiness", "race_prediction_5k", "race_prediction_10k",
    "race_prediction_half", "race_prediction_full", "personal_record_1k",
    "personal_record_5k", "personal_record_10k", "personal_record_half",
    "personal_record_full", "endurance_score", "endurance_score_group_average",
    "endurance_score_group_max", "acute_load", "chronic_load",
    "acute_chronic_ratio", "load_balance_aerobic_low",
    "load_balance_aerobic_low_target_min", "load_balance_aerobic_low_target_max",
    "load_balance_aerobic_high", "load_balance_aerobic_high_target_min",
    "load_balance_aerobic_high_target_max", "load_balance_anaerobic",
    "load_balance_anaerobic_target_min", "load_balance_anaerobic_target_max",
    "running_tolerance", "morning_body_battery", "body_battery_before_sleep",
    "activity_weather_temperature", "activity_weather_apparent_temperature",
    "activity_weather_humidity", "activity_weather_wind_speed",
    "activity_weather_precipitation", "activity_weather_wind_direction",
    "activity_weather_headwind",
    # Recovery values the refresh no longer reads and no kept feature shows;
    # weight and body, energy, steps, stress, hydration, intensity-minute and
    # daytime pulse-ox values stay.
    "max_hr", "resting_hr", "hrv_rmssd", "hrv_sdnn", "hrv_weekly_average",
    "sleep_duration", "sleep_score", "spo2", "spo2_lowest", "respiration_rate",
    "sleeping_hr", "body_battery", "body_battery_charged", "body_battery_drained",
    "manual_stress", "subjective_fatigue", "subjective_soreness",
    "subjective_stress", "subjective_mood", "height",
)  # fmt: skip
# The stored profile's training fields; person, goals, body, sleep target and
# energy fields stay.
_V36_RETIRED_PROFILE_FIELDS: Final = (
    "sports", "training_background", "typical_weekly_volume", "availability",
    "constraints", "equipment", "training_preferences",
    "training_preferences_running", "training_preferences_cycling",
    "training_preferences_swimming", "training_preferences_strength",
    "training_preferences_mobility", "training_model", "performance_notes",
    "weather_location", "fueling_tolerance", "planned_bedtime",
    "first_threshold_hr", "first_threshold_origin", "first_threshold_pct",
    "preferred_source_thresholds", "preferred_source_hrv",
    "preferred_source_resting_hr", "preferred_source_sleep",
)  # fmt: skip


def _in_list(values: tuple[str, ...]) -> str:
    return ", ".join("?" for _ in values)


def _retire_training(db: Any) -> None:
    """Schema v36: Pacecraft-lite drops the training features (#4866).

    A named exception to the data-preservation contract (athlete, 2026-12-09):
    the training tables go with their rows, and the rows, links, key/value
    state and profile fields that only they used are deleted. The Coach's
    receipts lose their reference to the retired plan drafts, the diary its
    session links; a thin Garmin activity table is added for the energy model.
    """
    db.execute("ALTER TABLE coach_commands RENAME TO coach_commands_v35")
    execute_ddl(db, _V36_COACH_COMMANDS_DDL)
    db.execute(
        f"INSERT INTO coach_commands({_V36_COACH_COMMAND_COLUMNS}) "
        f"SELECT {_V36_COACH_COMMAND_COLUMNS} FROM coach_commands_v35"
    )
    copied, kept = (
        db.execute(f"SELECT COUNT(*) AS row_count FROM {table}").fetchone()["row_count"]
        for table in ("coach_commands", "coach_commands_v35")
    )
    if copied != kept:
        raise RuntimeError("Die Coach-Protokolle wurden nicht vollständig übernommen.")
    db.execute("DROP TABLE coach_commands_v35")
    for table in _V36_RETIRED_TABLES:
        db.execute(f"DROP TABLE {table}")
    execute_ddl(db, _V36_GARMIN_ACTIVITIES_DDL)
    _v36_rows(db)


def _v36_rows(db: Any) -> None:
    """The v36 step's deletions in the tables that stay."""
    for key in _V36_RETIRED_KV_KEYS:
        db.execute("DELETE FROM kv WHERE key = ?", (key,))
    for prefix in _V36_RETIRED_KV_PREFIXES:
        db.execute("DELETE FROM kv WHERE substr(key, 1, ?) = ?", (len(prefix), prefix))
    db.execute(
        "DELETE FROM kv WHERE substr(key, 1, ?) = ? "
        "AND key NOT IN (SELECT value FROM json_each(?))",
        (
            len(_V36_CAPABILITY_PREFIX),
            _V36_CAPABILITY_PREFIX,
            json.dumps(_V36_KEPT_CAPABILITY_KEYS),
        ),
    )
    db.execute(
        "DELETE FROM provider_records WHERE NOT (provider = ? AND record_kind = ? "
        "AND substr(source_record_id, 1, instr(source_record_id || '/', '/') - 1) "
        f"IN ({_in_list(_V36_KEPT_HEALTH_SECTIONS)}))",
        (*_V36_KEPT_PROVIDER_RECORD, *_V36_KEPT_HEALTH_SECTIONS),
    )
    db.execute(
        f"DELETE FROM remote_links WHERE entity_kind IN "
        f"({_in_list(_V36_RETIRED_LINK_KINDS)})",
        _V36_RETIRED_LINK_KINDS,
    )
    db.execute(
        f"DELETE FROM observations WHERE metric IN ({_in_list(_V36_RETIRED_METRICS)})",
        _V36_RETIRED_METRICS,
    )
    db.execute(
        "UPDATE nutrition_logs SET session_id = NULL WHERE session_id IS NOT NULL"
    )
    # An MCP undo copy naming a retired table cannot be put back any more; its
    # turn's undo then fails closed as a missing snapshot.
    db.execute(
        "DELETE FROM kv WHERE substr(key, 1, ?) = ? AND EXISTS (SELECT 1 FROM "
        "json_each(CASE WHEN json_valid(kv.value) THEN kv.value ELSE '{}' END, "
        "'$.calls') AS call, json_each(CASE WHEN call.type = 'object' "
        "THEN call.value ELSE '{}' END, '$.rows') AS stored "
        "WHERE stored.key IN (SELECT value FROM json_each(?)))",
        (
            len(_V36_SNAPSHOT_PREFIX),
            _V36_SNAPSHOT_PREFIX,
            json.dumps(_V36_RETIRED_TABLES),
        ),
    )
    _v36_credentials(db)
    _v36_garmin_state(db)
    _v36_profile(db)


def _v36_credentials(db: Any) -> None:
    """Drop the stored address of the retired calendar feed (a private link)."""
    stored = _v35_kv_value(db, "provider_credentials")
    if not isinstance(stored, dict) or "calendar_ical_url" not in stored:
        return
    kept = {k: v for k, v in stored.items() if k != "calendar_ical_url"}
    if not kept:
        db.execute("DELETE FROM kv WHERE key = 'provider_credentials'")
        return
    db.execute(
        "UPDATE kv SET value = ? WHERE key = 'provider_credentials'",
        (json.dumps(kept, separators=(",", ":"), sort_keys=True),),
    )


def _v36_garmin_state(db: Any) -> None:
    """Drop the sync bookkeeping of the retired Garmin reads from the state blob."""
    state = _v35_kv_value(db, "garmin_state")
    if not isinstance(state, dict):
        return
    sync = state.get("provider_sync")
    if isinstance(sync, dict):
        sync = {
            key: value
            for key, value in sync.items()
            if key not in _V36_RETIRED_PROVIDER_SYNC_KEYS
        }
    kept = {
        key: sync if key == "provider_sync" else value
        for key, value in state.items()
        if key not in _V36_RETIRED_GARMIN_STATE_KEYS
    }
    freshness = kept.get("source_freshness")
    if isinstance(freshness, dict) and "activities" in freshness:
        # The activities went with their table: the first refresh reads the
        # initial window again, not a catch-up from the old coverage.
        kept["source_freshness"] = {
            key: value for key, value in freshness.items() if key != "activities"
        }
    if kept != state:
        # The state is written as ``garmin_store.write_state`` writes it.
        db.execute(
            "UPDATE kv SET value = ? WHERE key = 'garmin_state'",
            (
                json.dumps(
                    kept, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ),
            ),
        )


def _v36_profile(db: Any) -> None:
    """Drop the training fields; the rest is written as the profile save writes it."""
    profile = _v35_kv_value(db, "profile")
    if not isinstance(profile, dict) or not set(_V36_RETIRED_PROFILE_FIELDS) & set(
        profile
    ):
        return
    kept = {
        key: value
        for key, value in profile.items()
        if key not in _V36_RETIRED_PROFILE_FIELDS
    }
    db.execute(
        "UPDATE kv SET value = ? WHERE key = 'profile'",
        (json.dumps(kept, ensure_ascii=False),),
    )


# Frozen copy of the v37 race plan table (#4913); the live DDL may change later.
_V37_RACE_FUELLING_PLANS_DDL: Final = """
    CREATE TABLE race_fuelling_plans (
        race_date TEXT PRIMARY KEY CHECK (race_date IS date(race_date)),
        race_name TEXT NOT NULL CHECK (length(race_name) BETWEEN 1 AND 200),
        start_time TEXT CHECK (start_time IS NULL OR (length(start_time) = 5 AND start_time GLOB '[0-2][0-9]:[0-5][0-9]')),
        duration_s REAL CHECK (duration_s IS NULL OR (duration_s > 0 AND duration_s <= 86400)),
        target_carbs_g_per_h REAL CHECK (target_carbs_g_per_h IS NULL OR (target_carbs_g_per_h >= 0 AND target_carbs_g_per_h <= 150)),
        items TEXT NOT NULL CHECK (json_valid(items) AND json_type(items) = 'array' AND json_array_length(items) <= 60),
        updated_at TEXT NOT NULL
    )"""


def _race_fuelling_plans(db: Any) -> None:
    """Schema v37: an empty table for the race fuelling plans (#4913); no
    stored row changes."""
    execute_ddl(db, _V37_RACE_FUELLING_PLANS_DDL)


# Frozen copy of the v38 gut tolerance table (#4925); the live DDL may change later.
_V38_SESSION_TOLERANCE_DDL: Final = """
    CREATE TABLE session_tolerance (
        garmin_activity_id TEXT PRIMARY KEY CHECK (length(garmin_activity_id) BETWEEN 1 AND 64),
        mark TEXT NOT NULL CHECK (mark IN ('good', 'mild', 'stopped')),
        symptoms TEXT NOT NULL CHECK (json_valid(symptoms) AND json_type(symptoms) = 'array' AND json_array_length(symptoms) <= 5),
        updated_at TEXT NOT NULL
    )"""


def _session_tolerance(db: Any) -> None:
    """Schema v38: an empty table for the gut tolerance of fuelled sessions
    (#4925); no stored row changes."""
    execute_ddl(db, _V38_SESSION_TOLERANCE_DDL)


# Frozen copy of the v39 diary day marks table (#4922); the live DDL may change later.
_V39_DIARY_DAY_MARKS_DDL: Final = """
    CREATE TABLE diary_day_marks (
        day TEXT PRIMARY KEY CHECK (day IS date(day)),
        mark TEXT NOT NULL CHECK (mark IN ('complete', 'exclude')),
        updated_at TEXT NOT NULL
    )"""


def _diary_day_marks(db: Any) -> None:
    """Schema v39: an empty table for the athlete's marks of diary days
    (#4922); no stored row changes."""
    execute_ddl(db, _V39_DIARY_DAY_MARKS_DDL)


# Frozen copy of the v40 draft meal column and its index (#4932); the live DDL
# may change later.
_V40_PLANNED_ENTRIES_DDL: Final = """
    ALTER TABLE nutrition_logs ADD COLUMN planned INTEGER NOT NULL DEFAULT 0 CHECK (planned IN (0, 1));
    CREATE INDEX idx_nutrition_logs_planned ON nutrition_logs(meal_date) WHERE planned = 1"""


def _planned_entries(db: Any) -> None:
    """Schema v40: the draft mark of a diary entry (#4932); every stored entry
    is eaten (0) and keeps every value."""
    execute_ddl(db, _V40_PLANNED_ENTRIES_DDL)


# Frozen copy of the v41 pot cook table and the pot link of a diary entry (#5000);
# the live DDL may change later.
_V41_POT_COOKS_DDL: Final = """
    CREATE TABLE pot_cooks (
        template_id TEXT PRIMARY KEY CHECK (length(template_id) BETWEEN 1 AND 64),
        cooked_on TEXT NOT NULL CHECK (cooked_on IS date(cooked_on)),
        cooked_weight_g REAL NOT NULL CHECK (typeof(cooked_weight_g) IN ('integer', 'real') AND cooked_weight_g > 0 AND cooked_weight_g <= 50000),
        updated_at TEXT NOT NULL
    );
    ALTER TABLE nutrition_logs ADD COLUMN template_id TEXT CHECK (template_id IS NULL OR length(template_id) BETWEEN 1 AND 64)"""


def _pot_cooks(db: Any) -> None:
    """Schema v41: an empty table for the cooks of saved pots and the pot link of
    a diary entry (#5000); every stored entry keeps every value, its link NULL."""
    execute_ddl(db, _V41_POT_COOKS_DDL)


# Frozen copy of the v42 saturated fat column of a product (#5045); the live DDL
# may change later.
_V42_SATURATED_FAT_DDL: Final = """
    ALTER TABLE nutrition_products ADD COLUMN saturated_fat_g REAL CHECK (saturated_fat_g IS NULL OR (typeof(saturated_fat_g) IN ('integer', 'real') AND saturated_fat_g >= 0))"""


def _saturated_fat(db: Any) -> None:
    """Schema v42: a product's saturated fat per basis (#5045); every stored
    product keeps every value, its saturated fat unknown (NULL)."""
    execute_ddl(db, _V42_SATURATED_FAT_DDL)


# Released shape -> (next shape, step).
UPGRADE_STEPS: Final[Mapping[str, tuple[str, Callable[[Any], None]]]] = {
    SHAPE_SCHEMA_V26: (SHAPE_SCHEMA_V27, _canonical_products),
    SHAPE_SCHEMA_V27: (SHAPE_SCHEMA_V28, _calendar_decisions),
    SHAPE_SCHEMA_V28: (SHAPE_SCHEMA_V29, _competition_location),
    SHAPE_SCHEMA_V29: (SHAPE_SCHEMA_V30, _session_curves),
    SHAPE_SCHEMA_V30: (SHAPE_SCHEMA_V31, _device_workout),
    SHAPE_SCHEMA_V31: (SHAPE_SCHEMA_V32, _session_fuelling),
    SHAPE_SCHEMA_V32: (SHAPE_SCHEMA_V33, _product_sizes),
    SHAPE_SCHEMA_V33: (SHAPE_SCHEMA_V34, _feedback_feel),
    SHAPE_SCHEMA_V34: (SHAPE_SCHEMA_V35, _retire_coach_conversations),
    SHAPE_SCHEMA_V35: (SHAPE_SCHEMA_V36, _retire_training),
    SHAPE_SCHEMA_V36: (SHAPE_SCHEMA_V37, _race_fuelling_plans),
    SHAPE_SCHEMA_V37: (SHAPE_SCHEMA_V38, _session_tolerance),
    SHAPE_SCHEMA_V38: (SHAPE_SCHEMA_V39, _diary_day_marks),
    SHAPE_SCHEMA_V39: (SHAPE_SCHEMA_V40, _planned_entries),
    SHAPE_SCHEMA_V40: (SHAPE_SCHEMA_V41, _pot_cooks),
    SHAPE_SCHEMA_V41: (SHAPE_CURRENT, _saturated_fat),
}
