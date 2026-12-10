import json
import sqlite3
import threading
import unittest

from support import FakeManager

from backend.athlete.profile import DEFAULT_PROFILE, ProfileService
from backend.db.repositories import KeyValueRepository, ProfileRepository
from backend.errors import AppError


class ProfileServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            "CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)"
        )
        self.db.execute(
            "CREATE TABLE change_history ("
            "id TEXT PRIMARY KEY, entity_type TEXT, entity_id TEXT, action TEXT, "
            "source TEXT, created_at TEXT, before_hash TEXT, after_hash TEXT, diff TEXT)"
        )
        self.key_values = KeyValueRepository(lambda: "2026-09-20T00:00:00+00:00")
        self.service = ProfileService(
            FakeManager(self.db),
            ProfileRepository(self.key_values),
            self.key_values,
            mutation_coordinator=threading.RLock(),
        )

    def tearDown(self):
        self.db.close()

    def test_get_returns_default_for_missing_or_malformed_payload(self):
        self.assertEqual(self.service.get(), DEFAULT_PROFILE)
        self.key_values.set(self.db, "profile", "not-json")
        self.assertEqual(self.service.get(), DEFAULT_PROFILE)

    def test_restore_in_transaction_merges_normalizes_and_persists_without_history(
        self,
    ):
        current = {**DEFAULT_PROFILE, "name": "Current", "goals": " Keep "}
        target = {"name": " Restored ", "timezone": "Mars/Invalid"}
        current_before = dict(current)
        target_before = dict(target)

        restored = self.service.restore_in_transaction(self.db, current, target)

        self.assertEqual(restored["name"], "Restored")
        self.assertEqual(restored["goals"], "Keep")
        self.assertEqual(restored["timezone"], DEFAULT_PROFILE["timezone"])
        self.assertEqual(json.loads(self.key_values.get(self.db, "profile")), restored)
        self.assertEqual(current, current_before)
        self.assertEqual(target, target_before)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], 0
        )

    def test_a_retired_weekly_plan_is_ignored_on_save_and_read(self):
        plan = json.dumps({"days": {"wed": {"rest_day": True}}})
        before = self.service.save({"name": "Ada"})
        saved = self.service.save({**before, "weekly_plan": plan, "name": "Bea"})
        self.assertNotIn("weekly_plan", saved)
        self.assertNotIn("weekly_plan", self.service.get())
        diff = json.loads(
            self.db.execute(
                "SELECT diff FROM change_history ORDER BY rowid DESC LIMIT 1"
            ).fetchone()[0]
        )
        self.assertNotIn("weekly_plan", json.dumps(diff))

    def test_restore_in_transaction_with_none_target_restores_legacy_defaults(self):
        current = {**DEFAULT_PROFILE, "name": "Current", "sex": "female"}

        restored = self.service.restore_in_transaction(self.db, current, None)

        self.assertEqual(restored, DEFAULT_PROFILE)
        self.assertEqual(
            json.loads(self.key_values.get(self.db, "profile")), DEFAULT_PROFILE
        )
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], 0
        )

    def test_restore_in_transaction_rolls_back_with_outer_unit_of_work(self):
        original = {**DEFAULT_PROFILE, "name": "Before"}
        self.key_values.set(
            self.db, "profile", json.dumps(original, ensure_ascii=False)
        )
        self.db.commit()

        with (
            self.assertRaisesRegex(RuntimeError, "abort outer undo"),
            self.service._manager.unit_of_work() as db,
        ):
            self.service.restore_in_transaction(db, original, {"name": "Restored"})
            raise RuntimeError("abort outer undo")

        self.assertEqual(json.loads(self.key_values.get(self.db, "profile")), original)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM change_history").fetchone()[0], 0
        )

    def test_patch_applies_partial_writes_to_the_current_stored_profile(self):
        self.service.save({"name": "Ada", "height_cm": "180", "goals": "Base"})

        # A second caller that read an older snapshot must not erase fields it did not send.
        self.service.patch({"height_cm": "181"})
        saved = self.service.patch({"goals": "Threshold"})

        self.assertEqual(saved["name"], "Ada")
        self.assertEqual(saved["height_cm"], "181")
        self.assertEqual(saved["goals"], "Threshold")
        self.assertEqual(self.service.get(), saved)

    def test_patch_with_only_height_keeps_name_and_normalizes_changed_field(self):
        self.service.save({"name": "Ada", "timezone": "UTC"})

        saved = self.service.patch({"height_cm": "  180,5 "})

        self.assertEqual(saved["name"], "Ada")
        self.assertEqual(saved["timezone"], "UTC")
        self.assertEqual(saved["height_cm"], "180.5")

    def test_patch_keeps_the_stored_weight_and_body_fat_as_data(self):
        # #3640: Körper owns them; a stored value (a legacy spelling too) stays,
        # and no patch, valid or not, changes it or adds a history entry for it.
        self.key_values.set(
            self.db,
            "profile",
            json.dumps(
                {**DEFAULT_PROFILE, "name": "Ada", "weight_kg": "72 kg",
                 "body_fat_pct": "15"}
            ),
        )  # fmt: skip

        renamed = self.service.patch({"name": "Ada B"})
        self.assertEqual(
            ("72 kg", "15"), (renamed["weight_kg"], renamed["body_fat_pct"])
        )
        for body in (
            {"weight_kg": "seventy"},
            {"weight_kg": "70", "body_fat_pct": None},
        ):
            with self.subTest(body=body):
                saved = self.service.patch({**body, "sleep_target_hours": "7,5"})
                self.assertEqual(
                    ("72 kg", "15", "7.5"),
                    (saved["weight_kg"], saved["body_fat_pct"],
                     saved["sleep_target_hours"]),
                )  # fmt: skip
        self.assertEqual(self.service.get(), saved)

    def test_patch_rejects_non_object_payload(self):
        with self.assertRaises(AppError):
            self.service.patch(["name"])

    def test_patch_invalid_timezone_rolls_back_without_changes(self):
        self.service.save({"name": "Ada", "timezone": "UTC"})
        with self.assertRaises(AppError):
            self.service.patch({"timezone": "Mars/Invalid"})
        self.assertEqual(self.service.get()["timezone"], "UTC")


if __name__ == "__main__":
    unittest.main()
