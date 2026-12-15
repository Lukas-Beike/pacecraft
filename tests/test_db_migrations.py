"""Schema gate: the frozen baseline and released schemas reach the live one; all else stays put."""

import ast
import hashlib
import json
import sqlite3
import sys
import tempfile
import textwrap
import unittest
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

# The repository root, for running this file as a script with --write.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from support import temp_database

from backend.canonical.vocabulary import ProviderId
from backend.db import migrations, repositories, schema_history
from backend.db.bootstrap import initialize_application_database
from backend.db.migrations import OlderSchemaError, migrate_schema
from backend.db.repositories import FoodDatabaseEntryRepository, KeyValueRepository
from backend.db.schema import (
    CURRENT_SCHEMA_VERSION,
    SYNC_JOBS_BACKFILL_INDEX_DDL,
    configure_cipher,
    database_schema_is_current,
    database_schema_signature,
    execute_ddl,
    initialize_schema,
)
from backend.db.schema_history import (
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
    signature_digest,
)
from backend.errors import SchemaRefusedError
from backend.sync.state import settle_interrupted_sync_state

INTERVALS = ProviderId.INTERVALS.value
STAMP = "2026-10-16T08:00:00+00:00"
# Schema v26, release 2.0.5: the only baseline, kept as a frozen fixture.
OLDEST_SUPPORTED_VERSION = 26
BASELINE_FIXTURE = Path(__file__).with_name("fixtures") / "schema_v26.sql.txt"
# No released schema precedes the baseline, so the upgrade path runs on a
# stand-in: the live schema one index short, stored with the previous version.
PREVIOUS_SHAPE = "synthetic-previous"
PREVIOUS_VERSION = CURRENT_SCHEMA_VERSION - 1
SCHEMA_REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "schema-reference.md"
REFERENCE_BEGIN = "<!-- BEGIN GENERATED SCHEMA -->\n"
REFERENCE_END = "<!-- END GENERATED SCHEMA -->\n"


def schema_reference() -> str:
    """The current schema as ``docs/schema-reference.md`` carries it."""
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        initialize_schema(db)
        digest = signature_digest(database_schema_signature(db))
        rows = db.execute(
            "SELECT type, name, sql FROM sqlite_master "
            "WHERE sql IS NOT NULL AND name NOT GLOB 'sqlite_*' ORDER BY type, name"
        ).fetchall()
    lines = [
        f"Schema version: `{CURRENT_SCHEMA_VERSION}` (`PRAGMA user_version`).",
        "",
        f"Shape digest: `{digest}`.",
        "",
        (
            f"{sum(row['type'] == 'table' for row in rows)} tables and "
            f"{sum(row['type'] == 'index' for row in rows)} named indexes, in signature order."
        ),
    ]
    for row in rows:
        sql = textwrap.dedent("        " + row["sql"]).strip()
        lines += [
            "",
            f"### {row['type']} `{row['name']}`",
            "",
            "```sql",
            sql + ";",
            "```",
        ]
    return "\n".join(lines) + "\n"


def previous_shape_database(db) -> None:
    """Store the live schema without the backfill index as the previous version."""
    initialize_schema(db)
    db.execute("DROP INDEX idx_sync_jobs_backfill_end")
    db.execute(f"PRAGMA user_version = {PREVIOUS_VERSION}")
    db.commit()


def add_index_step(db) -> None:
    execute_ddl(db, SYNC_JOBS_BACKFILL_INDEX_DDL)


@contextmanager
def registered_previous_shape(
    db, step: Callable[..., None] = add_index_step
) -> Iterator[None]:
    """Make the stand-in shape of ``db`` the baseline, one step below the live schema."""
    digest = signature_digest(database_schema_signature(db))
    with (
        mock.patch.object(
            migrations, "OLDEST_SUPPORTED_SCHEMA_VERSION", PREVIOUS_VERSION
        ),
        mock.patch.dict(
            schema_history.RELEASED_SHAPE_DIGESTS, {PREVIOUS_SHAPE: digest}
        ),
        mock.patch.dict(
            schema_history.ACCEPTED_SHAPES_BY_VERSION,
            {PREVIOUS_VERSION: frozenset({PREVIOUS_SHAPE})},
        ),
        mock.patch.dict(
            migrations.UPGRADE_STEPS, {PREVIOUS_SHAPE: (SHAPE_CURRENT, step)}
        ),
    ):
        yield


EAN_OWN, EAN_OTHER = "4006381333931", "4000000000017"
YAZIO_ID = "yazio:0f0f0f0f-0000-4000-8000-000000000001"
OWN_FOOD_ID = "off:4000000000024"
NUTRIENTS = ("kcal", "carbs_g", "protein_g", "fat_g", "sugar_g", "fiber_g", "salt_g")


# SHA-256 of the baseline's product rows after the v26 to v27 step (#2364).
V27_PRODUCT_ROWS_DIGEST = (
    "f7d7c73f042c17cebc01b0486195189428de376ecd1911b9339533965a2c7595"
)


def mirror_food(food_id: str, unit: str | None, **per_100: float | None) -> dict:
    return {
        "id": food_id,
        "name": "Riegel " + food_id,
        "brands": "Marke",
        "source": "Open Food Facts",
        "source_url": "https://example.test/" + food_id,
        "license": "ODbL",
        "basis_amount": 100,
        "basis_unit": unit,
        "per_100": per_100,
        "quality": "community_label_data",
    }


# Mirrored foods of the baseline: (food, barcode column, fetched_at).
BASELINE_MIRROR = (
    # Newest food with the own product's EAN: fills its empty fields first.
    (
        mirror_food(f"off:{EAN_OWN}", "g", **dict.fromkeys(NUTRIENTS, 1.0)),
        EAN_OWN,
        "2026-10-03",
    ),
    # Older food with the same EAN from Yazio: takes only what is still empty.
    (mirror_food(YAZIO_ID, "g", fiber_g=7.0), EAN_OWN, "2026-10-02"),
    # Unknown unit and a payload from before sugar, fibre and salt were read.
    (
        mirror_food(
            f"off:{EAN_OTHER}", None, kcal=80.0, carbs_g=None, protein_g=2.0, fat_g=1.0
        ),
        EAN_OTHER,
        "2026-10-01",
    ),
    # A food without brand and source page keeps both absent.
    (
        {
            **{
                key: value
                for key, value in mirror_food(
                    YAZIO_ID.replace("1", "2"), "ml", **dict.fromkeys(NUTRIENTS)
                ).items()
                if key != "source_url"
            },
            "brands": None,
        },
        "",
        "2026-10-01",
    ),
    # An own product already holds this food's id: it wins and keeps its row.
    (mirror_food(OWN_FOOD_ID, "g", kcal=99.0), OWN_FOOD_ID[4:], "2026-10-01"),
)


def add_baseline_nutrition_rows(db) -> None:
    """An own product with gaps and mirrored foods of the v26 baseline."""
    db.execute(
        "INSERT INTO nutrition_products(id, barcode, name, brand, basis_amount, "
        "basis_unit, kcal, fat_g, source, created_at, updated_at, favorite) "
        "VALUES ('prod-own', ?, 'Mein Riegel', '', 100, 'g', 500, 30, "
        "'packaging_label', ?, ?, 1)",
        (EAN_OWN, STAMP, STAMP),
    )
    db.execute(
        "INSERT INTO nutrition_products(id, name, basis_amount, basis_unit, source, "
        "created_at, updated_at) VALUES (?, 'Eigenes', 100, 'g', 'manual', ?, ?)",
        (OWN_FOOD_ID, STAMP, STAMP),
    )
    db.executemany(
        "INSERT INTO food_database_entries(food_id, barcode, name, brand, payload, "
        "fetched_at, updated_at) VALUES (?, ?, ?, 'Marke', ?, ?, ?)",
        [
            (food["id"], barcode, food["name"], json.dumps(food), fetched, fetched)
            for food, barcode, fetched in BASELINE_MIRROR
        ],
    )


# Diary rows of the baseline: every meal type, an unknown time, the uncertain
# flag in the basis, unknown macros and a composite basis (#3234).
BASELINE_DIARY = (
    ('log-1', '{}', '2026-10-15', '2026-10-15T07:30:00', 'breakfast',
     'Haferflocken', 450, 70.0, 15.0, 9.0, 1),
    ('log-2', '{"uncertain": true}', '2026-10-15', '2026-10-15T12:00:00', 'lunch',
     'Restaurant', 900, None, None, None, 0),
    ('log-3', '{"kind": "composite", "components": []}', '2026-10-15',
     '2026-10-15T19:10:00', 'dinner', 'Nudeln', 700, 110.0, 25.0, 12.0, 1),
    ('log-4', '{}', '2026-10-16', '2026-10-16T10:00:00', 'snack', 'Gel', 100,
     25.0, 0.0, 0.0, 1),
)  # fmt: skip


def add_baseline_diary_rows(db) -> None:
    db.executemany(
        "INSERT INTO nutrition_logs(id, nutrition_basis, meal_date, logged_at, "
        "meal_type, description, kcal, carbs_g, protein_g, fat_g, "
        "logged_time_known, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(*row, STAMP, STAMP) for row in BASELINE_DIARY],
    )
    # A day already sent to Intervals.icu: the rebuild must not mark it pending.
    db.execute(
        "INSERT INTO nutrition_sync_dates(meal_date, revision, sync_state, "
        "updated_at) VALUES ('2026-10-15', 3, 'synced', ?)",
        (STAMP,),
    )


def add_baseline_activity_rows(db) -> None:
    """A session with its record, a stream set and a lap set with one lap."""
    db.execute(
        "INSERT INTO activity_sessions(activity_id, primary_provider, "
        "primary_provider_activity_id, state, started_at, created_at, updated_at) "
        "VALUES ('act_1', 'garmin', 'g1', 'active', ?, ?, ?)",
        (STAMP, STAMP, STAMP),
    )
    db.execute(
        "INSERT INTO activity_records(provider, provider_activity_id, activity_id, "
        "mapper_version, source_kind, recorded_by, sport, environment, started_at, "
        "load_model, fetched_at, created_at, updated_at) VALUES ('garmin', 'g1', "
        "'act_1', 9, 'provider_reported', 'garmin', 'run', 'outdoor', ?, 'garmin_training_load', ?, ?, ?)",
        (STAMP, STAMP, STAMP, STAMP),
    )
    db.executemany(
        "INSERT INTO activity_detail_sets(provider, provider_activity_id, "
        "detail_kind, mapper_version, origin, source_kind, recorded_by, resolution, "
        "lap_source, content_sha256, fetched_at, created_at, updated_at) VALUES "
        "('garmin', 'g1', ?, 9, 'fetch', 'provider_reported', 'garmin', ?, ?, ?, ?, ?, ?)",
        [
            ("streams", "full", None, "a" * 64, STAMP, STAMP, STAMP),
            ("laps", None, "device_laps", "b" * 64, STAMP, STAMP, STAMP),
        ],
    )
    db.execute(
        "INSERT INTO activity_laps(provider, provider_activity_id, lap_index, kind, "
        "start_offset_s, end_offset_s, avg_hr) VALUES ('garmin', 'g1', 0, 'lap', 0, 600, 150)"
    )


def populated_baseline_database(db) -> None:
    db.executescript(BASELINE_FIXTURE.read_text(encoding="utf-8"))
    db.execute(
        "INSERT INTO messages(role, content, created_at) VALUES ('user', 'Hallo', ?)",
        (STAMP,),
    )
    add_baseline_nutrition_rows(db)
    add_baseline_diary_rows(db)
    add_baseline_activity_rows(db)
    db.commit()


def assert_device_workout_columns_empty(case, db) -> None:
    """Every lap and detail set that existed before schema v31 holds no watch data."""
    case.assertEqual(
        [
            tuple(row)
            for row in db.execute(
                "SELECT avg_hr, workout_step_index, lap_trigger, "
                "avg_respiration_rate_brpm, max_respiration_rate_brpm, "
                "avg_grade_adjusted_speed_mps FROM activity_laps"
            )
        ],
        [(150.0, None, None, None, None, None)],
    )
    case.assertEqual(
        [
            tuple(row)
            for row in db.execute(
                "SELECT detail_kind, workout_steps, device_zones "
                "FROM activity_detail_sets ORDER BY detail_kind"
            )
        ],
        [("laps", None, None), ("streams", None, None)],
    )


# Schema v27 (since 2.1.2) has no fixture of its own: the baseline
# after its product step is that shape, here with calendar events of a feed.
V27_CALENDAR_EVENTS = (
    ("event-1", "team@example.test", "Teammeeting", "2026-10-19T09:00:00", 0, 0),
    ("event-2", "team@example.test", "Teammeeting", "2026-10-26T09:00:00", 0, 0),
    ("event-3", "trip@example.test", "Dienstreise", "2026-10-21T00:00:00", 1, 1),
)


def populated_v27_database(db) -> None:
    populated_baseline_database(db)
    migrations._canonical_products(db)
    db.execute("PRAGMA user_version = 27")
    db.executemany(
        "INSERT INTO external_calendar_events(id, uid, name, event_date, start_local, "
        "end_local, duration_minutes, all_day, training_relevant, no_training, "
        "updated_at) VALUES (?, ?, ?, substr(?, 1, 10), ?, ?, 60, ?, 1, ?, ?)",
        [
            (event_id, uid, name, start, start, start, all_day, blocked, STAMP)
            for event_id, uid, name, start, all_day, blocked in V27_CALENDAR_EVENTS
        ],
    )
    db.commit()


# Schema v28 (since 2.1.10) has no fixture of its own either: v27
# after its decision step, here with a decision and a saved competition.
V28_COMPETITION = (
    "race-1",
    "Stadtlauf",
    "2026-11-28",
    "run",
    "A",
    "21100",
    "1:45:00",
    "km 0-8 flach\nkm 8-11 +4 %",
    "",
    STAMP,
    STAMP,
)


def populated_v28_database(db) -> None:
    populated_v27_database(db)
    migrations._calendar_decisions(db)
    db.execute("PRAGMA user_version = 28")
    db.execute(
        "INSERT INTO external_calendar_decisions VALUES (?, '', 'block', ?)",
        ("trip@example.test", STAMP),
    )
    db.execute(
        "INSERT INTO competitions(id, name, event_date, sport, priority, distance, "
        "target, course_profile, notes, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        V28_COMPETITION,
    )
    db.commit()


# Schema v29, release 2.1.17, has no fixture of its own either: v28 after its
# location step, with the competition's place filled in.
def populated_v29_database(db) -> None:
    populated_v28_database(db)
    migrations._competition_location(db)
    db.execute("PRAGMA user_version = 29")
    db.execute("UPDATE competitions SET location = 'Berlin' WHERE id = 'race-1'")
    db.commit()


