import json
import sqlite3
import unittest
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from nutrition_service_support import build_nutrition_services
from support import temp_database

from backend import change_history
from backend.athlete.profile import DEFAULT_PROFILE, DEFAULT_TIMEZONE
from backend.errors import AppError
from backend.history.undo_service import HistoryUndoService

# #3497: each entity's audit projection fields as first released, before any
# later generation. A field added to a projection must be listed in a new
# _FIELDS_ADDED_TO_AUDIT generation, so rows hashed without it stay undoable;
# a new entity type is recorded here deliberately.
RELEASED_AUDIT_FIELDS = {
    "activity_feedback": frozenset(["rows"]),
    "activity_session": frozenset(["sessions"]),
    # #3640: an entered weight or body fat of one day.
    "body_entry": frozenset(["date", "value"]),
    "first_threshold": frozenset(["date", "sport", "value", "origin"]),
    "checkin": frozenset(
        [
            "availability_notes",
            "available_minutes",
            "checkin_date",
            "day_form",
            "day_status",
            "illness",
            "motivation",
            "notes",
            "pain",
            "session_rpe",
            "soreness",
            "stress",
            "tag_answers",
        ]
    ),
    "competition": frozenset(
        [
            "category",
            "course_profile",
            "description",
            "distance",
            "environment",
            "event_date",
            "id",
            "name",
            "notes",
            "planned_duration_s",
            "priority",
            "sport",
            "sport_detail",
            "starts_at_local",
            "sync_state",
            "target",
        ]
    ),
    "equipment": frozenset(
        [
            "environment",
            "id",
            "initial_distance_km",
            "initial_hours",
            "kind",
            "lifetime_target_km",
            "lifetime_target_source",
            "maintenance_hours",
            "maintenance_km",
            "name",
            "parent_id",
            "parent_pending",
            "sport",
            "sport_pending",
            "start_date",
            "status",
        ]
    ),
    "equipment_assignment": frozenset(["activity_id", "equipment_id"]),
    "equipment_maintenance": frozenset(
        ["date", "distance_km", "equipment_id", "id", "notes"]
    ),
    "equipment_planned": frozenset(["equipment_id", "planned_unit_id"]),
    "equipment_rule": frozenset(["history", "kind", "revision"]),
    "equipment_rule_apply": frozenset(
        ["applied_at", "equipment_id", "kind", "operation_id"]
    ),
    "food_database_entry": frozenset(
        [
            "basis_amount",
            "basis_unit",
            "carbs_g",
            "fat_g",
            "fiber_g",
            "id",
            "kcal",
            "protein_g",
            "salt_g",
            "sugar_g",
        ]
    ),
    # #4676: the confirmed caffeine line of a race plan.
    "race_caffeine": frozenset(["doses", "mg_per_kg", "weight_kg"]),
    # #4913: the race fuelling plan of one race day.
    "race_fuelling_plan": frozenset(
        [
            "duration_s",
            "items",
            "race_date",
            "race_name",
            "start_time",
            "target_carbs_g_per_h",
        ]
    ),
    # #4925: the gut tolerance of one fuelled session.
    "session_tolerance": frozenset(["date", "mark", "symptoms"]),
    # #4922: the athlete's mark of one diary day.
    "diary_day_mark": frozenset(["date", "mark"]),
    # #5000: the cook of one saved pot.
    "pot_cook": frozenset(["cooked_on", "cooked_weight_g"]),
    "metric_export": frozenset(
        [
            "body_fat",
            "ftp",
            "max_hr",
            "resting_hr",
            "run_ftp",
            "threshold_hr",
            "threshold_pace",
            "weight",
        ]
    ),
    "nutrition_entry": frozenset(
        [
            "carbs_g",
            "description",
            "fat_g",
            "id",
            "kcal",
            "logged_at",
            "logged_time_known",
            "meal_date",
            "meal_type",
            "nutrition_basis",
            "protein_g",
            "source",
        ]
    ),
    "nutrition_product": frozenset(
        [
            "barcode",
            "basis_amount",
            "basis_unit",
            "brand",
            "carbs_g",
            "external_id",
            "extraction_confidence",
            "fat_g",
            "fiber_g",
            "id",
            "kcal",
            "name",
            "protein_g",
            "provenance",
            "salt_g",
            "source",
            "source_url",
            "status",
            "sugar_g",
        ]
    ),
    "nutrition_product_cleanup": frozenset(
        ["days", "operation_id", "products", "removed_at"]
    ),
    "nutrition_product_reprice": frozenset(
        ["entries", "operation_id", "product_id", "repriced_at"]
    ),
    "nutrition_template": frozenset(
        [
            "carbs_g",
            "description",
            "fat_g",
            "id",
            "kcal",
            "meal_type",
            "meal_type_explicit",
            "name",
            "nutrition_basis",
            "protein_g",
            "source",
        ]
    ),
    "planned_unit": frozenset(
        [
            "archived",
            "date",
            "description",
            "duration_minutes",
            "environment",
            "id",
            "local_deleted",
            "name",
            "origin",
            "plan_id",
            "plan_name",
            "planned_duration_s",
            "rationale",
            "remote_event_category",
            "remote_event_external_id",
            "remote_event_id",
            "source",
            "sport",
            "sport_detail",
            "sync_status",
            "target",
            "type",
        ]
    ),
    "profile": frozenset(
        [
            "body_fat_pct",
            "coaching_style",
            "goals",
            "height_cm",
            "name",
            "timezone",
            "weight_kg",
        ]
    ),
    "training_plan": frozenset(
        ["end_date", "goal", "id", "name", "start_date", "status"]
    ),
    "workout_library": frozenset(
        [
            "archived",
            "date",
            "description",
            "duration_minutes",
            "environment",
            "id",
            "local_marked",
            "name",
            "plan_id",
            "plan_name",
            "planned_duration_s",
            "private_calendar_adjustment",
            "rationale",
            "source",
            "sport",
            "sport_detail",
            "sync_status",
            "target",
            "type",
        ]
    ),
    "zone_configuration": frozenset(
        [
            "environment",
            "limits",
            "maximum",
            "metric",
            "percent_limits",
            "sport",
            "threshold",
            "valid_from",
        ]
    ),
}


class ChangeHistoryTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            "CREATE TABLE change_history ("
            "id TEXT PRIMARY KEY, entity_type TEXT, entity_id TEXT, action TEXT, "
            "source TEXT, created_at TEXT, before_hash TEXT, after_hash TEXT, diff TEXT)"
        )

    def tearDown(self):
        self.db.close()

    def test_projection_keeps_allowlisted_bounded_fields_only(self):
        projected = change_history.audit_projection(
            "profile",
            {
                "name": "Ada",
                "goals": "Gewicht halten",
                "weather_location": "Münster",
                "secret": "never retained",
                "notes": "x" * 5000,
            },
        )
        self.assertEqual(projected, {"name": "Ada", "goals": "Gewicht halten"})

    def test_entity_changes_reads_one_type_since_a_time_oldest_first(self):
        # #5006: the diary's rows with their changed fields, one bounded read.
        for entity, at, diff in (
            (
                "e2",
                "2026-12-02T08:00:00+00:00",
                '{"fields":{"kcal":{"before":1,"after":2}}}',
            ),
            (
                "e1",
                "2026-12-01T08:00:00+00:00",
                '{"fields":{"planned":{"before":null,"after":true}}}',
            ),
            ("e0", "2026-11-01T08:00:00+00:00", "{}"),
            ("bad", "2026-12-03T08:00:00+00:00", "not json"),
        ):
            self.db.execute(
                "INSERT INTO change_history VALUES (?, 'nutrition_entry', ?, 'update', "
                "'local', ?, 'a', 'b', ?)",
                (f"id-{entity}", entity, at, diff),
            )  # fmt: skip
        self.db.execute(
            "INSERT INTO change_history VALUES ('p', 'profile', 'profile', 'update', "
            "'local', '2026-12-02T09:00:00+00:00', 'a', 'b', '{}')"
        )
        found = change_history.entity_changes(
            self.db, "nutrition_entry", "2026-12-01T00:00:00+00:00"
        )
        self.assertEqual(["e1", "e2", "bad"], [row["entity_id"] for row in found])
        self.assertEqual(
            {"planned": {"before": None, "after": True}}, found[0]["fields"]
        )
        self.assertEqual({}, found[2]["fields"])
        self.assertEqual("2026-12-01T08:00:00+00:00", found[0]["created_at"])

    def test_record_change_persists_hashes_and_private_diff(self):
        record = change_history.record_change(
            self.db,
            "profile",
            "profile",
            "update",
            {"name": "Before", "secret": "old"},
            {"name": "After", "secret": "new"},
        )
        self.assertIsNotNone(record)
        row = dict(self.db.execute("SELECT * FROM change_history").fetchone())
        self.assertEqual(
            json.loads(row["diff"])["fields"]["name"],
            {
                "before": "Before",
                "after": "After",
            },
        )
        self.assertNotIn("secret", row["diff"])
        self.assertEqual(row["before_hash"], record["before_hash"])
        self.assertEqual(row["source"], "local")

    def test_a_coach_collection_stamps_the_default_source_only(self):
        # #3954: the history view tells a Coach change from the app's own.
        with change_history.collect_changes("coach"):
            for action, source in (("create", "local"), ("undo", "undo")):
                change_history.record_change(
                    self.db,
                    "profile",
                    action,
                    action,
                    {"name": "a"},
                    {"name": "b"},
                    source=source,
                )
        change_history.record_change(
            self.db, "profile", "x", "update", {}, {"name": "c"}
        )
        sources = [
            row["source"]
            for row in self.db.execute(
                "SELECT source FROM change_history ORDER BY created_at"
            )
        ]
        self.assertEqual(sources, ["coach", "undo", "local"])

    def test_an_mcp_collection_stamps_every_source_it_records(self):
        # #4432: a service's own source (an adaptive replan, a replacement)
        # never hides that an MCP call wrote the record.
        with change_history.collect_changes("mcp:a1b2c3d4"):
            for index, source in enumerate(("adaptive_replan", "coach_replacement")):
                change_history.record_change(
                    self.db,
                    "profile",
                    str(index),
                    "update",
                    {"name": "a"},
                    {"name": f"b{index}"},
                    source=source,
                )
        sources = {
            row["source"]
            for row in self.db.execute("SELECT source FROM change_history")
        }
        self.assertEqual(sources, {"mcp:a1b2c3d4"})

    def test_earlier_profile_body_fat_values_are_dated_measurements(self):
        # #3477: each saved profile body fat counts as an entered measurement
        # on the athlete-local day of its save (#3617); text and out-of-range
        # values do not. Without a stored profile the default zone applies.
        from backend.athlete.profile import profile_body_fat_history

        for before, after in (
            ("", "18,5"),
            ("18,5", "abc"),
            ("abc", "95"),
            ("95", "17"),
        ):
            change_history.record_change(
                self.db, "profile", "profile", "update",
                {"body_fat_pct": before}, {"body_fat_pct": after},
            )  # fmt: skip
        today = datetime.now(ZoneInfo(DEFAULT_TIMEZONE)).date()
        self.assertEqual(
            {today: 17.0},
            profile_body_fat_history(self.db, today - timedelta(days=180)),
        )
        self.assertEqual(
            [("18,5"), ("abc"), ("95"), ("17")],
            [
                value
                for _at, value in change_history.field_values(
                    self.db, "profile", "body_fat_pct", "2000-01-01"
                )
            ],
        )
        self.assertEqual(
            {}, profile_body_fat_history(self.db, today + timedelta(days=1))
        )

    def test_earlier_profile_weights_are_dated_app_weigh_ins(self):
        # #3557: each saved profile weight is a weigh-in of the athlete-local
        # day of its save (#3617), 30 to 300 kg; text and out-of-range values
        # do not count.
        from backend.athlete.profile import profile_weight_history

        for before, after in (
            ("", "82,4"),
            ("82,4", "abc"),
            ("abc", "29"),
            ("29", "81.9"),
        ):
            change_history.record_change(
                self.db, "profile", "profile", "update",
                {"weight_kg": before}, {"weight_kg": after},
            )  # fmt: skip
        today = datetime.now(ZoneInfo(DEFAULT_TIMEZONE)).date()
        self.assertEqual(
            {today: 81.9}, profile_weight_history(self.db, today - timedelta(days=1))
        )

    def test_profile_history_dates_a_save_by_the_athletes_local_day(self):
        # #3617 item 5: a save at 20:00 UTC on 18 November is the 19th in
        # Auckland (UTC+13), and a save at 10:30 UTC on the 18th, before
        # Auckland's midnight of the 19th, is left out from the 19th on.
        from backend.athlete.profile import profile_weight_history

        self.db.execute("CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT)")
        self.db.execute(
            "INSERT INTO kv VALUES ('profile', ?)",
            (json.dumps({"timezone": "Pacific/Auckland"}),),
        )
        for row_id, at, kg in (
            ("a", "2026-11-18T10:30:00+00:00", "81"),
            ("b", "2026-11-18T20:00:00+00:00", "80"),
        ):
            self.db.execute(
                "INSERT INTO change_history VALUES (?, 'profile', 'profile', "
                "'update', 'api', ?, '', '', ?)",
                (row_id, at, json.dumps({"fields": {"weight_kg": {"after": kg}}})),
            )  # fmt: skip
        self.assertEqual(
            {date(2026, 11, 18): 81.0, date(2026, 11, 19): 80.0},
            profile_weight_history(self.db, date(2026, 11, 18)),
        )
        self.assertEqual(
            {date(2026, 11, 19): 80.0},
            profile_weight_history(self.db, date(2026, 11, 19)),
        )

    def test_unchanged_record_is_skipped_but_undo_is_retained(self):
        value = {"name": "Same"}
        self.assertIsNone(
            change_history.record_change(
                self.db, "profile", "profile", "update", value, value
            )
        )
        self.assertIsNotNone(
            change_history.record_change(
                self.db, "profile", "profile", "undo", value, value
            )
        )

    def test_cleanup_and_capacity_preserve_bounds(self):
        old = (datetime.now(UTC) - timedelta(days=181)).isoformat()
        self.db.execute(
            "INSERT INTO change_history VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("old", "profile", "profile", "update", "local", old, "a", "b", "{}"),
        )
        change_history.cleanup(self.db)
        self.assertIsNone(
            self.db.execute("SELECT id FROM change_history WHERE id='old'").fetchone()
        )
        with self.assertRaises(AppError) as raised:
            change_history.reserve_capacity(self.db, change_history.MAX_ROWS + 1)
        self.assertEqual(raised.exception.reason, "change_history_limit")
        # A full history plus one recorded change stays at the cap (#2134).
        recent = datetime.now(UTC) - timedelta(days=1)
        self.db.executemany(
            "INSERT INTO change_history VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    f"row-{index}",
                    "profile",
                    "profile",
                    "update",
                    "local",
                    (recent + timedelta(seconds=index)).isoformat(),
                    "a",
                    "b",
                    "{}",
                )
                for index in range(change_history.MAX_ROWS)
            ],
        )
        change_history.record_change(
            self.db, "profile", "profile", "update", {"name": "A"}, {"name": "B"}
        )
        count = self.db.execute("SELECT COUNT(*) FROM change_history").fetchone()[0]
        self.assertEqual(count, change_history.MAX_ROWS)

    def test_public_view_never_exposes_diff_values(self):
        row = {
            "id": "one",
            "entity_type": "profile",
            "entity_id": "profile",
            "action": "update",
            "source": "local",
            "created_at": "2026-09-20T00:00:00+00:00",
            "before_hash": "before",
            "after_hash": "after",
            "diff": json.dumps(
                {
                    "fields": {
                        "name": {"before": "Ada", "after": "Grace"},
                        "unsafe-field": {"before": "x", "after": "y"},
                    },
                    "before_present": True,
                    "after_present": True,
                }
            ),
        }
        view = change_history.public_view(row)
        self.assertEqual(view["diff"]["fields"], {"name": {"changed": True}})
        self.assertNotIn("Ada", json.dumps(view))
        self.assertEqual(view["remote_sync"], "local_only")

    def test_every_persisted_profile_field_is_audited(self):
        self.assertLessEqual(set(DEFAULT_PROFILE), change_history.PROFILE_FIELDS)

    def test_each_profile_field_alone_records_a_restorable_change(self):
        for field in DEFAULT_PROFILE:
            with self.subTest(field=field):
                before = dict(DEFAULT_PROFILE)
                after = {
                    **before,
                    field: "7.5" if field == "sleep_target_hours" else "x",
                }
                record = change_history.record_change(
                    self.db, "profile", "profile", "update", before, after
                )
                self.assertIsNotNone(record)
                fields = json.loads(record["diff"])["fields"]
                self.assertEqual(
                    fields,
                    {field: {"before": before[field], "after": after[field]}},
                )

    def test_planned_unit_time_only_edit_is_recorded(self):
        before = {
            "id": "u1",
            "date": "2026-09-21",
            "starts_at_local": "2026-09-21T10:00:00",
        }
        after = {**before, "starts_at_local": "2026-09-21T08:30:00"}
        record = change_history.record_change(
            self.db, "planned_unit", "u1", "update", before, after
        )
        self.assertIsNotNone(record)
        self.assertEqual(
            list(json.loads(record["diff"])["fields"]), ["starts_at_local"]
        )

    def test_a_stored_food_change_recorded_before_its_origin_marks_stays_undoable(
        self,
    ):
        value = {"id": "off:1", "basis_amount": 100, "salt_g": 0.4, "filled_fields": {}}
        recorded = {key: item for key, item in value.items() if key != "filled_fields"}
        self.assertIn(
            change_history.audit_hash(recorded),
            change_history.accepted_audit_hashes("food_database_entry", value),
        )

    def test_planning_field_names_before_schema_v16_are_not_translated(self):
        # Schema v21 is the baseline (#1798): history rows written under the
        # former Intervals.icu names are neither matched nor renamed.
        value = {
            "id": "u1",
            "name": "Lauf",
            "starts_at_local": "2026-09-21T10:00:00",
            "planned_duration_s": 3600,
        }
        recorded = {
            "id": "u1",
            "name": "Lauf",
            "start_date_local": "2026-09-21T10:00:00",
            "moving_time": 3600,
        }
        self.assertEqual(
            change_history.accepted_audit_hashes("planned_unit", value),
            {
                change_history.audit_hash(value),
                change_history.audit_hash(
                    {"id": "u1", "name": "Lauf", "planned_duration_s": 3600}
                ),
            },
        )
        self.assertNotIn(
            change_history.audit_hash(recorded),
            change_history.accepted_audit_hashes("planned_unit", value),
        )
        row = {
            "id": "change-1",
            "entity_type": "planned_unit",
            "entity_id": "u1",
            "action": "update",
            "source": "local",
            "created_at": "2026-09-21T08:00:00+00:00",
            "before_hash": "a" * 64,
            "after_hash": "b" * 64,
            "diff": json.dumps(
                {
                    "fields": {
                        "start_date_local": {"before": "x", "after": "y"},
                        "name": {"before": "a", "after": "b"},
                    },
                    "before_present": True,
                    "after_present": True,
                }
            ),
        }
        self.assertEqual(
            change_history.public_view(row)["diff"]["fields"],
            {"start_date_local": {"changed": True}, "name": {"changed": True}},
        )

    def test_public_view_skips_fields_that_are_not_an_object(self):
        for diff in ({"fields": ["name"]}, {"fields": "name"}):
            with self.subTest(diff=diff):
                row = {
                    "id": "change-1",
                    "entity_type": "planned_unit",
                    "entity_id": "u1",
                    "action": "update",
                    "source": "local",
                    "created_at": "2026-09-21T08:00:00+00:00",
                    "before_hash": "a" * 64,
                    "after_hash": "b" * 64,
                    "diff": json.dumps(diff),
                }
                self.assertEqual(change_history.public_view(row)["diff"]["fields"], {})

    def test_legacy_hash_matches_projection_without_added_fields(self):
        value = {"name": "Ada", "sleep_target_hours": "7.5"}
        legacy = {"name": "Ada"}
        accepted = change_history.accepted_audit_hashes("profile", value)
        self.assertEqual(
            accepted,
            {
                change_history.audit_hash(value),
                change_history.audit_hash(legacy),
                # Released rows also carried the empty retired weekly plan.
                change_history.audit_hash({**value, "weekly_plan": ""}),
                change_history.audit_hash({**legacy, "weekly_plan": ""}),
            },
        )
        self.assertEqual(
            change_history.accepted_audit_hashes("profile", legacy),
            {
                change_history.audit_hash(legacy),
                change_history.audit_hash({**legacy, "weekly_plan": ""}),
            },
        )
        self.assertEqual(
            change_history.accepted_audit_hashes("competition", value),
            {change_history.audit_hash(value)},
        )
        # A competition recorded before schema v29 had no location (#2803).
        self.assertEqual(
            change_history.accepted_audit_hashes(
                "competition", {**value, "location": ""}
            ),
            {
                change_history.audit_hash({**value, "location": ""}),
                change_history.audit_hash(value),
            },
        )

    def test_each_released_profile_generation_stays_matchable(self):
        value = {
            "name": "Ada",
            "sleep_target_hours": "7.5",
            "preferred_source_body": "garmin",
        }
        # Rows of released versions carried the empty retired weekly plan.
        released = {**value, "weekly_plan": ""}
        before_source = {
            key: item for key, item in value.items() if key != "preferred_source_body"
        }
        accepted = change_history.accepted_audit_hashes("profile", value)
        for generation in (
            value,
            released,
            before_source,
            {**before_source, "weekly_plan": ""},
            {"name": "Ada"},
        ):
            with self.subTest(generation=sorted(generation)):
                self.assertIn(change_history.audit_hash(generation), accepted)
        # A retired plan with content never matches the current projection.
        self.assertNotIn(
            change_history.audit_hash({**value, "weekly_plan": "{}"}), accepted
        )
        self.assertNotIn(
            "weekly_plan", change_history.audit_projection_fields("profile")
        )

    def test_every_added_audit_field_is_a_registered_generation(self):
        added = change_history._FIELDS_ADDED_TO_AUDIT
        self.assertEqual(set(RELEASED_AUDIT_FIELDS), change_history.ENTITY_TYPES)
        for entity, released in RELEASED_AUDIT_FIELDS.items():
            generations = {f for gen in added.get(entity, ()) for f in gen}
            with self.subTest(entity):
                self.assertEqual(
                    set(),
                    change_history.audit_projection_fields(entity)
                    - released
                    - generations,
                    "a new audit field needs a _FIELDS_ADDED_TO_AUDIT generation",
                )

    def test_a_profile_row_hashed_before_the_birth_year_stays_undoable(self):
        # #3099: rows of 2.1.10-2.1.14 carry every field up to the sex but no
        # birth year; the current projection adds it, empty.
        before = {"name": "Ada", "sex": "male"}
        value = change_history.audit_projection("profile", {**before, "birth_year": ""})
        self.assertIn("birth_year", change_history.audit_projection_fields("profile"))
        self.assertIn(
            change_history.audit_hash(before),
            change_history.accepted_audit_hashes("profile", value),
        )

    def test_a_checkin_recorded_before_complaints_stays_undoable(self):
        # #3766: check-in rows recorded before the structured complaints carry no
        # complaints field; the current projection with complaints still accepts them.
        before = {"checkin_date": "2026-11-17", "soreness": 3, "pain": "Knie"}
        complaint = [{"area": "knee", "side": "left", "severity": 3}]
        value = change_history.audit_projection(
            "checkin", {**before, "complaints": complaint}
        )
        self.assertIn("complaints", change_history.audit_projection_fields("checkin"))
        self.assertIn(
            change_history.audit_hash(
                change_history.audit_projection("checkin", before)
            ),
            change_history.accepted_audit_hashes("checkin", value),
        )

    def test_a_diary_row_recorded_before_schema_v32_stays_undoable(self):
        # #3234: rows before v32 carry no volume and no session; the current
        # projection adds both, empty.
        before = {
            "id": "log",
            "meal_type": "snack",
            "kcal": 100,
            "estimate_uncertain": False,
        }
        value = change_history.audit_projection(
            "nutrition_entry", {**before, "volume_ml": None, "session_id": None}
        )
        fields = change_history.audit_projection_fields("nutrition_entry")
        self.assertTrue({"volume_ml", "session_id"} <= set(fields))
        self.assertIn(
            change_history.audit_hash(before),
            change_history.accepted_audit_hashes("nutrition_entry", value),
        )

    def test_a_product_change_recorded_before_schema_v33_stays_undoable(self):
        # #3452: rows before v33 carry no sizes; the current projection adds
        # all four, empty.
        before = {"id": "prod", "name": "Skyr", "basis_amount": 100, "basis_unit": "g"}
        sizes = ("portion_amount", "portion_unit", "package_amount", "package_unit")
        value = change_history.audit_projection(
            "nutrition_product", {**before, **dict.fromkeys(sizes)}
        )
        self.assertTrue(
            set(sizes)
            <= set(change_history.audit_projection_fields("nutrition_product"))
        )
        self.assertIn(
            change_history.audit_hash(before),
            change_history.accepted_audit_hashes("nutrition_product", value),
        )

    def test_a_product_change_recorded_before_caffeine_stays_undoable(self):
        # #4930: rows of the size generation carry no caffeine; the current
        # projection adds it, empty.
        before = {"id": "prod", "name": "Gel", "basis_amount": 100, "basis_unit": "g"}
        sizes = dict.fromkeys(
            ("portion_amount", "portion_unit", "package_amount", "package_unit")
        )
        value = change_history.audit_projection(
            "nutrition_product", {**before, **sizes, "caffeine_mg": None}
        )
        self.assertIn(
            "caffeine_mg", change_history.audit_projection_fields("nutrition_product")
        )
        self.assertIn(
            change_history.audit_hash({**before, **sizes}),
            change_history.accepted_audit_hashes("nutrition_product", value),
        )

    def test_changes_recorded_before_saturated_fat_stay_undoable_until_it_is_set(self):
        # #5045: rows of 3.0.21 and before carry no saturated fat. A product or
        # stored food still matches them while it holds none; a value set on
        # a product ends the match, as its basis may have moved since.
        food = {"id": "off:1", "basis_amount": 100, "basis_unit": "g", "kcal": 50}
        product = {"id": "p", "name": "Gel", "basis_amount": 100, "basis_unit": "g"}
        for entity, before in (
            ("nutrition_product", product),
            ("food_database_entry", food),
        ):
            with self.subTest(entity=entity):
                self.assertIn(
                    "saturated_fat_g", change_history.audit_projection_fields(entity)
                )
                value = change_history.audit_projection(
                    entity, {**before, "saturated_fat_g": None}
                )
                self.assertIn(
                    change_history.audit_hash(before),
                    change_history.accepted_audit_hashes(entity, value),
                )
        set_value = change_history.audit_projection(
            "nutrition_product", {**product, "saturated_fat_g": 1.5}
        )
        self.assertNotIn(
            change_history.audit_hash(product),
            change_history.accepted_audit_hashes("nutrition_product", set_value),
        )

    def test_undoing_an_old_basis_change_after_new_sizes_is_stale(self):
        # A pre-v33 row changed the basis to ml; a portion in ml was set since.
        # Its legacy hash still matches, but undo would strand the portion.
        manager = temp_database(self, schema=True)
        now = datetime(2026, 11, 18, 8, tzinfo=UTC)
        catalog = build_nutrition_services(manager, now.isoformat, lambda: now)[
            1
        ].product_catalog
        product = catalog.save_product(
            {"name": "Skyr", "basis_amount": 100, "basis_unit": "ml", "kcal": 63}
        )
        catalog.update_product(
            product["id"], {"portion_amount": 150, "portion_unit": "ml"}
        )
        with manager.unit_of_work() as db, self.assertRaises(AppError) as caught:
            current, _projection = catalog.current(db, product["id"])
            catalog.restore_in_transaction(
                db, product["id"], current, {"basis_unit": "g"}
            )
        self.assertEqual(
            (caught.exception.status, caught.exception.reason),
            (409, "nutrition_product_changed_since"),
        )
        stored = catalog.get_product(product["id"])
        self.assertEqual(
            (stored["basis_unit"], stored["portion_amount"], stored["portion_unit"]),
            ("ml", 150.0, "ml"),
        )

    def test_undoing_an_old_basis_change_after_caffeine_is_stale(self):
        # #4930: a row recorded before caffeine matches while the product has
        # none; once a caffeine per basis is set, its undo would leave that
        # value on the other basis, so the row goes stale (409).
        manager = temp_database(self, schema=True)
        now = datetime(2026, 12, 13, 8, tzinfo=UTC)
        catalog = build_nutrition_services(manager, now.isoformat, lambda: now)[
            1
        ].product_catalog
        product = catalog.save_product(
            {"name": "Gel", "basis_amount": 100, "basis_unit": "ml", "kcal": 250}
        )

        def legacy_hash() -> str:
            with manager.reader() as db:
                _current, projection = catalog.current(db, product["id"])
            assert projection is not None
            legacy = {
                k: v
                for k, v in projection.items()
                if k not in {"caffeine_mg", "saturated_fat_g"}
            }
            return change_history.audit_hash(legacy)

        def require(after_hash: str) -> None:
            with manager.reader() as db:
                _current, projection = catalog.current(db, product["id"])
            HistoryUndoService._require_current_hash(
                "nutrition_product", projection, after_hash
            )

        row_hash = legacy_hash()
        require(row_hash)
        catalog.update_product(product["id"], {"caffeine_mg": 40})
        with self.assertRaises(AppError) as caught:
            require(legacy_hash())
        self.assertEqual(caught.exception.status, 409)
        # Emptied again, the legacy row matches once more.
        catalog.update_product(product["id"], {"caffeine_mg": None})
        require(legacy_hash())

    def test_preferred_sources_are_audited_and_older_rows_stay_matchable(self):
        value = {"name": "Ada", "preferred_source_body": "intervals"}

        projection = change_history.audit_projection("profile", value)
        assert projection is not None
        self.assertEqual(projection["preferred_source_body"], "intervals")
        self.assertIn(
            change_history.audit_hash({"name": "Ada"}),
            change_history.accepted_audit_hashes("profile", value),
        )


if __name__ == "__main__":
    unittest.main()
