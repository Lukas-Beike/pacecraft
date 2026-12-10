"""Server integration tests for athlete."""

import unittest
from pathlib import Path

from server_test_support import ServerTestCase, server

from backend.athlete.profile import normalize_profile
from backend.errors import AppError


class ServerAthleteTests(ServerTestCase):
    def test_profile_only_accepts_known_fields_and_trims(self):
        profile = normalize_profile(
            {"name": "  Ada  ", "goals": "Finish strong", "admin": True}
        )
        self.assertEqual(profile["name"], "Ada")
        self.assertNotIn("admin", profile)

    def test_profile_timezone_is_validated_and_local_now_uses_it(self):
        with self.assertRaises(AppError) as raised:
            server.ATHLETE_DATA.profile().save({"timezone": "Mars/NotAZone"})
        self.assertEqual(raised.exception.status, 400)
        profile = server.ATHLETE_DATA.profile().save({"timezone": "UTC"})
        self.assertEqual(profile["timezone"], "UTC")
        self.assertEqual(getattr(server.ATHLETE_CLOCK.now().tzinfo, "key", None), "UTC")

    def test_profile_save_resets_button_before_follow_up_refresh(self):
        app = (
            Path(__file__).resolve().parents[1] / "public" / "settings.js"
        ).read_text(encoding="utf-8")
        save_profile = app[
            app.index("async function saveProfile") : app.index(
                "async function downloadDatabaseBackup"
            )
        ]
        self.assertIn(
            'toast("Profil gespeichert");\n    setSaving(button, false);\n    await load();',
            save_profile,
        )


if __name__ == "__main__":
    unittest.main()