# Schema v30, from release 2.1.20, has no fixture of its own either: v29 after its
# curve step, with the stored curve of the session.
def populated_v30_database(db) -> None:
    populated_v29_database(db)
    migrations._session_curves(db)
    db.execute("PRAGMA user_version = 30")
    db.execute(
        "INSERT INTO session_curves VALUES ('act_1', ?, '{}', ?, ?, ?)",
        ("f" * 64, STAMP, STAMP, STAMP),
    )
    db.commit()


# Schema v31, from release 2.1.22, has no fixture of its own either: v30 after
# its watch workout step, with the diary rows of the baseline.
def populated_v31_database(db) -> None:
    populated_v30_database(db)
    migrations._device_workout(db)
    db.execute("PRAGMA user_version = 31")
    db.commit()


# Schema v32, since release 2.1.28, has no fixture of its own either: v31 after
# its diary step, with a drink in a session slot next to the baseline's products.
def populated_v32_database(db) -> None:
    populated_v31_database(db)
    migrations._session_fuelling(db)
    db.execute("PRAGMA user_version = 32")
    db.execute(
        "INSERT INTO nutrition_logs(id, meal_date, logged_at, meal_type, "
        "description, kcal, volume_ml, session_id, created_at, updated_at) VALUES "
        "('drink', '2026-10-16', '2026-10-16T09:00:00', 'during_session', 'Iso', "
        "120, 500, 'act_1', ?, ?)",
        (STAMP, STAMP),
    )
    db.commit()


# Schema v33, since release 2.1.51, has no fixture of its own either: v32
# after its product size step, with two session notes, one rated and marked.
def populated_v33_database(db) -> None:
    populated_v32_database(db)
    migrations._product_sizes(db)
    db.execute("PRAGMA user_version = 33")
    db.executemany(
        "INSERT INTO activity_feedback(activity_id, activity_name, activity_date, "
        "notes, session_rpe, deviation_reason, created_at, updated_at, provider, "
        "purpose) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            ("act_1", "Lauf", "2026-10-16", "Schwere Beine", 6, "", STAMP, STAMP,
             "garmin", "training"),
            ("act_2", "Rad", "2026-10-17", "", None, "", STAMP, STAMP, None, None),
        ],
    )  # fmt: skip
    db.commit()


def feedback_feel(db) -> list[tuple]:
    return [
        tuple(row)
        for row in db.execute(
            "SELECT activity_id, session_rpe, notes, purpose, feel "
            "FROM activity_feedback ORDER BY activity_id"
        )
    ]


def product_sizes(db) -> list[tuple]:
    return [
        tuple(row)
        for row in db.execute(
            "SELECT id, portion_amount, portion_unit, package_amount, package_unit "
            "FROM nutrition_products ORDER BY id"
        )
    ]


# The retired in-app Coach's state (#4404, BR-R1), named as the deletion list of
# 2026-12-07 names it; schema v35 deletes these and keeps everything else.
RETIRED_TABLES = ("messages", "coach_action_proposals")
RETIRED_KV_KEYS = (
    "openai_conversation_id", "chat_generation", "last_chat_reset_at",
    "coach_pending_request", "last_coach_ai_provider", "morning_checkin_date",
    "morning_checkin_status", "openai_status", "anthropic_status", "openai_usage",
    "anthropic_usage", "openai_rate_limits", "claude_models",
    "selected_model_openai", "selected_model_planning", "selected_model_nutrition",
    "selected_thinking_level", "selected_thinking_level_planning",
    "selected_thinking_level_nutrition", "selected_service_tier",
    "coach_automatic_turns", "coach_automatic_sessions",
    "coach_automatic_turn_counts", "morning_checkin_running",
    "morning_checkin_attempted", "morning_checkin_attempted_at",
    "morning_checkin_error", "morning_checkin_attempt_count", "selected_model",
    "selected_ai_provider",
)  # fmt: skip
# Neighbours that stay: exact key names only, never a prefix (#4404).
KEPT_KV = {
    "profile": '{"coaching_style":"direkt","name":"Läuferin"}',
    "mcp_credentials": '{"c1":{"scope":"full"}}',
    "coach_plan_constraints:x": '{"max_hours":8}',
    "push_preferences": '{"coach_answer":true,"new_unit":true}',
    "push_counts": '{"coach_answer":3}',
    "morning_checkin_dates": '["2026-10-16"]',
    "selected_model_openai_note": "behalten",
}
CHANGE_ID = "11111111-1111-4111-8111-111111111111"
IN_APP_SUMMARY = {"labels": ["Profil geändert"], "undoable": True, "undone_at": None}
IN_APP_CHANGE = {
    "id": CHANGE_ID,
    "after_hash": "a" * 64,
    "entity_type": "profile",
    "action": "update",
    "detail": {"fields": ["coaching_style"]},
}
IN_APP_RECEIPT = {
    "status": "completed",
    "model": "gpt-x",
    "message": {"role": "assistant", "content": "Die ganze Antwort des Coaches"},
    "usage": {"input_tokens": 1200, "output_tokens": 300},
    "openai_response_id": "resp_1",
    "response_input": [{"role": "user", "content": "Bitte ändern"}],
    "previous_response_id": "resp_0",
    "pending_tool_outputs": [],
    "change_summary": IN_APP_SUMMARY,
    "command_receipts": [
        {
            "tool": "update_profile",
            "changes": [IN_APP_CHANGE],
            "record_ids": ["profile"],
            "request": {"summary": "Stil ändern", "constraints": ["kurz"]},
            "diagnostic_error": None,
            "result": {
                "ok": True,
                "status": "applied",
                "message": "Gespeichert",
                "refreshed_athlete_context": {"profile": {"name": "Läuferin"}},
            },
        },
        {"tool": "read_profile", "result": "Profiltext", "question": "Wirklich?"},
        "kein Schritt",
    ],
}
# The allowlist: the status and change summary, and per step its tool, changes,
# record ids, snapshot and the result's ok and status (BR-R1).
IN_APP_KEPT = {
    "status": "completed",
    "change_summary": IN_APP_SUMMARY,
    "command_receipts": [
        {
            "tool": "update_profile",
            "changes": [IN_APP_CHANGE],
            "record_ids": ["profile"],
            "result": {"ok": True, "status": "applied"},
        },
        {"tool": "read_profile"},
    ],
}
MCP_RECEIPT = {
    "status": "completed",
    "message": "Über MCP",
    "usage": {"calls": 2},
    "change_summary": IN_APP_SUMMARY,
    "command_receipts": [
        {"tool": "save_checkin", "changes": [], "result": {"ok": True, "x": 1}}
    ],
}
# One JSON list for every external call: only the model calls go (#4404).
CAPTURES = [
    {"timestamp": STAMP, "event": "external_http_request",
     "details": {"service": "openai", "request": {"input": "Hallo"}}},
    {"timestamp": STAMP, "event": "external_http_request",
     "details": {"service": "garmin", "path": "/Größe"}},
    {"timestamp": STAMP, "event": "anthropic_request_failed", "details": {}},
    {"timestamp": STAMP, "event": "external_http_request",
     "details": {"service": "anthropic-check"}},
    {"timestamp": STAMP, "event": "sync_started"},
    {"timestamp": STAMP, "event": "openai_status", "details": {"service": "intervals"}},
    {"timestamp": STAMP, "event": "external_http_request",
     "details": {"service": "openai-check"}},
    {"timestamp": STAMP, "event": "external_http_request",
     "details": {"service": "intervals"}},
    {"timestamp": STAMP, "event": "external_http_request",
     "details": {"service": "anthropic"}},
]  # fmt: skip
KEPT_CAPTURES = [CAPTURES[1], CAPTURES[4], CAPTURES[7]]


def capture_text(entries: list) -> str:
    """As the diagnostic capture writes its list (``observability``)."""
    return json.dumps(entries, ensure_ascii=False, separators=(",", ":"))


def snapshot_text(value: dict) -> str:
    """As the MCP snapshot store writes a turn's entries (``mcp_snapshots._text``)."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )


def mcp_snapshot(in_app_conversation: str | None) -> dict:
    """An MCP undo copy holding an in-app and an MCP plan draft."""
    return {
        "calls": [
            {
                "rows": {
                    "coach_plan_artifacts": {
                        "draft-app": {
                            "before": {
                                "id": "draft-app",
                                "conversation_id": in_app_conversation,
                                "status": "draft",
                                "payload": '{"plan_name":"Basis"}',
                            },
                            "after": "b" * 64,
                        },
                        "draft-mcp": {
                            "before": {"id": "draft-mcp", "conversation_id": "mcp:c1"},
                            "after": "c" * 64,
                        },
                    },
                    "planned_units": {"u1": {"before": None, "after": "d" * 64}},
                }
            }
        ]
    }


def add_coach_conversation_rows(db) -> None:
    """The retired in-app Coach's data next to MCP rows and kept neighbours."""
    db.executemany(
        "INSERT INTO messages(role, content, attachments, client_turn_id, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        [
            ("user", "Bitte ändern", '[{"name":"foto.jpg","data":"AAAA"}]',
             "turn-app", STAMP),
            ("assistant", "Erledigt", "[]", "turn-app", STAMP),
        ],
    )  # fmt: skip
    db.execute(
        "INSERT INTO coach_action_proposals(id, session_csrf_hash, action_type, "
        "target_system, object_ids, diff, payload, payload_hash, status, "
        "expires_at, created_at) VALUES ('card-1', 's', 'undo_change', 'local', "
        "'[]', '[]', '{}', 'h', 'preview', 1.0, ?)",
        (STAMP,),
    )
    credentials = {
        "openai_api_key": "fake-openai",
        "openai_base_url": "https://llm.example.test",
        "anthropic_api_key": "fake-anthropic",
        "anthropic_base_url": "https://claude.example.test",
        "garmin_email": "athlete@example.test",
        "intervals_api_key": "fake-intervals",
        "wahoo_client_id": "fake-wahoo",
    }
    db.executemany(
        "INSERT INTO kv(key, value, updated_at) VALUES (?, ?, ?)",
        [
            *((key, '"retired"', STAMP) for key in RETIRED_KV_KEYS),
            *((key, value, STAMP) for key, value in KEPT_KV.items()),
            # As ``provider_credentials`` writes it.
            ("provider_credentials",
             json.dumps(credentials, separators=(",", ":"), sort_keys=True), STAMP),
            ("diagnostic_capture_entries", capture_text(CAPTURES), STAMP),
            ("mcp_snapshot:mcp:c1:turn-1",
             snapshot_text(mcp_snapshot("conv_openai_1")), STAMP),
            ("mcp_snapshot:mcp:c1:turn-2", snapshot_text(mcp_snapshot(None)), STAMP),
        ],
    )  # fmt: skip
    db.executemany(
        "INSERT INTO coach_plan_artifacts(id, conversation_id, client_turn_id, "
        "base_revision, status, payload, created_at, updated_at) "
        'VALUES (?, ?, ?, 0, ?, \'{"plan_name":"Basis"}\', ?, ?)',
        [
            ("draft-app", "conv_openai_1", "turn-app", "draft", STAMP, STAMP),
            ("draft-mcp", "mcp:c1", "mcp:c1:turn-1", "draft", STAMP, STAMP),
            ("done-app", None, "turn-old", "committed", STAMP, STAMP),
        ],
    )
    db.executemany(
        "INSERT INTO coach_commands(id, client_turn_id, conversation_id, intent, "
        "target_system, status, receipt, created_at, updated_at) "
        "VALUES (?, ?, ?, '{\"operation\":\"x\"}', 'local', 'completed', ?, ?, ?)",
        [
            ("cmd-app", "turn-app", "conv_openai_1",
             json.dumps(IN_APP_RECEIPT, ensure_ascii=False, separators=(",", ":")),
             STAMP, STAMP),
            # A pure chat turn: it keeps its row with its status only.
            ("cmd-chat", "auto:morning:2026-10-16", "conv_openai_1",
             '{"status":"completed","message":{"content":"Guten Morgen"}}',
             STAMP, STAMP),
            ("cmd-broken", "turn-broken", None, "kein JSON", STAMP, STAMP),
            ("cmd-empty", "turn-empty", "conv_2", None, STAMP, STAMP),
            ("cmd-mcp", "mcp:c1:turn-1", "mcp:c1",
             json.dumps(MCP_RECEIPT, ensure_ascii=True), STAMP, STAMP),
        ],
    )  # fmt: skip


# Schema v34, since release 2.2.28, has no fixture of its own either: v33 after
# its feel step, with the in-app Coach's conversations of #4404.
def populated_v34_database(db) -> None:
    populated_v33_database(db)
    migrations._feedback_feel(db)
    db.execute("PRAGMA user_version = 34")
    add_coach_conversation_rows(db)
    db.commit()


def assert_coach_conversations_retired(case, db, before: dict) -> None:
    """After v35: the retired data is gone; every kept key/value entry, Coach
    command and plan draft keeps its values, but the rewritten ones.

    ``before`` holds the user tables' rows before the upgrade (``table_rows``);
    ``db`` may return positional rows or the app's dicts.
    """

    def rows(sql: str) -> list[tuple]:
        return [
            tuple(row.values() if isinstance(row, dict) else row)
            for row in db.execute(sql)
        ]

    tables = {
        row[0] for row in rows("SELECT name FROM sqlite_master WHERE type='table'")
    }
    case.assertFalse(tables & set(RETIRED_TABLES))
    kv = dict(rows("SELECT key, value FROM kv"))
    old_kv = {row[0]: row[1] for row in before["kv"]}
    case.assertFalse(set(kv) & set(RETIRED_KV_KEYS))
    for key, value in KEPT_KV.items():
        case.assertEqual(kv[key], value)
    case.assertEqual(
        kv["provider_credentials"],
        '{"garmin_email":"athlete@example.test","intervals_api_key":"fake-intervals",'
        '"wahoo_client_id":"fake-wahoo"}',
    )
    case.assertEqual(kv["diagnostic_capture_entries"], capture_text(KEPT_CAPTURES))
    # An MCP undo copy keeps even an in-app conversation id: its receipt holds its hash.
    case.assertEqual(
        kv["mcp_snapshot:mcp:c1:turn-1"], snapshot_text(mcp_snapshot("conv_openai_1"))
    )
    changed = {"provider_credentials", "diagnostic_capture_entries"}
    case.assertEqual(
        {key: value for key, value in kv.items() if key not in changed},
        {
            key: value
            for key, value in old_kv.items()
            if key not in changed and key not in RETIRED_KV_KEYS
        },
    )
    # Every updated_at stays as it was.
    case.assertLessEqual(
        set(rows("SELECT key, updated_at FROM kv")),
        {(row[0], row[2]) for row in before["kv"]},
    )
    names = [row[1] for row in rows("PRAGMA table_info(coach_commands)")]
    commands = {
        row[0]: dict(zip(names, row, strict=True))
        for row in rows("SELECT * FROM coach_commands")
    }
    case.assertEqual(json.loads(commands["cmd-app"]["receipt"]), IN_APP_KEPT)
    case.assertEqual(
        {key: (row["receipt"], row["conversation_id"]) for key, row in commands.items()
         if key != "cmd-app" and key != "cmd-mcp"},
        {
            "cmd-chat": ('{"status":"completed"}', None),
            "cmd-broken": ("{}", None),
            "cmd-empty": (None, None),
        },
    )  # fmt: skip
    case.assertIsNone(commands["cmd-app"]["conversation_id"])
    old_commands = {row[0]: row for row in before["coach_commands"]}
    # An MCP turn stays byte-identical, every column.
    case.assertEqual(tuple(commands["cmd-mcp"].values()), old_commands["cmd-mcp"])
    # Every row stays; only the receipt and the conversation id change.
    case.assertEqual(set(commands), set(old_commands))
    for key, row in commands.items():
        old = dict(zip(names, old_commands[key], strict=True))
        case.assertEqual(
            {name: value for name, value in row.items()
             if name not in {"receipt", "conversation_id"}},
            {name: value for name, value in old.items()
             if name not in {"receipt", "conversation_id"}},
        )  # fmt: skip
    case.assertEqual(
        rows("SELECT * FROM coach_plan_artifacts ORDER BY id"),
        sorted(
            (row[0], None, *row[2:]) if row[0] == "draft-app" else tuple(row)
            for row in before["coach_plan_artifacts"]
        ),
    )


