"""Server integration tests for runtime."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from server_test_support import ServerTestCase, server

from backend.sync import queue as sync_queue
from backend.sync import worker as sync_worker_runtime


class ServerRuntimeTests(ServerTestCase):
    def test_worker_start_functions_do_not_repeat_recovery(self):
        with (
            patch.object(
                sync_queue.SyncJobQueueService, "resume_interrupted"
            ) as sync_recovery,
            patch.object(sync_worker_runtime.SyncJobWorker, "start") as sync_start,
        ):
            server.SYNC_WORKERS.create().start()
        sync_start.assert_called_once_with()
        sync_recovery.assert_not_called()

    def test_more_segments_group_settings_and_localize_sensitive_inputs(self):
        app = (
            Path(__file__).resolve().parents[1] / "public" / "settings.js"
        ).read_text(encoding="utf-8")
        views = (Path(__file__).resolve().parents[1] / "public" / "views.js").read_text(
            encoding="utf-8"
        )
        navigation = (
            Path(__file__).resolve().parents[1] / "public" / "navigation.js"
        ).read_text(encoding="utf-8")
        index = (
            Path(__file__).resolve().parents[1] / "public" / "index.html"
        ).read_text(encoding="utf-8")
        for segment in ("profile", "connections", "operations"):
            self.assertIn(f'"more/{segment}"', navigation)
            self.assertIn(f'href="#more/{segment}"', index)
        self.assertNotIn('href="#more/coach"', index)
        self.assertNotIn("more/privacy", navigation)
        self.assertNotIn("more/privacy", index)
        self.assertIn(
            "function moreSegmentFromRoute(route = AppState.state.route)", navigation
        )
        self.assertIn("function renderMoreSegments(segment)", views)
        self.assertIn("function profileFormValues(form)", app)
        self.assertIn('new FormData(form).getAll("sports")', app)
        plan_views = (
            Path(__file__).resolve().parents[1] / "public" / "plan-views.js"
        ).read_text(encoding="utf-8")
        self.assertIn("function competitionCard(", plan_views)
        self.assertNotIn("function competitionCard(", app)
        self.assertIn('type="checkbox" name="sports"', index)
        self.assertNotIn('name="sports" multiple', index)
        self.assertIn('name="timezone" autocomplete="off"', index)
        self.assertNotIn("profileContextNotice", index)
        self.assertIn('"Erwartete Dauer"', plan_views)
        self.assertIn(
            "competitionDistance(competition.distance)",
            plan_views,
        )
        self.assertNotIn('data-more-segment-panel="privacy"', index)
        self.assertIn('data-more-segment-panel="operations"', index)

    def test_unlimited_retention_does_not_delete_history(self):
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "INSERT INTO messages(role, content, created_at) VALUES (?, ?, ?)",
                ("user", "old chat", "2000-01-01T00:00:00+00:00"),
            )
            db.execute(
                "INSERT INTO snapshots(payload, created_at) VALUES (?, ?)",
                (
                    json.dumps({"synced_at": "2000-01-01T00:00:00+00:00"}),
                    "2000-01-01T00:00:00+00:00",
                ),
            )
        with patch.object(
            server.CONFIG_HOLDER,
            "value",
            replace(server.CONFIG_HOLDER.value, data_retention_days=-1),
        ):
            server.initialise_database()
        with server.database_manager().unit_of_work() as db:
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) AS count FROM messages WHERE content = 'old chat'"
                ).fetchone()["count"],
                1,
            )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) AS count FROM snapshots WHERE created_at LIKE '2000-%'"
                ).fetchone()["count"],
                1,
            )


if __name__ == "__main__":
    unittest.main()
