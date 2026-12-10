from __future__ import annotations

import tempfile
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from support import make_config

from backend.observability import Redactor
from backend.performance.freshness import GarminSyncStatus
from backend.sync.garmin_projection_service import GarminProjectionService


class _DatabaseManager:
    @contextmanager
    def reader(self):
        yield object()

    def unit_of_work(self):
        raise AssertionError("A read projection must not acquire a writer.")


class _KeyValueRepository:
    def __init__(self, values):
        self.values = values

    def get(self, _db, key):
        return self.values.get(key)


class _PayloadService:
    """Serves the stored Garmin sync status of a synthetic state."""

    def __init__(self, snapshot):
        self.value = snapshot
        self.reads = 0

    def sync_status(self):
        self.reads += 1
        return GarminSyncStatus.from_state(self.value)

    def sync_status_in(self, _db):
        return self.sync_status()


class _SyncService:
    def __init__(self, available):
        self.value = available

    def available(self):
        return self.value


class _SyncStateService:
    def __init__(self, errors):
        self.value = errors

    def error_entries(self):
        return self.value

    def personal_key_rejected(self):
        return False


class _GarminClientFactory:
    def __init__(self, available=False):
        self.value = available

    def available(self):
        return self.value


def _config(*, email="", fixture="", tokenstore="synthetic-tokenstore", **extra):
    return make_config(
        intervals_api_key="",
        intervals_athlete_id="",
        garmin_email=email,
        garmin_password="synthetic-garmin-password",
        garmin_tokenstore=tokenstore,
        garmin_fixture_path=fixture,
        app_password="synthetic-app-password",
        data_retention_days=30,
        **extra,
    )


class GarminProjectionServiceTests(unittest.TestCase):
    def _service(
        self,
        *,
        snapshot=None,
        config=None,
        core_errors=None,
        last_sync_at="2026-09-20T07:30:00Z",
        available=True,
        client_available=False,
        payload=None,
    ):
        config = config or _config()
        redactor = Redactor(lambda: config)
        return GarminProjectionService(
            config=config,
            garmin_payload_service=payload or _PayloadService(snapshot or {}),
            garmin_sync_service=_SyncService(available),
            garmin_sync_state_service=_SyncStateService(core_errors or []),
            garmin_client_factory=_GarminClientFactory(client_available),
            database_manager=_DatabaseManager(),
            key_value_repository=_KeyValueRepository(
                {"last_garmin_sync_at": last_sync_at}
            ),
            redactor=redactor,
            local_now=lambda: datetime(2026, 9, 20, 8, tzinfo=UTC),
        )

    def test_public_state_preserves_status_dedup_and_redacted_core_errors(self):
        snapshot = {
            "source": "fixture",
            "synced_at": "2026-09-20T07:30:00Z",
            "provider_sync": {"pagination": {"activities": {"complete": False}}},
            "source_freshness": {
                "sleep": {"freshness": "partial", "observed_at": "2026-09-19"}
            },
            "sleep": [{"date": "2026-09-19"}],
            "hrv": [{"date": "2026-09-19"}],
            "resting_hr": [{"date": "2026-09-19"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            service = self._service(
                config=_config(tokenstore=str(Path(directory) / "tokens")),
                snapshot=snapshot,
                core_errors=[
                    {"source": "activities", "message": "synthetic-garmin-password"}
                ],
            )

            result = service.public_state()

        self.assertTrue(result["available"])
        self.assertFalse(result["configured"])
        self.assertEqual(result["source"], "fixture")
        self.assertEqual(result["last_sync_at"], "2026-09-20T07:30:00Z")
        self.assertNotIn("synthetic-garmin-password", str(result["last_error"]))
        self.assertEqual(result["pagination"], snapshot["provider_sync"]["pagination"])
        self.assertEqual(result["source_freshness"]["sleep"]["freshness"], "partial")

    def test_public_state_names_no_training_values(self):
        result = self._service(snapshot={"source": "fixture"}).public_state()

        for key in (
            "activities",
            "has_sleep",
            "has_hrv",
            "has_resting_hr",
            "has_weight",
            "has_thresholds",
            "has_readiness",
            "morning_body_battery",
            "metric_export_enabled",
            "metric_export_status",
        ):
            self.assertNotIn(key, result, key)

    def test_public_state_keeps_library_fallback_and_fixture_configuration(self):
        service = self._service(
            config=_config(fixture="synthetic-fixture.json"),
            snapshot={"source": None},
            available=False,
            client_available=True,
        )

        result = service.public_state()

        self.assertTrue(result["configured"])
        self.assertFalse(result["available"])
        self.assertEqual(result["source"], "library")

    def test_public_state_reuses_a_status_the_caller_already_read(self):
        snapshot = {"source": "fixture", "sleep": [{"date": "2026-09-19"}]}
        payload = _PayloadService(snapshot)
        service = self._service(snapshot=snapshot, payload=payload)

        expected = service.public_state()
        result = service.public_state(GarminSyncStatus.from_state(snapshot))

        self.assertEqual(result, expected)
        self.assertEqual(payload.reads, 1)

    def test_a_personal_api_key_adds_its_state(self):
        service = self._service(
            config=_config(garmin_personal_api_key="synthetic-personal-key"),
            snapshot={"source": "fixture"},
        )

        result = service.public_state()

        self.assertIn("personal_api", result)
        self.assertTrue(result["configured"])

    def test_configured_tokenstore_path_is_checked_without_reading_token_data(self):
        with tempfile.TemporaryDirectory() as directory:
            tokenstore = Path(directory) / "tokens"
            tokenstore.touch()
            service = self._service(
                config=_config(tokenstore=str(tokenstore)), snapshot={}
            )

            result = service.public_state()

        self.assertTrue(result["configured"])


if __name__ == "__main__":
    unittest.main()