def is_released_v35(db) -> bool:
    return released_shape(database_schema_signature(db)) == SHAPE_SCHEMA_V35


def upgrade_to_v35(case, db) -> None:
    """Run the released chain only up to schema v35, as release 2.3.0 did.

    The tests of the steps before v36 check their rows in tables v36 drops.
    """
    with (
        mock.patch.dict(
            migrations.UPGRADE_STEPS,
            {SHAPE_SCHEMA_V34: (SHAPE_CURRENT, migrations._retire_coach_conversations)},
        ),
        mock.patch.object(migrations, "CURRENT_SCHEMA_VERSION", 35),
        mock.patch.object(migrations, "database_schema_is_current", is_released_v35),
    ):
        migrate_schema(db)
    db.commit()
    case.assertTrue(is_released_v35(db))
    case.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 35)


# Schema v36 (#4866, athlete 2026-12-09): the training tables go, named here
# as the issue's plan names them; every other table stays.
V36_DROPPED_TABLES = (
    "workout_library", "planned_units", "planning_state", "training_plans",
    "plan_adjustments", "competitions", "competition_sync_tombstones",
    "public_event_sources", "public_event_candidates", "external_calendar_events",
    "external_calendar_decisions", "athlete_checkins", "activity_feedback",
    "activity_detail_sets", "activity_stream_channels", "activity_laps",
    "activity_zone_times", "activity_strength_sets", "activity_detail_analysis",
    "session_curves", "zone_configurations", "power_curve_points",
    "power_curve_fetches", "gear_items", "gear_activity_links",
    "coach_plan_artifacts", "activity_sessions", "activity_records",
    "sleep_periods", "categorical_observations",
)  # fmt: skip
V36_TABLES = (
    "change_history", "coach_commands", "garmin_activities", "kv",
    "nutrition_logs", "nutrition_products", "nutrition_sync_dates",
    "nutrition_templates", "observations", "provider_records",
    "provider_refresh_history", "provider_sync_cursors", "remote_links",
    "sessions", "snapshots", "sync_job_items", "sync_jobs",
)  # fmt: skip
# Kept tables whose rows v36 does not touch (coach_commands is rebuilt with
# every row and value).
V36_UNCHANGED_TABLES = (
    "change_history", "coach_commands", "nutrition_products",
    "nutrition_sync_dates", "nutrition_templates", "provider_refresh_history",
    "provider_sync_cursors", "sessions", "snapshots", "sync_job_items", "sync_jobs",
)  # fmt: skip
# Key/value state that stays next to the deleted keys: no prefix match.
V36_KEPT_KV = {
    "garmin_full_resync_running": "0",
    "sync_garmin_last_success_at": STAMP,
    "garmin_sync_days": "30",
    "garmin_capability_body_push": '{"ok":true}',
    "garmin_capability_daily_stats": '{"ok":true}',
    "garmin_capability_wellness_backfill_weight": '{"ok":true}',
    "wahoo_weight_push": '{"state":"synced"}',
    "equipment_overview": "behalten",
    "metric_export_baseline:garmin:x": "behalten",
    "nutrition_day_note": "behalten",
}
# Pauses of the retired Garmin sources, deleted by their prefix.
V36_RETIRED_CAPABILITY_KEYS = (
    "garmin_capability_sleep",
    "garmin_capability_body_battery",
    "garmin_capability_wellness_backfill_hrv",
)
# The Garmin state blob before and after v36: the bookkeeping of the retired
# reads goes, the rest keeps its value.
V36_GARMIN_STATE = {
    "errors": [],
    "morning_body_battery": {"status": "ready"},
    "provider_sync": {
        "pagination": {"daily_stats": {"complete": True}},
        "daily_metrics_on": "2026-10-16",
        "weight_window": {"start": "2026-10-01", "end": "2026-10-16"},
        "sdk_read_on": "2026-10-16",
        "daily_metrics_retry": "2026-10-16T08:00:00+00:00",
        "daily_families": {"hrv": True},
        "device_synced_at": STAMP,
        "weight_refetch": {"state": "finished"},
    },
    # The activities' coverage goes with their table: the first refresh reads
    # the initial window, not a seven-day catch-up.
    "source_freshness": {
        "activities": {"synced_start": "2026-07-19", "synced_end": "2026-10-16"},
        "daily_stats": {"synced_start": "2026-07-19", "synced_end": "2026-10-16"},
    },
}
V36_KEPT_GARMIN_STATE = (
    '{"errors":[],"provider_sync":{"daily_metrics_on":"2026-10-16",'
    '"pagination":{"daily_stats":{"complete":true}},'
    '"weight_window":{"end":"2026-10-16","start":"2026-10-01"}},'
    '"source_freshness":{"daily_stats":{"synced_end":"2026-10-16",'
    '"synced_start":"2026-07-19"}}}'
)
# MCP undo copies: one naming only kept tables stays, as does one that cannot
# be read; those naming a retired table (``mcp_snapshot``) go.
V36_KEPT_MCP_SNAPSHOTS = {
    "mcp_snapshot:mcp:c1:turn-3": (
        '{"calls":[{"rows":{"nutrition_logs":{"m1":{"after":"'
        + "f" * 64
        + '","before":null}}}}]}'
    ),
    "mcp_snapshot:mcp:c1:turn-4": "not-json",
}
V36_PROFILE = {
    "name": "Läuferin",
    "goals": "Gewicht halten",
    "sports": "Cycling",
    "training_background": "10 Jahre",
    "typical_weekly_volume": "8 h",
    "availability": "Mo-Fr",
    "constraints": "",
    "equipment": "Rad",
    "training_preferences": "",
    "training_preferences_running": "",
    "training_preferences_cycling": "",
    "training_preferences_swimming": "",
    "training_preferences_strength": "",
    "training_preferences_mobility": "",
    "training_model": "pyramidal",
    "performance_notes": "",
    "weight_kg": "70",
    "body_fat_pct": "15",
    "height_cm": "175",
    "sex": "female",
    "birth_year": "1990",
    "coaching_style": "direkt",
    "timezone": "Europe/Berlin",
    "weather_location": "Berlin",
    "sleep_target_hours": "8",
    "planned_bedtime": "22:30",
    "fueling_tolerance": "60 g/h",
    "energy_goal": "hold",
    "energy_goal_kcal": "",
    "learned_everyday_checked": "",
    "first_threshold_hr": "145",
    "first_threshold_origin": "measured",
    "first_threshold_pct": "80",
    "preferred_source_thresholds": "",
    "preferred_source_body": "garmin",
    "preferred_source_hrv": "",
    "preferred_source_resting_hr": "",
    "preferred_source_sleep": "",
}
# The stored profile after v36, as the profile save writes it.
V36_KEPT_PROFILE = (
    '{"name": "Läuferin", "goals": "Gewicht halten", "weight_kg": "70", '
    '"body_fat_pct": "15", "height_cm": "175", "sex": "female", '
    '"birth_year": "1990", "coaching_style": "direkt", "timezone": "Europe/Berlin", '
    '"sleep_target_hours": "8", "energy_goal": "hold", "energy_goal_kcal": "", '
    '"learned_everyday_checked": "", "preferred_source_body": "garmin"}'
)
V36_PROVIDER_RECORDS = (
    # provider, kind, id, kept
    ("garmin", "health", "daily_stats/2026-10-16", True),
    ("garmin", "health", "weight/2026-10-16", True),
    ("garmin", "health", "weigh_ins", True),
    ("garmin", "health", "sleep/2026-10-16", False),
    ("garmin", "health", "hrv/2026-10-16", False),
    ("garmin", "health", "heart_rate_zones/2026-10-16", False),
    ("garmin", "health", "gear", False),
    ("garmin", "activity", "g1", False),
    ("garmin", "activity_sdk_parts", "g1", False),
    ("garmin", "activity_workouts", "g1", False),
    ("wahoo", "activity", "w1", False),
    ("wahoo", "power_zones", "w1", False),
    ("wahoo", "user", "u1", False),
    ("intervals", "activity", "i1", False),
)
V36_REMOTE_LINKS = (
    ("body_composition", "2026-10-16", "garmin", True),
    ("body_composition", "2026-10-16", "wahoo", True),
    ("library_workout", "lib-1", "intervals", False),
    ("planned_unit", "unit-1", "garmin", False),
    ("competition", "race-1", "intervals", False),
    ("observation", "1", "intervals", False),
    ("nutrition_entry", "meal-1", "garmin", False),
    ("lifestyle_illness", "2026-10-16", "garmin", False),
    ("sleep_schedule", "sleep", "garmin", False),
)
V36_OBSERVATIONS = (
    ("weight", "kg", True),
    ("body_fat", "%", True),
    ("skinfold_chest", "mm", True),
    ("steps", "count", True),
    ("daily_energy_total", "kcal", True),
    ("stress", "score", True),
    ("hydration_intake", "ml", True),
    ("daytime_spo2", "%", True),
    ("hrv_rmssd", "ms", False),
    ("sleep_duration", "s", False),
    ("resting_hr", "bpm", False),
    ("body_battery", "score", False),
    ("ftp", "W", False),
    ("threshold_hr", "bpm", False),
    ("first_threshold_hr", "bpm", False),
    ("vo2max", "ml/kg/min", False),
    ("session_load", "load", False),
    ("acute_load", "load", False),
    ("race_prediction_10k", "s", False),
    ("activity_weather_temperature", "C", False),
)


def add_v35_training_rows(db) -> None:
    """A row in every table v36 drops that has none yet, and a receipt that
    references a plan draft."""
    for kind, column in (
        ("heart_rate_zones", "zone_boundary_source"),
        ("strength_sets", "set_source"),
    ):
        db.execute(
            "INSERT INTO activity_detail_sets(provider, provider_activity_id, "
            f"detail_kind, mapper_version, origin, source_kind, recorded_by, {column}, "
            "content_sha256, fetched_at, created_at, updated_at) VALUES ('garmin', "
            "'g1', ?, 9, 'fetch', 'provider_reported', 'garmin', 'device', ?, ?, ?, ?)",
            (kind, "c" * 64, STAMP, STAMP, STAMP),
        )
    rows = {
        "activity_stream_channels(provider, provider_activity_id, channel, "
        "point_count, valid_count, data)": ("garmin", "g1", "heart_rate", 1, 1, b"\x00"),
        "activity_zone_times(provider, provider_activity_id, detail_kind, "
        "zone_index, seconds)": ("garmin", "g1", "heart_rate_zones", 4, 600.0),
        "activity_strength_sets(provider, provider_activity_id, set_index, "
        "set_type)": ("garmin", "g1", 0, "active"),
        "activity_detail_analysis(activity_id, analysis_version, input_sha256, "
        "payload, computed_at, created_at, updated_at)": (
            "act_1", 1, "d" * 64, "{}", STAMP, STAMP, STAMP),
        "workout_library(id, local_id, payload, updated_at)": (
            "lib-1", "lib-1", '{"name":"Schwelle"}', STAMP),
        "planned_units(id, local_id, payload, created_at, updated_at)": (
            "unit-1", "unit-1", '{"date":"2026-10-20"}', STAMP, STAMP),
        "planning_state(id, revision, updated_at)": (1, 3, STAMP),
        "training_plans(id, name, goal, start_date, end_date, status, created_at, "
        "updated_at)": ("plan-1", "Basis", "Marathon", "2026-10-01", "2026-12-01",
                        "active", STAMP, STAMP),
        "plan_adjustments(id, payload, status, created_at)": (
            "adj-1", "{}", "preview", STAMP),
        "competition_sync_tombstones(id, intervals_event_id, created_at)": (
            "tomb-1", "99", STAMP),
        "public_event_sources(id, name, url, created_at, updated_at)": (
            "src-1", "Laufkalender", "https://events.example.test/a.ics", STAMP, STAMP),
        "public_event_candidates(id, source_id, uid, name, event_date, sport, "
        "created_at, updated_at)": ("cand-1", "src-1", "uid-1", "Stadtlauf",
                                    "2026-11-28", "run", STAMP, STAMP),
        "athlete_checkins(checkin_date, illness, created_at, updated_at)": (
            "2026-10-16", "Erkältung", STAMP, STAMP),
        "zone_configurations(config_key, metric, source_kind, recorded_by, "
        "created_at, updated_at)": ("garmin:hr", "heart_rate", "provider_reported",
                                    "garmin", STAMP, STAMP),
        "power_curve_points(provider, duration_s, watts, observed_on, source_kind, "
        "recorded_by, source_record_id, mapper_version, created_at, updated_at)": (
            "intervals", 60, 400.0, "2026-10-16", "provider_reported", "intervals",
            "curve", 1, STAMP, STAMP),
        "power_curve_fetches(provider, source_record_id, fetch_status, source_kind, "
        "recorded_by, mapper_version, created_at, updated_at)": (
            "intervals", "curve", "ok", "provider_reported", "intervals", 1, STAMP,
            STAMP),
        "gear_items(provider, gear_id, source_kind, recorded_by, source_record_id, "
        "mapper_version, created_at, updated_at)": (
            "garmin", "shoe", "provider_reported", "garmin", "gear", 1, STAMP, STAMP),
        "gear_activity_links(provider, gear_id, provider_activity_id, source_kind, "
        "recorded_by, source_record_id, mapper_version, created_at, updated_at)": (
            "garmin", "shoe", "g1", "provider_reported", "garmin", "gear", 1, STAMP,
            STAMP),
        "sleep_periods(provider, started_at, ended_at, wake_date, kind, source_kind, "
        "recorded_by, source_record_id, mapper_version, created_at, updated_at)": (
            "garmin", STAMP, STAMP, "2026-10-16", "night", "provider_reported",
            "garmin", "sleep", 1, STAMP, STAMP),
        "categorical_observations(natural_key, domain, code, provider, observed_on, "
        "source_kind, recorded_by, source_record_id, mapper_version, created_at, "
        "updated_at)": ("status-1", "training_status", "productive", "garmin",
                        "2026-10-16", "provider_reported", "garmin", "status", 1,
                        STAMP, STAMP),
    }  # fmt: skip
    for target, values in rows.items():
        marks = ", ".join("?" for _ in values)
        db.execute(f"INSERT INTO {target} VALUES ({marks})", values)
    db.execute(
        "INSERT INTO coach_commands(id, client_turn_id, conversation_id, intent, "
        "target_system, artifact_id, status, receipt, created_at, updated_at) "
        "VALUES ('cmd-plan', 'mcp:c1:turn-2', 'mcp:c1', '{}', 'local', "
        "'draft-mcp', 'completed', '{}', ?, ?)",
        (STAMP, STAMP),
    )


