"""Authorization and effect boundaries for structured Coach sync tools."""

import threading
import unittest
from unittest.mock import Mock

from backend.coach.sync_tools import CoachSyncToolService
from backend.errors import AppError


class CoachSyncToolServiceTests(unittest.TestCase):
    def setUp(self):
        self.queue = Mock()
        self.provider_refresh = Mock()
        self.service = CoachSyncToolService(self.queue, self.provider_refresh)

    def test_provider_refresh_checks_scope_and_preserves_cancel_and_job_tracking(self):
        intent = {
            "operation": "start_provider_refresh",
            "target_system": "garmin",
            "authorization_scope": [],
        }
        jobs = []
        with self.assertRaises(AppError):
            self.service.execute(
                "start_provider_refresh", {}, intent=intent, sync_job_ids=jobs
            )
        self.provider_refresh.start.assert_not_called()
        intent["authorization_scope"] = ["garmin_refresh"]
        self.provider_refresh.start.return_value = {
            "status": "queued",
            "sync_job_id": "job-2",
        }
        cancel = threading.Event()
        self.service.execute(
            "start_provider_refresh",
            {"days": 3},
            intent=intent,
            sync_job_ids=jobs,
            cancel_event=cancel,
        )
        self.provider_refresh.start.assert_called_once_with(
            "garmin", {"days": 3}, cancel_event=cancel
        )
        self.assertEqual(jobs, ["job-2"])
        self.provider_refresh.start.return_value = {"status": "complete"}
        self.service.execute(
            "start_provider_refresh", {}, intent=intent, sync_job_ids=jobs
        )
        self.assertEqual(jobs, ["job-2"])

    def test_current_turn_job_can_be_read_without_extra_scope(self):
        self.queue.state.return_value = {"id": "job-1"}
        self.assertEqual(
            self.service.execute(
                "get_sync_job",
                {"job_id": "job-1"},
                intent={"authorization_scope": []},
                sync_job_ids=["job-1"],
            ),
            {"ok": True, "job": {"id": "job-1"}},
        )
        with self.assertRaises(AppError):
            self.service.execute(
                "get_sync_job",
                {"job_id": "job-2"},
                intent={"authorization_scope": []},
                sync_job_ids=["job-1"],
            )
        self.queue.state.assert_called_once_with("job-1")
