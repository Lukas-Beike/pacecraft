"""A user-started sync job is admitted from Garmin's own configured state.

The endpoint below runs on the real built-in runtime bindings, the real job
queue and normalization, and a temporary SQLite database. No network, no real
``.env``, no data directory and no provider account.
"""

from __future__ import annotations

import threading
import unittest
from datetime import UTC, datetime
from typing import Any
from unittest import mock

from support import temp_database

from backend.canonical.vocabulary import GARMIN_ID
from backend.db.manager import DatabaseManager
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError
from backend.http_api.sync_commands import SyncCommandEndpoint
from backend.runtime.events import StateEventBuffer
from backend.runtime.maintenance import MaintenanceGate
from backend.sync.daily import DailySyncMarkerService
from backend.sync.execution_wiring import provider_configured_checks
from backend.sync.jobs import SyncJobStore
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
from backend.sync.queue import SyncJobQueueService

NOW = datetime(2026, 11, 9, 12, 0, tzinfo=UTC)
JOBS = "/api/sync/jobs"


def _body(provider: Any, job_type: str = "refresh") -> dict[str, Any]:
    return {"provider": provider, "type": job_type, "payload": {"days": 3}}


def _configured(*, garmin_configured: bool) -> dict[str, Any]:
    """Stand in for the live Garmin owner; only the configured state is read."""
    garmin = mock.Mock(name="garmin")
    garmin.sync_service.return_value.configured.return_value = garmin_configured
    return provider_configured_checks(mock.Mock(garmin=garmin))


def build_endpoint(
    case: unittest.TestCase, *, garmin_configured: bool
) -> tuple[SyncCommandEndpoint, DatabaseManager]:
    """Wire the real configured checks, queue and a temporary database for a case."""
    database = temp_database(case, "admission.sqlite", schema=True)
    identifiers = iter(f"job-{index}" for index in range(1, 100))
    store = SyncJobStore(database, NOW.isoformat, lambda: next(identifiers))
    queue = SyncJobQueueService(
        store,
        mock.Mock(spec=StateEventBuffer),
        MaintenanceGate(),
        threading.Event(),
        all_sync_days=-1,
        daily_sync_markers=DailySyncMarkerService(
            database, KeyValueRepository(NOW.isoformat), lambda: NOW
        ),
    )
    configured = _configured(garmin_configured=garmin_configured)
    endpoint = SyncCommandEndpoint(
        queue,
        mock.Mock(),
        mock.Mock(),
        lambda: "operation-1",
        {"garmin": 84},
        -1,
        provider_configured=lambda provider_id: configured[provider_id](),
    )
    return endpoint, database


def stored_jobs(database: DatabaseManager) -> int:
    with database.unit_of_work() as db:
        return int(db.execute("SELECT COUNT(*) AS n FROM sync_jobs").fetchone()["n"])


class ConfiguredProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.endpoint, self.database = build_endpoint(self, garmin_configured=True)

    def test_a_configured_garmin_refresh_is_enqueued(self) -> None:
        status, job = self.endpoint.execute(JOBS, _body(GARMIN_ID))

        self.assertEqual(202, status)
        self.assertEqual((GARMIN_ID, "refresh"), (job["provider"], job["type"]))
        self.assertEqual("user", job["requested_by"])

    def test_every_registered_provider_is_admitted(self) -> None:
        self.assertEqual(
            [GARMIN_ID], [d.provider_id for d in DEFAULT_PROVIDER_REGISTRY.all()]
        )
        for provider in DEFAULT_PROVIDER_REGISTRY.ids():
            with self.subTest(provider=provider):
                status, _ = self.endpoint.execute(JOBS, _body(provider))

                self.assertEqual(202, status)

    def test_a_retired_provider_or_job_type_is_a_validation_error_not_a_job(
        self,
    ) -> None:
        for body in (
            _body("unknown"),
            _body("intervals"),
            _body("wahoo"),
            _body(GARMIN_ID, "plan_push"),
        ):
            with self.subTest(body=body), self.assertRaises(AppError) as caught:
                self.endpoint.execute(JOBS, body)

            self.assertEqual(400, caught.exception.status)
            self.assertEqual("invalid_job_request", caught.exception.reason)
        self.assertEqual(0, stored_jobs(self.database))


class UnconfiguredProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.endpoint, self.database = build_endpoint(self, garmin_configured=False)

    def test_an_unconfigured_garmin_gets_409_before_any_job_is_stored(self) -> None:
        with self.assertRaises(AppError) as caught:
            self.endpoint.execute(JOBS, _body(GARMIN_ID))

        self.assertEqual(409, caught.exception.status)
        self.assertEqual("not_configured", caught.exception.reason)
        self.assertEqual(
            DEFAULT_PROVIDER_REGISTRY.get(GARMIN_ID).not_configured_message,
            caught.exception.message,
        )
        self.assertEqual(0, stored_jobs(self.database))


if __name__ == "__main__":
    unittest.main()