def add_v35_retired_state(db) -> None:
    """Rows, links, key/value state and profile fields v36 deletes, next to
    the kept ones."""
    db.executemany(
        "INSERT INTO kv(key, value, updated_at) VALUES (?, '\"x\"', ?)",
        [
            *((key, STAMP) for key in migrations._V36_RETIRED_KV_KEYS),
            *((f"{prefix}1", STAMP) for prefix in migrations._V36_RETIRED_KV_PREFIXES),
        ],
    )
    db.executemany(
        "INSERT INTO kv(key, value, updated_at) VALUES (?, ?, ?)",
        [
            *((key, value, STAMP) for key, value in V36_KEPT_KV.items()),
            *((key, value, STAMP) for key, value in V36_KEPT_MCP_SNAPSHOTS.items()),
            *((key, '{"ok":true}', STAMP) for key in V36_RETIRED_CAPABILITY_KEYS),
            ("garmin_state", json.dumps(V36_GARMIN_STATE), STAMP),
        ],
    )
    db.execute(
        "UPDATE kv SET value = ? WHERE key = 'profile'",
        (json.dumps(V36_PROFILE, ensure_ascii=False),),
    )
    # The retired calendar feed's private address, stored next to the keys.
    credentials = json.loads(
        db.execute(
            "SELECT value FROM kv WHERE key = 'provider_credentials'"
        ).fetchone()[0]
    )
    credentials["calendar_ical_url"] = "https://calendar.example.test/private.ics"
    db.execute(
        "UPDATE kv SET value = ? WHERE key = 'provider_credentials'",
        (json.dumps(credentials, separators=(",", ":"), sort_keys=True),),
    )
    db.executemany(
        "INSERT INTO provider_records(provider, record_kind, source_record_id, "
        "payload, payload_hash, fetched_at, created_at, updated_at) "
        "VALUES (?, ?, ?, '{}', ?, ?, ?, ?)",
        [
            (provider, kind, source, "e" * 64, STAMP, STAMP, STAMP)
            for provider, kind, source, _kept in V36_PROVIDER_RECORDS
        ],
    )
    db.executemany(
        "INSERT INTO remote_links(entity_kind, local_id, provider, remote_id, "
        "sync_state) VALUES (?, ?, ?, ?, 'synced')",
        [
            (kind, local, provider, f"r-{index}")
            for index, (kind, local, provider, _kept) in enumerate(V36_REMOTE_LINKS)
        ],
    )
    db.executemany(
        "INSERT INTO observations(natural_key, metric, value, unit, source_kind, "
        "recorded_by, provider, observed_on, mapper_version, created_at, updated_at) "
        "VALUES (?, ?, 1, ?, 'provider_reported', 'garmin', 'garmin', '2026-10-16', "
        "1, ?, ?)",
        [
            (f"obs-{metric}", metric, unit, STAMP, STAMP)
            for metric, unit, _kept in V36_OBSERVATIONS
        ],
    )


# Schema v35, since release 2.3.0, has no fixture of its own either: v34 after
# its Coach conversation step, with a row in every table v36 drops and the
# state v36 deletes beside the state it keeps.
def populated_v35_database(db) -> None:
    populated_v34_database(db)
    migrations._retire_coach_conversations(db)
    db.execute("PRAGMA user_version = 35")
    add_v35_training_rows(db)
    add_v35_retired_state(db)
    db.commit()


def populated_v36_database(db) -> None:
    """A v36 database as release 3.0.0 left it, with a Garmin activity and a
    diary entry linked to it (#4912)."""
    populated_v35_database(db)
    migrations._retire_training(db)
    db.execute("PRAGMA user_version = 36")
    db.execute(
        "INSERT INTO garmin_activities(garmin_activity_id, started_at, "
        "started_at_local, local_date, sport, elapsed_duration_s, fetched_at) "
        "VALUES ('g-36', ?, '2026-10-16T09:00:00', '2026-10-16', 'run', 9000, ?)",
        (STAMP, STAMP),
    )
    db.execute(
        "INSERT INTO nutrition_logs(id, meal_date, logged_at, meal_type, "
        "description, kcal, carbs_g, source, nutrition_basis, sync_state, "
        "created_at, updated_at, volume_ml, session_id) VALUES ('gel-36', "
        "'2026-10-16', '2026-10-16T10:00:00', 'during_session', 'Gel', 100, 25, "
        '\'manual\', \'{"kind": "manual", "garmin_link_chosen": true}\', '
        "'local', ?, ?, 250, 'g-36')",
        (STAMP, STAMP),
    )
    db.commit()


def populated_v37_database(db) -> None:
    """A v37 database as release 3.0.9 left it, with a race fuelling plan."""
    populated_v36_database(db)
    migrations._race_fuelling_plans(db)
    db.execute("PRAGMA user_version = 37")
    db.execute(
        "INSERT INTO race_fuelling_plans(race_date, race_name, start_time, "
        "duration_s, target_carbs_g_per_h, items, updated_at) VALUES "
        "('2027-04-25', 'Marathon', '09:30', 12600, 75, "
        '\'[{"minute": 0, "product": "Gel"}]\', ?)',
        (STAMP,),
    )
    db.commit()


def populated_v38_database(db) -> None:
    """A v38 database as its release left it, with a gut tolerance mark."""
    populated_v37_database(db)
    migrations._session_tolerance(db)
    db.execute("PRAGMA user_version = 38")
    db.execute(
        "INSERT INTO session_tolerance(garmin_activity_id, mark, symptoms, "
        "updated_at) VALUES ('g-36', 'mild', '[\"nausea\"]', ?)",
        (STAMP,),
    )
    db.commit()


def populated_v39_database(db) -> None:
    """A v39 database as its release left it, with a day mark and a meal."""
    populated_v38_database(db)
    migrations._diary_day_marks(db)
    db.execute("PRAGMA user_version = 39")
    db.execute(
        "INSERT INTO diary_day_marks(day, mark, updated_at) "
        "VALUES ('2026-10-16', 'exclude', ?)",
        (STAMP,),
    )
    db.execute(
        "INSERT OR REPLACE INTO nutrition_logs(id, meal_date, logged_at, meal_type, "
        "description, kcal, source, nutrition_basis, sync_state, created_at, "
        "updated_at) VALUES ('v39-meal', '2026-10-16', '2026-10-16T12:00:00', "
        "'lunch', 'Reis', 650, 'manual', '{}', 'local', ?, ?)",
        (STAMP, STAMP),
    )
    db.commit()


def populated_v40_database(db) -> None:
    """A v40 database as release 3.0.14 left it: a draft and an eaten meal."""
    populated_v39_database(db)
    migrations._planned_entries(db)
    db.execute("PRAGMA user_version = 40")
    db.execute(
        "INSERT INTO nutrition_logs(id, meal_date, logged_at, meal_type, "
        "description, kcal, source, nutrition_basis, sync_state, created_at, "
        "updated_at, planned) VALUES ('v40-draft', '2026-10-17', "
        "'2026-10-17T19:00:00', 'dinner', 'Chili · 350 g von 2400 g: Topf', 410, "
        "'manual', '{}', 'local', ?, ?, 1)",
        (STAMP, STAMP),
    )
    db.commit()


def populated_v41_database(db) -> None:
    """A v41 database as release 3.0.18 left it: a pot cook and a linked entry."""
    populated_v40_database(db)
    migrations._pot_cooks(db)
    db.execute("PRAGMA user_version = 41")
    db.execute(
        "INSERT INTO pot_cooks(template_id, cooked_on, cooked_weight_g, updated_at) "
        "VALUES ('t-pot', '2026-10-17', 2400, ?)",
        (STAMP,),
    )
    db.execute("UPDATE nutrition_logs SET template_id = 't-pot' WHERE id = 'v40-draft'")
    db.commit()


# The tables of v37 (#4913), of v38 with the gut tolerance (#4925) and of the
# live schema, with the diary day marks of v39 (#4922); v40 adds only a column
# to nutrition_logs (#4932), v41 the pot cooks (#5000).
V37_TABLES = tuple(sorted((*V36_TABLES, "race_fuelling_plans")))
V38_TABLES = tuple(sorted((*V37_TABLES, "session_tolerance")))
V39_TABLES = tuple(sorted((*V38_TABLES, "diary_day_marks")))
V41_TABLES = tuple(sorted((*V39_TABLES, "pot_cooks")))


def assert_training_retired(case, db, before: dict) -> None:
    """After v36: the training tables and state are gone, everything else stays.

    ``before`` holds the v35 rows of every table (``table_rows``).
    """

    def rows(sql: str) -> list[tuple]:
        return [
            tuple(row.values() if isinstance(row, dict) else row)
            for row in db.execute(sql)
        ]

    case.assertEqual(
        sorted(
            row[0]
            for row in rows(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
        ),
        list(V41_TABLES),
    )
    for table in V36_UNCHANGED_TABLES:
        # The v42 step adds a product's unknown saturated fat (#5045).
        kept = [
            row[1]
            for row in rows(f"PRAGMA table_info({table})")
            if row[1] != "saturated_fat_g"
        ]
        case.assertEqual(
            sorted(rows(f"SELECT {', '.join(kept)} FROM {table}")),
            sorted(before[table]),
            table,
        )
    kv = dict(rows("SELECT key, value FROM kv"))
    for key in ("weather_cache", "wahoo_full_resync_running", "gps_tracks_enabled",
                "garmin_nutrition_push_counts", "sync_calendar_last_success_at",
                "checkin_tags:1", "race_caffeine:1", "competition_tombstone:1"):  # fmt: skip
        case.assertNotIn(key, kv)
    case.assertEqual(kv["profile"], V36_KEPT_PROFILE)
    case.assertEqual(kv["garmin_state"], V36_KEPT_GARMIN_STATE)
    # The calendar feed's address is gone, the other credentials stay.
    case.assertEqual(
        kv["provider_credentials"],
        '{"garmin_email":"athlete@example.test","intervals_api_key":"fake-intervals",'
        '"wahoo_client_id":"fake-wahoo"}',
    )
    for key in V36_RETIRED_CAPABILITY_KEYS:
        case.assertNotIn(key, kv)

    # The undo copies of plan drafts and planned units go; the others stay.
    retired_snapshots = {"mcp_snapshot:mcp:c1:turn-1", "mcp_snapshot:mcp:c1:turn-2"}
    case.assertTrue(retired_snapshots <= {row[0] for row in before["kv"]})
    case.assertFalse(retired_snapshots & set(kv))
    for key, value in V36_KEPT_MCP_SNAPSHOTS.items():
        case.assertEqual(kv[key], value)

    def retired(key: str) -> bool:
        return key in {
            "profile",
            "garmin_state",
            "provider_credentials",
            *migrations._V36_RETIRED_KV_KEYS,
            *V36_RETIRED_CAPABILITY_KEYS,
            *retired_snapshots,
        } or key.startswith(migrations._V36_RETIRED_KV_PREFIXES)

    case.assertEqual(
        {
            key: value
            for key, value in kv.items()
            if key not in ("profile", "garmin_state", "provider_credentials")
        },
        {row[0]: row[1] for row in before["kv"] if not retired(row[0])},
    )
    # The v34 Coach plan constraint (a neighbour v35 kept) goes by its prefix.
    case.assertNotIn("coach_plan_constraints:x", kv)
    for key, value in V36_KEPT_KV.items():
        case.assertEqual(kv[key], value)
    case.assertEqual(
        rows("SELECT provider, record_kind, source_record_id FROM provider_records "
             "ORDER BY id"),
        [row[:3] for row in V36_PROVIDER_RECORDS if row[3]],
    )  # fmt: skip
    case.assertEqual(
        rows("SELECT entity_kind, local_id, provider FROM remote_links "
             "ORDER BY entity_kind, provider"),
        [row[:3] for row in V36_REMOTE_LINKS if row[3]],
    )  # fmt: skip
    kept_metrics = {metric for metric, _unit, kept in V36_OBSERVATIONS if kept}
    case.assertEqual(
        {row[0] for row in rows("SELECT metric FROM observations")}, kept_metrics
    )
    # Every diary entry keeps every value but its session link.
    names = [row[1] for row in rows("PRAGMA table_info(nutrition_logs)")]
    position = names.index("session_id")
    # Every entry is eaten (planned 0, schema v40, #4932) and links no pot (#5000).
    case.assertEqual(
        sorted(rows("SELECT * FROM nutrition_logs")),
        sorted(
            (*row[:position], None, *row[position + 1 :], 0, None)
            for row in before["nutrition_logs"]
        ),
    )
    case.assertEqual(rows("SELECT COUNT(*) FROM garmin_activities"), [(0,)])
    case.assertEqual(rows("PRAGMA foreign_key_check"), [])
    case.assertEqual(rows("PRAGMA integrity_check"), [("ok",)])


def assert_step_failure_leaves_unchanged(case, populate, version, prefixes) -> None:
    """A step failing after each of ``prefixes``, or at the final validation,
    leaves the populated ``version`` database unchanged; a retry then upgrades it."""
    for prefix in (*prefixes, None):
        with case.subTest(after=prefix or "final validation"):
            db = sqlite3.connect(":memory:")
            db.row_factory = sqlite3.Row
            case.addCleanup(db.close)
            populate(db)
            before = list(db.iterdump())
            if prefix is None:
                with (
                    mock.patch.object(
                        migrations,
                        "database_schema_is_current",
                        side_effect=[False, False],
                    ),
                    case.assertRaisesRegex(RuntimeError, "validiert"),
                ):
                    migrate_schema(db)
            else:
                with case.assertRaisesRegex(RuntimeError, "injected"):
                    migrate_schema(FailAfter(db, prefix))
            db.rollback()
            case.assertEqual(list(db.iterdump()), before)
            case.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], version)
            migrate_schema(db)
            db.commit()
            case.assertTrue(database_schema_is_current(db))


class FailAfter:
    """A connection whose statement starting with ``prefix`` fails once it ran."""

    def __init__(self, db, prefix: str) -> None:
        self._db, self._prefix = db, prefix

    def execute(self, sql, *args):
        result = self._db.execute(sql, *args)
        if sql.lstrip().startswith(self._prefix):
            raise RuntimeError("injected migration failure")
        return result

    def __getattr__(self, name):
        return getattr(self._db, name)


try:
    from sqlcipher3 import dbapi2 as cipher_backend
except ImportError:
    cipher_backend = None


class DatabaseSchemaGateTests(unittest.TestCase):
    def connect(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        self.addCleanup(db.close)
        return db

    def current_database(self):
        db = self.connect()
        initialize_schema(db)
        db.execute(
            "INSERT INTO kv(key, value, updated_at) "
            "VALUES ('profile', 'Hallo', '2026-10-16T08:00:00Z')"
        )
        db.commit()
        return db

    def assert_rejected_unchanged(self, db):
        before = list(db.iterdump())
        version = db.execute("PRAGMA user_version").fetchone()[0]
        with self.assertRaises(RuntimeError):
            migrate_schema(db)
        self.assertEqual(list(db.iterdump()), before)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], version)

    def test_current_schema_is_accepted_repeatedly_without_changes(self):
        db = self.current_database()
        before = list(db.iterdump())
        migrate_schema(db)
        migrate_schema(db)
        self.assertEqual(list(db.iterdump()), before)
        self.assertTrue(database_schema_is_current(db))

    def test_the_pre_migration_hook_runs_only_before_an_upgrade(self):
        # #3760: a failed pre-migration backup leaves the database unchanged.
        calls: list[int] = []
        migrate_schema(self.current_database(), calls.append)
        self.assertEqual(calls, [])

        db = self.connect()
        populated_baseline_database(db)
        db.commit()
        before = list(db.iterdump())

        def fail(version: int) -> None:
            calls.append(version)
            raise RuntimeError("backup failed")

        with self.assertRaises(RuntimeError):
            migrate_schema(db, fail)
        self.assertEqual(calls, [OLDEST_SUPPORTED_VERSION])
        self.assertFalse(db.in_transaction)
        self.assertEqual(list(db.iterdump()), before)

        migrate_schema(db, calls.append)
        self.assertEqual(calls, [OLDEST_SUPPORTED_VERSION] * 2)
        self.assertTrue(database_schema_is_current(db))

    def test_populated_baseline_reaches_the_live_schema_with_its_rows(self):
        db = self.connect()
        populated_baseline_database(db)
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], OLDEST_SUPPORTED_VERSION
        )
        migrate_schema(db)
        db.commit()
        live = self.connect()
        initialize_schema(live)
        self.assertEqual(database_schema_signature(db), database_schema_signature(live))
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION
        )
        self.assertTrue(database_schema_is_current(db))
        # The baseline's chat message goes with its table (#4404), its session,
        # streams and laps with the training tables (#4866).
        self.assertEqual(self.user_tables(db, retired=True), list(V41_TABLES))
        # Every diary row of the baseline, value for value, without volume or
        # session (#3234).
        self.assertEqual(
            [
                tuple(row)
                for row in db.execute(
                    "SELECT id, nutrition_basis, meal_date, logged_at, meal_type, "
                    "description, kcal, carbs_g, protein_g, fat_g, "
                    "logged_time_known, volume_ml, session_id "
                    "FROM nutrition_logs ORDER BY id"
                )
            ],
            [(*row, None, None) for row in BASELINE_DIARY],
        )
        # Every entry is eaten and links no pot (#4932, #5000); no cook is stored.
        self.assertEqual(
            [
                tuple(row)
                for row in db.execute(
                    "SELECT DISTINCT planned, template_id FROM nutrition_logs"
                )
            ],
            [(0, None)],
        )
        self.assertEqual(db.execute("SELECT count(*) FROM pot_cooks").fetchone()[0], 0)
        # Every product keeps its row and has no portion or package yet (#3452).
        sizes = product_sizes(db)
        self.assertGreater(len(sizes), 0)
        self.assertEqual({size[1:] for size in sizes}, {(None,) * 4})

    def test_baseline_mirror_rows_become_canonical_products_without_loss(self):
        db = self.connect()
        populated_baseline_database(db)
        migrate_schema(db)
        db.commit()
        own = db.execute(
            "SELECT * FROM nutrition_products WHERE origin = 'own' ORDER BY id DESC"
        ).fetchall()
        self.assertEqual([row["id"] for row in own], ["prod-own", OWN_FOOD_ID])
        self.assertEqual((own[1]["kcal"], own[1]["name"]), (99.0, "Eigenes"))
        self.assertEqual(
            [own[0][key] for key in ("id", "barcode", "brand", "favorite", *NUTRIENTS)],
            ["prod-own", EAN_OWN, "Marke", 1, 500, 1.0, 1.0, 30, 1.0, 1.0, 1.0],
        )
        self.assertEqual(
            set(json.loads(own[0]["details"])["filled_fields"]),
            {"brand", "carbs_g", "protein_g", "sugar_g", "fiber_g", "salt_g"},
        )
        entries = FoodDatabaseEntryRepository()
        # Every mirrored food stays stored with all its fields; the own
        # product's EAN lists none of them as a separate entry.
        for food, barcode, fetched in BASELINE_MIRROR[:-1]:
            with self.subTest(food=food["id"]):
                stored = entries.get(db, food["id"])
                self.assertEqual(stored.pop("fetched_at"), fetched)
                expected = dict(food)
                if barcode and food["id"].startswith("yazio:"):
                    expected["barcode"] = barcode
                self.assertEqual(stored, expected)
        self.assertIsNone(entries.get(db, OWN_FOOD_ID))
        self.assertEqual(
            {entry["id"] for entry in entries.search(db, "")},
            {f"off:{EAN_OTHER}", YAZIO_ID.replace("1", "2")},
        )
        self.assertEqual(
            [
                tuple(row)
                for row in db.execute(
                    "SELECT origin, COUNT(*) FROM nutrition_products GROUP BY origin"
                )
            ],
            [("open_food_facts", 2), ("own", 2), ("yazio", 2)],
        )

    def test_v27_product_step_is_frozen_against_live_repository_changes(self):
        # #2364: the step neither calls the live product repositories nor
        # moves with them; its rows match the result recorded for schema v27
        # by the step before it was frozen.
        source = Path(migrations.__file__).read_text(encoding="utf-8")
        for live in (
            "backend.db.repositories",
            "NUTRITION_PRODUCTS_DDL",
            "NUTRIENT_COLUMNS",
        ):
            self.assertNotIn(live, source)
        db = self.connect()
        populated_baseline_database(db)
        # A 50 g own product: scaled fills, a passed-on origin, another unit.
        ean_half = "4000000000031"
        db.execute(
            "INSERT INTO nutrition_products(id, barcode, name, basis_amount, basis_unit, "
            "source, created_at, updated_at) VALUES ('prod-half', ?, 'Halb', 50, 'g', "
            "'manual', ?, ?)",
            (ean_half, STAMP, STAMP),
        )
        passed_on = {
            **mirror_food(f"off:{ean_half}", "g", kcal=200.0, fat_g=3.0),
            "filled_fields": {"kcal": {"origin": "bls", "fetched_at": "2026-09-01"}},
        }
        other_unit = mirror_food(YAZIO_ID.replace("1", "3"), "ml", protein_g=5.0)
        db.executemany(
            "INSERT INTO food_database_entries(food_id, barcode, name, brand, payload, "
            "fetched_at, updated_at) VALUES (?, ?, ?, 'Marke', ?, ?, ?)",
            [
                (food["id"], ean_half, food["name"], json.dumps(food), day, day)
                for food, day in ((passed_on, "2026-10-04"), (other_unit, "2026-10-05"))
            ],
        )
        with (
            mock.patch.object(
                repositories.FoodDatabaseEntryRepository,
                "upsert",
                side_effect=AssertionError,
            ),
            mock.patch.object(
                repositories.NutritionProductRepository,
                "fill_from_database_entries",
                side_effect=AssertionError,
            ),
            mock.patch.object(
                repositories, "fill_empty_product_fields", side_effect=AssertionError
            ),
        ):
            migrate_schema(db)
        rows = [
            dict(row)
            for row in db.execute("SELECT * FROM nutrition_products ORDER BY id")
        ]
        # The v33 step adds empty sizes; the v27 rows stay frozen without them.
        for row in rows:
            sizes = [row.pop(key) for key in repositories.PRODUCT_SIZE_FIELDS]
            self.assertEqual(sizes, [None] * 4)
            # The v42 step adds an unknown saturated fat (#5045).
            self.assertIsNone(row.pop("saturated_fat_g"))
        half = next(row for row in rows if row["id"] == "prod-half")
        # 200 kcal and 3 g fat per 100 g fill 50 g; the ml food fills no nutrient.
        self.assertEqual(
            (half["kcal"], half["fat_g"], half["protein_g"], half["brand"]),
            (100.0, 1.5, None, "Marke"),
        )
        self.assertEqual(
            json.loads(half["details"])["filled_fields"]["kcal"]["origin"], "bls"
        )
        self.assertEqual(
            hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest(),
            V27_PRODUCT_ROWS_DIGEST,
        )

    def test_failing_baseline_upgrade_rolls_back_and_a_retry_succeeds(self):
        db = self.connect()
        populated_baseline_database(db)
        before = list(db.iterdump())
        store = migrations._v27_store_food
        calls = []

        def failing_store(*args, **kwargs):
            calls.append(1)
            if len(calls) == 3:
                raise RuntimeError("injected migration failure")
            return store(*args, **kwargs)

        with (
            mock.patch.object(migrations, "_v27_store_food", failing_store),
            self.assertRaisesRegex(RuntimeError, "injected"),
        ):
            migrate_schema(db)
        db.rollback()
        self.assertEqual(list(db.iterdump()), before)
        migrate_schema(db)
        db.commit()
        self.assertTrue(database_schema_is_current(db))

    def test_schema_reference_is_current(self):
        document = SCHEMA_REFERENCE.read_text(encoding="utf-8")
        self.assertEqual(
            document.split(REFERENCE_BEGIN, 1)[1].split(REFERENCE_END, 1)[0],
            schema_reference(),
            "Regenerate with: python tests/test_db_migrations.py --write",
        )

    def test_frozen_baseline_fixture_is_the_recorded_production_shape(self):
        db = self.connect()
        db.executescript(BASELINE_FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V26
        )

    def test_older_or_newer_schema_version_is_rejected_without_modification(self):
        for version in (0, 1, OLDEST_SUPPORTED_VERSION - 1, CURRENT_SCHEMA_VERSION + 1):
            with self.subTest(version=version):
                db = self.current_database()
                db.execute(f"PRAGMA user_version = {version}")
                db.commit()
                self.assert_rejected_unchanged(db)

    def test_older_or_newer_database_file_is_refused_at_startup_byte_identical(self):
        # A release before 2.0.5 wrote a schema below 26: startup names the
        # release to upgrade with first. A newer schema is refused as well; both
        # leave the file byte-identical (#3927).
        for version, refusal, text in (
            (OLDEST_SUPPORTED_VERSION - 1, OlderSchemaError, "Release 2.0.5"),
            (CURRENT_SCHEMA_VERSION + 1, SchemaRefusedError, "nicht unterstützt"),
        ):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as root:
                path = Path(root) / "refused.db"
                with closing(sqlite3.connect(path)) as db:
                    db.executescript(BASELINE_FIXTURE.read_text(encoding="utf-8"))
                    db.execute(
                        "INSERT INTO messages(role, content, created_at) "
                        "VALUES ('user', 'Hallo', ?)",
                        (STAMP,),
                    )
                    db.execute(f"PRAGMA user_version = {version}")
                    db.commit()
                before = path.read_bytes()
                manager = temp_database(self, path=path)
                try:
                    with (
                        self.assertRaisesRegex(refusal, text),
                        manager.unit_of_work() as db,
                    ):
                        initialize_application_database(
                            db,
                            key_values=KeyValueRepository(lambda: STAMP),
                            now=STAMP,
                            current_time=datetime.now(UTC),
                            default_profile_json="{}",
                            settle_interrupted=settle_interrupted_sync_state,
                            retention_days=-1,
                        )
                finally:
                    manager.close()
                self.assertEqual(path.read_bytes(), before)

    def test_unknown_schema_shape_is_rejected_without_modification(self):
        changes = (
            "ALTER TABLE kv ADD COLUMN unknown TEXT",
            "CREATE TABLE unknown_table(id INTEGER PRIMARY KEY)",
            ("CREATE TRIGGER unknown_trigger AFTER INSERT ON kv BEGIN SELECT 1; END"),
        )
        for change in changes:
            with self.subTest(change=change):
                db = self.current_database()
                db.execute(change)
                db.commit()
                self.assert_rejected_unchanged(db)

    def test_remote_links_reject_duplicate_remote_ids_per_provider_and_kind(self):
        db = self.connect()
        initialize_schema(db)
        insert = (
            "INSERT INTO remote_links(entity_kind, local_id, provider, remote_id, "
            "sync_state) VALUES (?, ?, ?, ?, 'synced')"
        )
        db.execute(insert, ("competition", "1", INTERVALS, "9"))
        db.execute(insert, ("competition", "2", "other-provider", "9"))
        db.execute(insert, ("library_workout", "1", INTERVALS, "9"))
        db.execute(insert, ("competition", "3", INTERVALS, None))
        db.execute(insert, ("competition", "4", INTERVALS, None))
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute(insert, ("competition", "5", INTERVALS, "9"))

    def table_columns(self, db, tables):
        return {
            table: [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            for table in tables
        }

    def table_rows(self, db, tables, columns=None):
        # With the columns of a released schema, the rows still compare every
        # original value after an upgrade that adds columns.
        rows = {}
        for table in tables:
            selected = (
                ", ".join(f'"{name}"' for name in columns[table]) if columns else "*"
            )
            # The app's rows are dicts (#3466): compare their values, not keys.
            rows[table] = [
                tuple(row.values() if isinstance(row, dict) else row)
                for row in db.execute(f"SELECT {selected} FROM {table}")
            ]
        return rows

    def user_tables(self, db, *, retired=False):
        # Schema v35 drops the retired tables (#4404); the tests of earlier
        # steps compare every other table, and the v35 tests check the drop.
        return sorted(
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'"
            )
            if retired or row[0] not in RETIRED_TABLES
        )

    def test_a_previous_shape_upgrades_in_one_step_with_its_rows(self):
        db = self.connect()
        previous_shape_database(db)
        db.execute(
            "INSERT INTO kv(key, value, updated_at) "
            "VALUES ('profile', 'Hallo', '2026-10-16T08:00:00Z')"
        )
        db.commit()
        with registered_previous_shape(db):
            migrate_schema(db)
        db.commit()
        self.assertTrue(database_schema_is_current(db))
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION
        )
        self.assertEqual(
            db.execute("SELECT value FROM kv WHERE key = 'profile'").fetchone()[0],
            "Hallo",
        )

    def test_lost_savepoint_does_not_mask_the_original_upgrade_error(self):
        # The step fails after its change, or first ends the transaction or
        # drops the savepoint as an engine error can; cleanup keeps the error.
        for statement in ("", "ROLLBACK", "RELEASE schema_migration"):
            with self.subTest(statement=statement):
                db = self.connect()
                previous_shape_database(db)
                before = list(db.iterdump())

                def failing_step(connection, statement=statement):
                    add_index_step(connection)
                    if statement:
                        connection.execute(statement)
                    raise RuntimeError("injected migration failure")

                with (
                    registered_previous_shape(db, failing_step),
                    self.assertRaisesRegex(RuntimeError, "injected"),
                ):
                    migrate_schema(db)
                db.rollback()
                self.assertEqual(list(db.iterdump()), before)
                self.assertEqual(
                    db.execute("PRAGMA user_version").fetchone()[0], PREVIOUS_VERSION
                )

    def test_upgraded_database_restarts_with_the_same_build_unchanged(self):
        for populate in (
            populated_baseline_database,
            populated_v27_database,
            populated_v28_database,
            populated_v29_database,
            populated_v30_database,
            populated_v31_database,
            populated_v32_database,
            populated_v33_database,
            populated_v34_database,
            populated_v35_database,
        ):
            with (
                self.subTest(populate=populate.__name__),
                tempfile.TemporaryDirectory() as root,
            ):
                path = Path(root) / "upgrade.db"
                db = sqlite3.connect(path)
                db.row_factory = sqlite3.Row
                try:
                    populate(db)
                    migrate_schema(db)
                    db.commit()
                    upgraded = list(db.iterdump())
                finally:
                    db.close()
                reopened = sqlite3.connect(path)
                reopened.row_factory = sqlite3.Row
                try:
                    migrate_schema(reopened)
                    self.assertEqual(list(reopened.iterdump()), upgraded)
                    self.assertEqual(
                        reopened.execute("PRAGMA user_version").fetchone()[0],
                        CURRENT_SCHEMA_VERSION,
                    )
                finally:
                    reopened.close()

    def test_frozen_v27_shape_is_the_baseline_after_its_product_step(self):
        db = self.connect()
        db.executescript(BASELINE_FIXTURE.read_text(encoding="utf-8"))
        migrations._canonical_products(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V27
        )

    def test_populated_v27_database_gains_the_decision_table_with_every_row(self):
        db = self.connect()
        populated_v27_database(db)
        tables = self.user_tables(db)
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        upgrade_to_v35(self, db)
        self.assertEqual(self.table_rows(db, tables, columns), before)
        assert_device_workout_columns_empty(self, db)
        self.assertEqual(
            self.user_tables(db),
            sorted([*tables, "external_calendar_decisions", "session_curves"]),
        )
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM external_calendar_decisions").fetchone()[
                0
            ],
            0,
        )
        insert = "INSERT INTO external_calendar_decisions VALUES (?, ?, ?, ?)"
        db.execute(insert, ("team@example.test", "", "none", STAMP))
        for row in (
            ("team@example.test", "", "block", STAMP),
            ("team@example.test", "2026-10-19T09:00:00", "maybe", STAMP),
            ("", "", "none", STAMP),
        ):
            with self.subTest(row=row), self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, row)

    def test_failing_step_rolls_back_the_released_database_and_a_retry_succeeds(self):
        # Each released schema's own step fails after its DDL ran: the database
        # keeps its version, shape and rows, and the next start upgrades it.
        for populate, version, shape, step in (
            (
                populated_v27_database,
                27,
                SHAPE_SCHEMA_V27,
                migrations._calendar_decisions,
            ),
            (
                populated_v28_database,
                28,
                SHAPE_SCHEMA_V28,
                migrations._competition_location,
            ),
            (populated_v29_database, 29, SHAPE_SCHEMA_V29, migrations._session_curves),
            (
                populated_v30_database,
                30,
                SHAPE_SCHEMA_V30,
                migrations._device_workout,
            ),
            (
                populated_v31_database,
                31,
                SHAPE_SCHEMA_V31,
                migrations._session_fuelling,
            ),
        ):
            with self.subTest(version=version):
                db = self.connect()
                populate(db)
                before = list(db.iterdump())

                def failing_step(connection, step=step):
                    step(connection)
                    raise RuntimeError("injected migration failure")

                next_shape = migrations.UPGRADE_STEPS[shape][0]
                with (
                    mock.patch.dict(
                        migrations.UPGRADE_STEPS, {shape: (next_shape, failing_step)}
                    ),
                    self.assertRaisesRegex(RuntimeError, "injected"),
                ):
                    migrate_schema(db)
                db.rollback()
                self.assertEqual(list(db.iterdump()), before)
                self.assertEqual(
                    db.execute("PRAGMA user_version").fetchone()[0], version
                )
                migrate_schema(db)
                db.commit()
                self.assertTrue(database_schema_is_current(db))

    def test_frozen_v28_shape_is_v27_after_its_decision_step(self):
        db = self.connect()
        db.executescript(BASELINE_FIXTURE.read_text(encoding="utf-8"))
        migrations._canonical_products(db)
        migrations._calendar_decisions(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V28
        )

    def test_schema_history_lists_the_releases_of_every_opened_schema(self):
        # The one release-to-schema table (#3130): a new schema adds its row there.
        history = SCHEMA_REFERENCE.with_name("schema-history.md").read_text("utf-8")
        table = history.split("<!-- schema-releases -->", 1)[1].split("\n\n", 1)[0]
        listed = {int(row.split("|")[1]) for row in table.splitlines()[3:]}
        self.assertLessEqual(
            set(
                range(
                    migrations.OLDEST_SUPPORTED_SCHEMA_VERSION,
                    CURRENT_SCHEMA_VERSION + 1,
                )
            ),
            listed,
        )

    def test_schema_history_lists_each_one_time_stage_with_its_retirement_status(self):
        # #4603: one row per stage registered as an extra follow-up in server.py,
        # `due` exactly when the baseline release is newer than the stage's.
        history = SCHEMA_REFERENCE.with_name("schema-history.md").read_text("utf-8")

        def rows(marker: str) -> list[list[str]]:
            table = history.split(marker, 1)[1].split("\n\n", 1)[0]
            return [
                [cell.strip(" `") for cell in row.split("|")[1:-1]]
                for row in table.splitlines()[3:]
            ]

        def release(text: str) -> tuple[int, ...]:
            return tuple(int(part) for part in text.split("."))

        baseline = next(
            release(releases.split()[0])
            for schema, releases in rows("<!-- schema-releases -->")
            if int(schema) == migrations.OLDEST_SUPPORTED_SCHEMA_VERSION
        )
        tree = ast.parse(
            SCHEMA_REFERENCE.parents[1].joinpath("server.py").read_text("utf-8")
        )
        classes = {
            node.targets[0].id: node.value.func.id
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
        }
        registered = {
            classes[name.id]
            for call in ast.walk(tree)
            if isinstance(call, ast.Call)
            for keyword in call.keywords
            if keyword.arg == "extra_followups"
            for name in keyword.value.elts
        }
        listed = {
            stage: (introduced, status)
            for stage, introduced, status in rows("<!-- one-time-stages -->")
        }
        self.assertEqual(set(listed), registered)
        for stage, (introduced, status) in listed.items():
            with self.subTest(stage=stage):
                due = release(introduced) < baseline
                self.assertEqual(status, "due" if due else "kept")

    def test_frozen_v29_shape_is_v28_after_its_location_step(self):
        db = self.connect()
        db.executescript(BASELINE_FIXTURE.read_text(encoding="utf-8"))
        migrations._canonical_products(db)
        migrations._calendar_decisions(db)
        migrations._competition_location(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V29
        )

    def test_populated_v29_database_gains_an_empty_curve_table_with_every_row(self):
        db = self.connect()
        populated_v29_database(db)
        tables = self.user_tables(db)
        columns = {
            table: [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            for table in tables
        }
        before = self.table_rows(db, tables, columns)
        upgrade_to_v35(self, db)
        self.assertEqual(self.user_tables(db), sorted([*tables, "session_curves"]))
        self.assertEqual(self.table_rows(db, tables, columns), before)
        self.assertEqual(
            db.execute("SELECT COUNT(*) FROM session_curves").fetchone()[0], 0
        )
        assert_device_workout_columns_empty(self, db)
        # A stored curve belongs to a live session and carries a SHA-256 fingerprint.
        db.execute("PRAGMA foreign_keys = ON")
        curve = "INSERT INTO session_curves VALUES (?, ?, '{}', ?, ?, ?)"
        db.execute(curve, ("act_1", "f" * 64, STAMP, STAMP, STAMP))
        for row in (
            ("act_1", "short", STAMP, STAMP, STAMP),
            ("act_2", "f" * 64, STAMP, STAMP, STAMP),
        ):
            with self.subTest(row=row), self.assertRaises(sqlite3.IntegrityError):
                db.execute(curve.replace("INSERT", "INSERT OR REPLACE"), row)

    def test_frozen_v30_shape_is_v29_after_its_curve_step(self):
        db = self.connect()
        db.executescript(BASELINE_FIXTURE.read_text(encoding="utf-8"))
        migrations._canonical_products(db)
        migrations._calendar_decisions(db)
        migrations._competition_location(db)
        migrations._session_curves(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V30
        )

    def test_populated_v30_database_gains_empty_watch_workout_columns_with_every_row(
        self,
    ):
        db = self.connect()
        populated_v30_database(db)
        tables = self.user_tables(db)
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        upgrade_to_v35(self, db)
        self.assertEqual(self.user_tables(db), tables)
        self.assertEqual(self.table_rows(db, tables, columns), before)
        assert_device_workout_columns_empty(self, db)
        # Each header column belongs to its own set kind and holds its JSON type.
        sets = "UPDATE activity_detail_sets SET {} = ? WHERE detail_kind = ?"
        for column, kind, value in (
            ("workout_steps", "laps", "[]"),
            ("device_zones", "streams", '{"max_hr": 190}'),
        ):
            db.execute(sets.format(column), (value, kind))
        for column, kind, value in (
            ("workout_steps", "streams", "[]"),
            ("workout_steps", "laps", "{}"),
            ("workout_steps", "laps", "[1"),
            ("device_zones", "laps", "{}"),
            ("device_zones", "streams", "[]"),
            ("device_zones", "streams", "{"),
        ):
            with (
                self.subTest(column=column, kind=kind, value=value),
                self.assertRaises(sqlite3.IntegrityError),
            ):
                db.execute(sets.format(column), (value, kind))
        # A lap's step index stays within 0 to 999 and its trigger within 1 to 32 characters.
        lap = "UPDATE activity_laps SET {} = ?"
        for column, value in (
            ("workout_step_index", 999),
            ("lap_trigger", "x" * 32),
            ("avg_respiration_rate_brpm", 18.5),
        ):
            db.execute(lap.format(column), (value,))
        for column, value in (
            ("workout_step_index", -1),
            ("workout_step_index", 1000),
            ("lap_trigger", ""),
            ("lap_trigger", "x" * 33),
        ):
            with (
                self.subTest(column=column, value=value),
                self.assertRaises(sqlite3.IntegrityError),
            ):
                db.execute(lap.format(column), (value,))

    def test_frozen_v31_shape_is_v30_after_its_watch_workout_step(self):
        db = self.connect()
        db.executescript(BASELINE_FIXTURE.read_text(encoding="utf-8"))
        migrations._canonical_products(db)
        migrations._calendar_decisions(db)
        migrations._competition_location(db)
        migrations._session_curves(db)
        migrations._device_workout(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V31
        )

    def test_populated_v31_diary_keeps_every_row_and_gains_session_columns(self):
        db = self.connect()
        populated_v31_database(db)
        tables = self.user_tables(db)
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        upgrade_to_v35(self, db)
        self.assertEqual(self.user_tables(db), tables)
        self.assertEqual(self.table_rows(db, tables, columns), before)
        self.assertEqual(
            [tuple(r) for r in db.execute(
                "SELECT id, volume_ml, session_id FROM nutrition_logs ORDER BY id")],
            [(row[0], None, None) for row in BASELINE_DIARY],
        )  # fmt: skip
        self.assertEqual(
            [tuple(r) for r in db.execute(
                "SELECT meal_date, revision, sync_state FROM nutrition_sync_dates")],
            [("2026-10-15", 3, "synced")],
        )  # fmt: skip
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        # The indexes are the frozen v32 ones, not leftovers of the v31 table.
        self.assertEqual(
            {
                row[0]: " ".join(row[1].split())
                for row in db.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'index' "
                    "AND tbl_name = 'nutrition_logs' AND sql IS NOT NULL"
                )
            },
            {
                "idx_nutrition_logs_date": "CREATE INDEX idx_nutrition_logs_date ON "
                "nutrition_logs(meal_date, logged_at DESC)",
                "idx_nutrition_logs_session": "CREATE INDEX "
                "idx_nutrition_logs_session ON nutrition_logs(session_id) WHERE "
                "session_id IS NOT NULL",
            },
        )
        insert = (
            "INSERT INTO nutrition_logs(id, meal_date, logged_at, meal_type, "
            "description, kcal, volume_ml, session_id, created_at, updated_at) "
            "VALUES (?, '2026-10-17', '2026-10-17T09:00:00', ?, 'x', 0, ?, ?, ?, ?)"
        )
        for row in (
            ("new-1", "pre_session", None, "act_1"),
            ("new-2", "during_session", 750.0, "act_1"),
            ("new-3", "during_session", 0.0, None),
            # Text that is a number takes the column's REAL affinity.
            ("new-4", "during_session", "500", None),
        ):
            db.execute(insert, (*row, STAMP, STAMP))
        for row in (
            ("bad-1", "snack", None, "act_1"),
            ("bad-2", "during_session", -1.0, None),
            ("bad-3", "second_breakfast", None, None),
            # A volume must be a number, and a session id never empty.
            ("bad-4", "during_session", "viel", None),
            ("bad-5", "during_session", None, ""),
        ):
            with self.subTest(row=row), self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, (*row, STAMP, STAMP))

    def test_diary_rebuild_failing_at_any_point_leaves_v31_unchanged(self):
        # After the rename, the copy, the drop, and at the final validation.
        for prefix in (
            "ALTER TABLE nutrition_logs RENAME",
            "INSERT INTO nutrition_logs(",
            "DROP TABLE nutrition_logs_v31",
            None,
        ):
            with self.subTest(after=prefix or "final validation"):
                db = self.connect()
                populated_v31_database(db)
                before = list(db.iterdump())
                if prefix is None:
                    with (
                        mock.patch.object(
                            migrations,
                            "database_schema_is_current",
                            side_effect=[False, False],
                        ),
                        self.assertRaisesRegex(RuntimeError, "validiert"),
                    ):
                        migrate_schema(db)
                else:
                    with self.assertRaisesRegex(RuntimeError, "injected"):
                        migrate_schema(FailAfter(db, prefix))
                db.rollback()
                self.assertEqual(list(db.iterdump()), before)
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 31)
                migrate_schema(db)
                db.commit()
                self.assertTrue(database_schema_is_current(db))

    def test_frozen_v32_shape_is_v31_after_its_diary_step(self):
        db = self.connect()
        populated_v32_database(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V32
        )

    def test_populated_v32_products_keep_every_row_and_gain_empty_sizes(self):
        db = self.connect()
        populated_v32_database(db)
        tables = self.user_tables(db)
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        products = [
            row[0]
            for row in db.execute("SELECT id FROM nutrition_products ORDER BY id")
        ]
        upgrade_to_v35(self, db)
        self.assertEqual(self.user_tables(db), tables)
        self.assertEqual(self.table_rows(db, tables, columns), before)
        self.assertEqual(
            product_sizes(db), [(id_, None, None, None, None) for id_ in products]
        )
        self.assertEqual(
            tuple(
                db.execute(
                    "SELECT volume_ml, session_id FROM nutrition_logs WHERE id = 'drink'"
                ).fetchone()
            ),
            (500.0, "act_1"),
        )
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        product = products[0]
        update = (
            "UPDATE nutrition_products SET portion_amount = ?, portion_unit = ?, "
            "package_amount = ?, package_unit = ? WHERE id = ?"
        )
        for sizes in ((150, "g", 450.0, "g"), (None, None, 1000, "ml"), (None,) * 4):
            db.execute(update, (*sizes, product))
        for sizes in (
            (150, None, None, None),  # an amount needs its unit
            (None, "g", None, None),  # and a unit its amount
            (0, "g", None, None),
            (-5, "g", None, None),
            (None, None, "viel", "g"),
            (150, "portion", None, None),
            (None, None, 450, "kg"),
        ):
            with self.subTest(sizes=sizes), self.assertRaises(sqlite3.IntegrityError):
                db.execute(update, (*sizes, product))

    def test_product_size_step_failing_leaves_v32_unchanged(self):
        # After the first and the last new column, and at the final validation.
        assert_step_failure_leaves_unchanged(
            self,
            populated_v32_database,
            32,
            (
                "ALTER TABLE nutrition_products ADD COLUMN portion_amount",
                "ALTER TABLE nutrition_products ADD COLUMN package_unit",
            ),
        )

    def test_frozen_v33_shape_is_v32_after_its_product_size_step(self):
        db = self.connect()
        populated_v33_database(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V33
        )

    def test_populated_v33_feedback_keeps_every_row_and_gains_an_empty_feel(self):
        # #4199: the athlete's feel per session, 1 (very strong) to 5 (very
        # weak); every stored note keeps its values and has no feel yet.
        db = self.connect()
        populated_v33_database(db)
        tables = self.user_tables(db)
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        upgrade_to_v35(self, db)
        self.assertEqual(self.user_tables(db), tables)
        self.assertEqual(self.table_rows(db, tables, columns), before)
        self.assertEqual(
            feedback_feel(db),
            [
                ("act_1", 6.0, "Schwere Beine", "training", None),
                ("act_2", None, "", None, None),
            ],
        )
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        update = "UPDATE activity_feedback SET feel = ? WHERE activity_id = 'act_1'"
        for feel in (1, 3, 5, None):
            db.execute(update, (feel,))
        # INTEGER affinity stores the text "3" as 3; other text and fractions stay out.
        for feel in (0, 6, -1, 2.5, "gut", "3.5"):
            with self.subTest(feel=feel), self.assertRaises(sqlite3.IntegrityError):
                db.execute(update, (feel,))

    def test_feedback_feel_step_failing_leaves_v33_unchanged(self):
        # After the new column, and at the final validation.
        assert_step_failure_leaves_unchanged(
            self,
            populated_v33_database,
            33,
            ("ALTER TABLE activity_feedback ADD COLUMN feel",),
        )

    def test_frozen_v34_shape_is_v33_after_its_feel_step(self):
        db = self.connect()
        populated_v34_database(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V34
        )

    def test_populated_v34_coach_conversations_go_and_every_other_row_stays(self):
        # #4404, BR-R1: messages, chat cards, provider state, model credentials,
        # captured model requests and in-app conversation text go; every other
        # table keeps every row and value.
        db = self.connect()
        populated_v34_database(db)
        tables = self.user_tables(db, retired=True)
        self.assertLessEqual(set(RETIRED_TABLES), set(tables))
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        upgrade_to_v35(self, db)
        assert_coach_conversations_retired(self, db, before)
        rewritten = {*RETIRED_TABLES, "kv", "coach_commands", "coach_plan_artifacts"}
        kept = [table for table in tables if table not in rewritten]
        self.assertEqual(
            self.user_tables(db, retired=True),
            [table for table in tables if table not in RETIRED_TABLES],
        )
        self.assertEqual(
            self.table_rows(db, kept, columns), {table: before[table] for table in kept}
        )
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_populated_baseline_coach_conversations_go_through_every_step(self):
        db = self.connect()
        populated_baseline_database(db)
        add_coach_conversation_rows(db)
        db.commit()
        before = self.table_rows(db, ["kv", "coach_commands", "coach_plan_artifacts"])
        upgrade_to_v35(self, db)
        assert_coach_conversations_retired(self, db, before)

    def test_coach_conversation_step_failing_at_any_point_leaves_v34_unchanged(self):
        # After each statement kind of the step, and at the final validation.
        assert_step_failure_leaves_unchanged(
            self,
            populated_v34_database,
            34,
            (
                "DROP TABLE messages",
                "DROP TABLE coach_action_proposals",
                "DELETE FROM kv WHERE key IN",
                "UPDATE kv SET value = ? WHERE key = 'provider_credentials'",
                "UPDATE coach_commands",
                "UPDATE coach_plan_artifacts",
                "UPDATE kv SET value = ? WHERE key = 'diagnostic_capture_entries'",
            ),
        )

    def test_frozen_v36_shape_is_v35_after_its_training_step(self):
        db = self.connect()
        populated_v36_database(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V36
        )

    def test_populated_v36_gains_an_empty_race_plan_table_with_every_row(self):
        # #4913: v37 adds the race plans; every v36 row keeps every value,
        # the diary entry its chosen Garmin link (#4912) included.
        db = self.connect()
        populated_v36_database(db)
        tables = self.user_tables(db)
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        db.execute("PRAGMA foreign_keys = ON")
        migrate_schema(db)
        db.commit()
        self.assertTrue(database_schema_is_current(db))
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION
        )
        self.assertEqual(self.user_tables(db), list(V41_TABLES))
        self.assertEqual(self.table_rows(db, tables, columns), before)
        self.assertEqual(
            db.execute("SELECT count(*) FROM race_fuelling_plans").fetchone()[0], 0
        )
        # A same-build restart changes nothing.
        after = list(db.iterdump())
        migrate_schema(db)
        self.assertEqual(list(db.iterdump()), after)

    def test_race_plan_step_failing_leaves_v36_unchanged(self):
        assert_step_failure_leaves_unchanged(
            self,
            populated_v36_database,
            36,
            ("CREATE TABLE race_fuelling_plans",),
        )

    def test_frozen_v37_shape_is_v36_after_its_race_plan_step(self):
        db = self.connect()
        populated_v37_database(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V37
        )

    def test_populated_v37_gains_an_empty_tolerance_table_with_every_row(self):
        # #4925: v38 adds the gut tolerance; every v37 row keeps every value,
        # the stored race plan included.
        db = self.connect()
        populated_v37_database(db)
        tables = self.user_tables(db)
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        db.execute("PRAGMA foreign_keys = ON")
        migrate_schema(db)
        db.commit()
        self.assertTrue(database_schema_is_current(db))
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION
        )
        self.assertEqual(self.user_tables(db), list(V41_TABLES))
        self.assertEqual(self.table_rows(db, tables, columns), before)
        self.assertEqual(
            db.execute("SELECT count(*) FROM session_tolerance").fetchone()[0], 0
        )
        # A same-build restart changes nothing.
        after = list(db.iterdump())
        migrate_schema(db)
        self.assertEqual(list(db.iterdump()), after)

    def test_tolerance_step_failing_leaves_v37_unchanged(self):
        assert_step_failure_leaves_unchanged(
            self,
            populated_v37_database,
            37,
            ("CREATE TABLE session_tolerance",),
        )

    def test_tolerance_table_checks_its_values(self):
        db = self.connect()
        populated_v37_database(db)
        migrate_schema(db)
        insert = (
            "INSERT INTO session_tolerance(garmin_activity_id, mark, symptoms, "
            "updated_at) VALUES (?, ?, ?, ?)"
        )
        good = ("g-36", "mild", '["nausea", "stitch"]', STAMP)
        db.execute(insert, good)
        for change in (
            {0: ""},
            {0: "x" * 65},
            {1: "bad"},
            {1: None},
            {2: "{}"},
            {2: "not json"},
            {2: '["a", "b", "c", "d", "e", "f"]'},
            {3: None},
        ):
            row = list(good)
            row[0] = "g-37" if 0 not in change else row[0]
            for index, value in change.items():
                row[index] = value
            with self.subTest(change=change), self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, row)
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute(insert, good)

    def test_frozen_v38_shape_is_v37_after_its_tolerance_step(self):
        db = self.connect()
        populated_v38_database(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V38
        )

    def test_populated_v38_gains_an_empty_day_marks_table_with_every_row(self):
        # #4922: v39 adds the diary day marks; every v38 row keeps every value,
        # the stored tolerance mark included.
        db = self.connect()
        populated_v38_database(db)
        tables = self.user_tables(db)
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        db.execute("PRAGMA foreign_keys = ON")
        migrate_schema(db)
        db.commit()
        self.assertTrue(database_schema_is_current(db))
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION
        )
        self.assertEqual(self.user_tables(db), list(V41_TABLES))
        self.assertEqual(self.table_rows(db, tables, columns), before)
        self.assertEqual(
            db.execute("SELECT count(*) FROM diary_day_marks").fetchone()[0], 0
        )
        # A same-build restart changes nothing.
        after = list(db.iterdump())
        migrate_schema(db)
        self.assertEqual(list(db.iterdump()), after)

    def test_day_marks_step_failing_leaves_v38_unchanged(self):
        assert_step_failure_leaves_unchanged(
            self,
            populated_v38_database,
            38,
            (
                "CREATE TABLE diary_day_marks",
                # The v40 and v41 steps run in the same upgrade (#4932, #5000).
                "ALTER TABLE nutrition_logs ADD COLUMN planned",
                "CREATE INDEX idx_nutrition_logs_planned",
                "CREATE TABLE pot_cooks",
                "ALTER TABLE nutrition_logs ADD COLUMN template_id",
                # The v42 step runs in the same upgrade (#5045).
                "ALTER TABLE nutrition_products ADD COLUMN saturated_fat_g",
            ),
        )

    def test_day_marks_table_checks_its_values(self):
        db = self.connect()
        populated_v38_database(db)
        migrate_schema(db)
        insert = "INSERT INTO diary_day_marks(day, mark, updated_at) VALUES (?, ?, ?)"
        good = ("2026-10-16", "exclude", STAMP)
        db.execute(insert, good)
        for row in (
            ("2026-10-17", "bad", STAMP),
            ("2026-10-17", None, STAMP),
            ("2026-10-17", "complete", None),
            ("16.10.2026", "complete", STAMP),
            ("2026-13-40", "complete", STAMP),
            ("2026-10-17T08:00", "complete", STAMP),
            ("", "complete", STAMP),
            good,
        ):
            with self.subTest(row=row), self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, row)

    def test_frozen_v39_shape_is_v38_after_its_day_marks_step(self):
        db = self.connect()
        populated_v39_database(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V39
        )

    def test_populated_v39_diary_keeps_every_row_and_marks_each_as_eaten(self):
        # #4932: v40 adds the draft mark; every stored meal is eaten (0) and keeps
        # every value, the day mark included.
        db = self.connect()
        populated_v39_database(db)
        tables = self.user_tables(db)
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        entries = db.execute("SELECT count(*) FROM nutrition_logs").fetchone()[0]
        self.assertGreater(entries, 0)
        db.execute("PRAGMA foreign_keys = ON")
        migrate_schema(db)
        db.commit()
        self.assertTrue(database_schema_is_current(db))
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION
        )
        self.assertEqual(self.user_tables(db), list(V41_TABLES))
        self.assertEqual(self.table_rows(db, tables, columns), before)
        self.assertEqual(
            [
                tuple(row)
                for row in db.execute("SELECT DISTINCT planned FROM nutrition_logs")
            ],
            [(0,)],
        )
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        # A same-build restart changes nothing.
        after = list(db.iterdump())
        migrate_schema(db)
        self.assertEqual(list(db.iterdump()), after)

    def test_planned_step_failing_leaves_v39_unchanged(self):
        assert_step_failure_leaves_unchanged(
            self,
            populated_v39_database,
            39,
            (
                "ALTER TABLE nutrition_logs ADD COLUMN planned",
                "CREATE INDEX idx_nutrition_logs_planned",
                # The v41 step runs in the same upgrade (#5000).
                "CREATE TABLE pot_cooks",
                "ALTER TABLE nutrition_logs ADD COLUMN template_id",
                # The v42 step runs in the same upgrade (#5045).
                "ALTER TABLE nutrition_products ADD COLUMN saturated_fat_g",
            ),
        )

    def test_frozen_v40_shape_is_v39_after_its_planned_step(self):
        db = self.connect()
        populated_v40_database(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V40
        )

    def test_populated_v40_diary_keeps_every_row_without_a_pot_link(self):
        # #5000: v41 adds the pot link and the empty cook table; every stored
        # entry, the draft included, keeps every value and links no pot.
        db = self.connect()
        populated_v40_database(db)
        tables = self.user_tables(db)
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        entries = db.execute("SELECT count(*) FROM nutrition_logs").fetchone()[0]
        self.assertGreater(entries, 1)
        db.execute("PRAGMA foreign_keys = ON")
        migrate_schema(db)
        db.commit()
        self.assertTrue(database_schema_is_current(db))
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION
        )
        self.assertEqual(self.user_tables(db), list(V41_TABLES))
        self.assertEqual(self.table_rows(db, tables, columns), before)
        self.assertEqual(
            [
                tuple(row)
                for row in db.execute(
                    "SELECT DISTINCT planned, template_id FROM nutrition_logs "
                    "ORDER BY planned"
                )
            ],
            [(0, None), (1, None)],
        )
        self.assertEqual(db.execute("SELECT count(*) FROM pot_cooks").fetchone()[0], 0)
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        # A same-build restart changes nothing.
        after = list(db.iterdump())
        migrate_schema(db)
        self.assertEqual(list(db.iterdump()), after)

    def test_pot_cook_step_failing_leaves_v40_unchanged(self):
        assert_step_failure_leaves_unchanged(
            self,
            populated_v40_database,
            40,
            (
                "CREATE TABLE pot_cooks",
                "ALTER TABLE nutrition_logs ADD COLUMN template_id",
                # The v42 step runs in the same upgrade (#5045).
                "ALTER TABLE nutrition_products ADD COLUMN saturated_fat_g",
            ),
        )

    def test_frozen_v41_shape_is_v40_after_its_pot_cook_step(self):
        db = self.connect()
        populated_v41_database(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V41
        )

    def test_populated_v41_products_keep_every_value_with_unknown_saturated_fat(
        self,
    ):
        # #5045: v42 adds a product's saturated fat; every stored product, own
        # and database food, keeps every value and its saturated fat is unknown.
        db = self.connect()
        populated_v41_database(db)
        tables = self.user_tables(db)
        columns = self.table_columns(db, tables)
        before = self.table_rows(db, tables, columns)
        products = db.execute("SELECT count(*) FROM nutrition_products").fetchone()[0]
        self.assertGreater(products, 1)
        db.execute("PRAGMA foreign_keys = ON")
        migrate_schema(db)
        db.commit()
        self.assertTrue(database_schema_is_current(db))
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION
        )
        self.assertEqual(self.user_tables(db), list(V41_TABLES))
        self.assertEqual(self.table_rows(db, tables, columns), before)
        self.assertEqual(
            [
                tuple(row)
                for row in db.execute(
                    "SELECT DISTINCT saturated_fat_g FROM nutrition_products"
                )
            ],
            [(None,)],
        )
        self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        # A same-build restart changes nothing.
        after = list(db.iterdump())
        migrate_schema(db)
        self.assertEqual(list(db.iterdump()), after)

    def test_saturated_fat_step_failing_leaves_v41_unchanged(self):
        assert_step_failure_leaves_unchanged(
            self,
            populated_v41_database,
            41,
            ("ALTER TABLE nutrition_products ADD COLUMN saturated_fat_g",),
        )

    def test_saturated_fat_column_takes_only_a_number_from_zero(self):
        db = self.connect()
        populated_v41_database(db)
        migrate_schema(db)
        update = "UPDATE nutrition_products SET saturated_fat_g = ?"
        for value in (0, 2.5, 100, None):
            db.execute(update, (value,))
        for value in (-0.1, "viel", b"x"):
            with self.subTest(value=value), self.assertRaises(sqlite3.IntegrityError):
                db.execute(update, (value,))

    def test_pot_cook_table_and_pot_link_check_their_values(self):
        db = self.connect()
        populated_v40_database(db)
        migrate_schema(db)
        insert = (
            "INSERT INTO pot_cooks(template_id, cooked_on, cooked_weight_g, updated_at) "
            "VALUES (?, ?, ?, ?)"
        )
        db.execute(insert, ("t-1", "2026-10-17", 2400, STAMP))
        db.execute(insert, ("t-2", "2026-10-17", 50000, STAMP))
        for row in (
            ("t-1", "2026-10-17", 2400, STAMP),
            ("", "2026-10-17", 2400, STAMP),
            ("x" * 65, "2026-10-17", 2400, STAMP),
            ("t-3", "2026-02-30", 2400, STAMP),
            ("t-3", "17.10.2026", 2400, STAMP),
            ("t-3", "2026-10-17", 0, STAMP),
            ("t-3", "2026-10-17", 50001, STAMP),
            ("t-3", "2026-10-17", "viel", STAMP),
            ("t-3", "2026-10-17", None, STAMP),
        ):
            with self.subTest(row=row), self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, row)
        link = "UPDATE nutrition_logs SET template_id = ? WHERE id = 'v39-meal'"
        for value in ("t-1", None):
            db.execute(link, (value,))
        for value in ("", "x" * 65):
            with self.subTest(link=value), self.assertRaises(sqlite3.IntegrityError):
                db.execute(link, (value,))

    def test_planned_column_takes_only_zero_or_one(self):
        db = self.connect()
        populated_v39_database(db)
        migrate_schema(db)
        update = "UPDATE nutrition_logs SET planned = ? WHERE id = 'v39-meal'"
        for value in (1, 0):
            db.execute(update, (value,))
        for value in (2, -1, None, "ja"):
            with self.subTest(value=value), self.assertRaises(sqlite3.IntegrityError):
                db.execute(update, (value,))

    def test_race_plan_table_checks_its_values(self):
        db = self.connect()
        populated_v36_database(db)
        migrate_schema(db)
        insert = (
            "INSERT INTO race_fuelling_plans(race_date, race_name, start_time, "
            "duration_s, target_carbs_g_per_h, items, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)"
        )
        good = ("2027-04-25", "Marathon", "09:30", 12600, 75, "[]", STAMP)
        db.execute(insert, good)
        items = "[" + ",".join(["{}"] * 61) + "]"
        for change in (
            {0: "2027-02-30"},
            {0: "25.04.2027"},
            {1: ""},
            {1: "x" * 201},
            {2: "9:30"},
            {2: "09:61"},
            {3: 0},
            {3: 86401},
            {4: -1},
            {4: 151},
            {5: "{}"},
            {5: "not json"},
            {5: items},
            {6: None},
        ):
            row = list(good)
            row[0] = "2027-04-26" if 0 not in change else row[0]
            for index, value in change.items():
                row[index] = value
            with self.subTest(change=change), self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, row)

    def test_frozen_v35_shape_is_v34_after_its_coach_conversation_step(self):
        db = self.connect()
        populated_v35_database(db)
        self.assertEqual(
            released_shape(database_schema_signature(db)), SHAPE_SCHEMA_V35
        )

    def test_populated_v35_training_goes_and_every_kept_row_stays(self):
        # #4866, athlete 2026-12-09: the training tables, their links, raw
        # records, metrics, key/value state and profile fields go; every other
        # row keeps every value. A restore runs with foreign keys on.
        db = self.connect()
        populated_v35_database(db)
        tables = self.user_tables(db, retired=True)
        self.assertEqual(
            sorted(tables),
            sorted({*V36_TABLES, *V36_DROPPED_TABLES} - {"garmin_activities"}),
        )
        before = self.table_rows(db, tables)
        db.execute("PRAGMA foreign_keys = ON")
        migrate_schema(db)
        db.commit()
        self.assertTrue(database_schema_is_current(db))
        self.assertEqual(
            db.execute("PRAGMA user_version").fetchone()[0], CURRENT_SCHEMA_VERSION
        )
        assert_training_retired(self, db, before)
        # The receipt keeps the id of its retired plan draft.
        self.assertEqual(
            db.execute(
                "SELECT artifact_id FROM coach_commands WHERE id = 'cmd-plan'"
            ).fetchone()[0],
            "draft-mcp",
        )

    def test_garmin_activity_feed_table_takes_one_summary_per_activity(self):
        db = self.connect()
        populated_v35_database(db)
        migrate_schema(db)
        insert = (
            "INSERT INTO garmin_activities(garmin_activity_id, started_at, "
            "started_at_local, local_date, sport, moving_duration_s, high_zone_s, "
            "fetched_at) VALUES (?, ?, '2026-10-16T09:00:00', ?, ?, 3600, 600, ?)"
        )
        db.execute(insert, ("1001", STAMP, "2026-10-16", "running", STAMP))
        for row in (
            ("1001", STAMP, "2026-10-16", "cycling", STAMP),
            ("", STAMP, "2026-10-16", "running", STAMP),
            ("1002", None, "2026-10-16", "running", STAMP),
            ("1003", STAMP, None, "running", STAMP),
            ("1004", STAMP, "2026-10-16", "", STAMP),
            ("1005", STAMP, "2026-10-16", "running", None),
        ):
            with self.subTest(row=row), self.assertRaises(sqlite3.IntegrityError):
                db.execute(insert, row)
        self.assertIn(
            "idx_garmin_activities_local_date",
            {row[0] for row in db.execute("SELECT name FROM sqlite_master")},
        )

    def test_training_step_failing_at_any_point_leaves_v35_unchanged(self):
        # After every statement of the step, and at the final validation.
        assert_step_failure_leaves_unchanged(
            self,
            populated_v35_database,
            35,
            (
                "ALTER TABLE coach_commands RENAME",
                "CREATE TABLE coach_commands",
                "INSERT INTO coach_commands(",
                "DROP TABLE coach_commands_v35",
                *(f"DROP TABLE {table}" for table in migrations._V36_RETIRED_TABLES),
                "CREATE TABLE garmin_activities",
                "CREATE INDEX idx_garmin_activities_local_date",
                "DELETE FROM kv WHERE key = ?",
                "DELETE FROM kv WHERE substr(key",
                "DELETE FROM kv WHERE substr(key, 1, ?) = ? AND",
                "DELETE FROM provider_records",
                "DELETE FROM remote_links",
                "DELETE FROM observations",
                "UPDATE nutrition_logs",
                "UPDATE kv SET value = ? WHERE key = 'provider_credentials'",
                "UPDATE kv SET value = ? WHERE key = 'garmin_state'",
                "UPDATE kv SET value = ? WHERE key = 'profile'",
            ),
        )

    def test_retired_table_order_drops_children_first_and_names_the_plan(self):
        self.assertEqual(
            sorted(migrations._V36_RETIRED_TABLES), sorted(V36_DROPPED_TABLES)
        )
        db = self.connect()
        populated_v35_database(db)
        order = migrations._V36_RETIRED_TABLES
        for table in order:
            for reference in db.execute(f"PRAGMA foreign_key_list({table})"):
                if reference[2] != table:
                    with self.subTest(table=table, references=reference[2]):
                        self.assertLess(order.index(table), order.index(reference[2]))

    def test_populated_baseline_reaches_v36_with_foreign_keys_on(self):
        # A restored baseline backup is upgraded with foreign keys on: its
        # session, detail sets and laps go in an order every check accepts.
        db = self.connect()
        populated_baseline_database(db)
        db.execute("PRAGMA foreign_keys = ON")
        migrate_schema(db)
        db.commit()
        self.assertTrue(database_schema_is_current(db))
        self.assertEqual(self.user_tables(db, retired=True), list(V41_TABLES))
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_populated_v28_database_gains_an_empty_location_with_every_row(self):
        db = self.connect()
        populated_v28_database(db)
        tables = self.user_tables(db)
        columns = {
            table: [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            for table in tables
        }
        before = self.table_rows(db, tables, columns)
        upgrade_to_v35(self, db)
        self.assertEqual(self.user_tables(db), sorted([*tables, "session_curves"]))
        self.assertEqual(self.table_rows(db, tables, columns), before)
        assert_device_workout_columns_empty(self, db)
        self.assertEqual(
            [tuple(row) for row in db.execute("SELECT id, location FROM competitions")],
            [("race-1", "")],
        )
        db.execute("UPDATE competitions SET location = 'Berlin' WHERE id = 'race-1'")
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute(
                "UPDATE competitions SET location = ? WHERE id = 'race-1'", ("x" * 201,)
            )
        with self.assertRaises(sqlite3.IntegrityError):
            db.execute("UPDATE competitions SET location = NULL WHERE id = 'race-1'")

    def test_version_and_shape_must_belong_together(self):
        previous = self.connect()
        previous_shape_database(previous)
        with registered_previous_shape(previous):
            current = self.current_database()
            current.execute(f"PRAGMA user_version = {PREVIOUS_VERSION}")
            current.commit()
            self.assert_rejected_unchanged(current)
            previous.execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION}")
            previous.commit()
            self.assert_rejected_unchanged(previous)

    @unittest.skipIf(
        cipher_backend is None, "SQLCipher requires the Docker runtime on Windows"
    )
    def test_encrypted_current_database_reopens_with_same_key(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "encrypted.db"
            options = {
                "backend": cipher_backend,
                "password": "synthetic-migration-test-key",
                "configure": configure_cipher,
            }
            manager = temp_database(self, path=path, **options)
            try:
                with manager.unit_of_work() as db:
                    initialize_schema(db)
                    migrate_schema(db)
            finally:
                manager.close()
            reopened = temp_database(self, path=path, **options)
            try:
                with reopened.unit_of_work() as db:
                    migrate_schema(db)
                    self.assertTrue(database_schema_is_current(db))
                    self.assertEqual(
                        db.execute("PRAGMA cipher_integrity_check").fetchall(), []
                    )
            finally:
                reopened.close()
            self.assertNotEqual(path.read_bytes()[:16], b"SQLite format 3\x00")

    @unittest.skipIf(
        cipher_backend is None, "SQLCipher requires the Docker runtime on Windows"
    )
    def test_encrypted_released_database_upgrades_and_restarts_with_its_rows(self):
        for populate in (
            populated_v27_database,
            populated_v28_database,
            populated_v29_database,
            populated_v30_database,
            populated_v31_database,
            populated_v32_database,
            populated_v33_database,
            populated_v34_database,
            populated_v35_database,
            populated_v36_database,
            populated_v37_database,
            populated_v38_database,
            populated_v39_database,
            populated_v40_database,
            populated_v41_database,
        ):
            with self.subTest(populate=populate.__name__):
                self.assert_encrypted_upgrade(populate)

    def assert_encrypted_upgrade(self, populate):
        password = "synthetic-migration-test-key"
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "encrypted-released.db"
            db = cipher_backend.connect(str(path))
            db.row_factory = cipher_backend.Row
            try:
                configure_cipher(db, password)
                populate(db)
                tables = self.user_tables(db)
                columns = {
                    table: [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
                    for table in tables
                }
                before = self.table_rows(db, tables, columns)
            finally:
                db.close()
            options = {
                "backend": cipher_backend,
                "password": password,
                "configure": configure_cipher,
            }
            # The v35 step rewrites the receipts of a v34 database (#4404); the
            # v36 step drops the training tables and deletes their state (#4866).
            rewritten = (
                {"coach_commands"} if populate is populated_v34_database else set()
            )
            kept = [
                table
                for table in tables
                if table in V36_UNCHANGED_TABLES and table not in rewritten
            ]
            for _start in range(2):
                manager = temp_database(self, path=path, **options)
                try:
                    with manager.unit_of_work() as db:
                        migrate_schema(db)
                        self.assertTrue(database_schema_is_current(db))
                        after = self.table_rows(db, kept, columns)
                        for table in kept:
                            self.assertEqual(
                                sorted(after[table]), sorted(before[table]), table
                            )
                        if populate is populated_v35_database:
                            assert_training_retired(self, db, before)
                        self.assertEqual(
                            db.execute("PRAGMA cipher_integrity_check").fetchall(), []
                        )
                finally:
                    manager.close()
            self.assertNotEqual(path.read_bytes()[:16], b"SQLite format 3\x00")


if __name__ == "__main__":
    if "--write" in sys.argv:
        before, rest = SCHEMA_REFERENCE.read_text(encoding="utf-8").split(
            REFERENCE_BEGIN, 1
        )
        SCHEMA_REFERENCE.write_text(
            before
            + REFERENCE_BEGIN
            + schema_reference()
            + REFERENCE_END
            + rest.split(REFERENCE_END, 1)[1],
            encoding="utf-8",
            newline="\n",
        )
    else:
        unittest.main()
