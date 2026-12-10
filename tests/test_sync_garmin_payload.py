import unittest
from datetime import UTC, date, timedelta
from unittest.mock import patch

import snapshot_seed
from support import temp_database

from backend.canonical import garmin_payload
from backend.db import garmin_store
from backend.db.repositories import KeyValueRepository
from backend.db.schema import initialize_schema
from backend.sync.garmin import GarminPayloadService
from backend.sync.garmin_snapshot_writer import GarminSnapshotWriter
from backend.sync.state import SyncStateRepository


class GarminPayloadServiceTests(unittest.TestCase):
    def collection_payload(self, start, end, *, failed=None):
        sources = ("activities", "daily_stats")
        return {
            "start": start,
            "end": end,
            "synced_at": f"{end}T12:00:00",
            "errors": [{"source": failed}] if failed else [],
            "provider_sync": {
                "pagination": {
                    source: {"complete": source != failed} for source in sources
                },
                "daily_metrics_on": end,
            },
            **{source: [] for source in sources},
        }

    def test_automatic_window_fetches_only_coverage_metadata(self):
        seed = self.service.prepare_remote(
            self.collection_payload("2026-06-29", "2026-09-20")
        )
        seed["large_unrelated_data"] = "synthetic-unused" * 100000
        self.store_garmin_snapshot(seed)
        repository = self.service._key_value_repository
        with patch.object(
            repository, "get", side_effect=AssertionError("full snapshot read")
        ):
            self.assertEqual(self.service.automatic_sync_days(2), 2)

    def test_initial_recent_import_then_regular_two_day_refresh(self):
        self.assertEqual(self.service.automatic_sync_days(2), 84)
        seed = self.service.prepare_remote(
            self.collection_payload("2026-06-29", "2026-09-20")
        )
        self.store_garmin_snapshot(seed)
        self.assertEqual(self.service.automatic_sync_days(2), 2)
        self.assertEqual(
            seed["source_freshness"]["activities"]["synced_start"], "2026-06-29"
        )

    def test_partial_success_does_not_advance_failed_collection(self):
        seed = self.service.prepare_remote(
            self.collection_payload("2026-06-19", "2026-09-10")
        )
        self.store_garmin_snapshot(seed)
        self.assertEqual(self.service.automatic_sync_days(2), 11)
        partial = self.service.prepare_remote(
            self.collection_payload("2026-09-09", "2026-09-20", failed="activities")
        )
        self.store_garmin_snapshot(partial)
        self.assertEqual(
            partial["source_freshness"]["daily_stats"]["synced_end"], "2026-09-20"
        )
        self.assertEqual(
            partial["source_freshness"]["activities"]["synced_end"], "2026-09-10"
        )
        self.assertEqual(self.service.automatic_sync_days(2), 11)
        completed = self.service.prepare_remote(
            self.collection_payload("2026-09-09", "2026-09-20")
        )
        self.store_garmin_snapshot(completed)
        self.assertEqual(self.service.automatic_sync_days(2), 2)

    def test_next_calendar_day_reconciles_once_then_needs_only_two_days(self):
        seed = self.service.prepare_remote(
            self.collection_payload("2026-06-28", "2026-09-19")
        )
        self.store_garmin_snapshot(seed)
        self.assertTrue(self.service.daily_metrics_due())
        self.assertEqual(self.service.automatic_sync_days(2), 7)

        reconciled = self.service.prepare_remote(
            self.collection_payload("2026-09-14", "2026-09-20")
        )
        self.store_garmin_snapshot(reconciled)
        self.assertFalse(self.service.daily_metrics_due())
        self.assertEqual(self.service.automatic_sync_days(2), 2)

    def test_missing_or_invalid_day_marker_makes_daily_metrics_due(self):
        self.assertTrue(self.service.daily_metrics_due())
        self.store_garmin_snapshot({"provider_sync": {"daily_metrics_on": "invalid"}})
        self.assertTrue(self.service.daily_metrics_due())

    def test_unavailable_optional_collection_does_not_force_repeated_initial_import(
        self,
    ):
        payload = self.collection_payload("2026-06-29", "2026-09-20")
        del payload["daily_stats"]
        del payload["provider_sync"]["pagination"]["daily_stats"]
        self.store_garmin_snapshot(self.service.prepare_remote(payload))
        self.assertEqual(self.service.automatic_sync_days(2), 2)

    def test_failed_initial_recovery_is_retried_despite_activity_backfill(self):
        seed = self.service.prepare_remote(
            self.collection_payload("2026-06-29", "2026-09-20", failed="daily_stats")
        )
        self.store_garmin_snapshot(seed)
        historical = self.service.prepare_remote(
            {
                "start": "2026-01-01",
                "end": "2026-03-31",
                "synced_at": "2026-09-20T13:00:00",
                "activities": [],
                "provider_sync": {"pagination": {"activities": {"complete": True}}},
            }
        )
        self.store_garmin_snapshot(historical)
        self.assertEqual(self.service.automatic_sync_days(2), 84)
        self.assertEqual(
            historical["source_freshness"]["activities"]["synced_end"], "2026-09-20"
        )

    def test_backfill_without_recovery_reads_keeps_lagging_sources_in_the_window(
        self,
    ):
        self.store_garmin_snapshot(
            self.service.prepare_remote(
                self.collection_payload("2026-06-21", "2026-09-12")
            )
        )
        self.store_garmin_snapshot(
            self.service.prepare_remote(
                self.collection_payload(
                    "2026-09-12", "2026-09-20", failed="daily_stats"
                )
            )
        )
        self.store_garmin_snapshot(
            self.service.prepare_remote(
                {
                    "start": "2026-01-01",
                    "end": "2026-03-31",
                    "synced_at": "2026-09-20T13:00:00",
                    "activities": [],
                    "provider_sync": {"pagination": {"activities": {"complete": True}}},
                }
            )
        )
        self.assertEqual(self.service.automatic_sync_window(2), (9, None))

    def test_long_outage_is_bounded_and_disjoint_windows_are_not_called_continuous(
        self,
    ):
        seed = self.service.prepare_remote(
            self.collection_payload("2024-12-08", "2025-03-01")
        )
        self.store_garmin_snapshot(seed)
        self.assertEqual(self.service.automatic_sync_days(2), 90)
        self.assertEqual(self.service.automatic_sync_window(2), (90, date(2025, 5, 29)))

    def test_long_outage_catches_up_in_contiguous_bounded_windows(self):
        seed = self.service.prepare_remote(
            self.collection_payload("2024-12-08", "2025-03-01")
        )
        self.store_garmin_snapshot(seed)
        windows = []
        while True:
            days, end_date = self.service.automatic_sync_window(2)
            window_end = end_date or date(2026, 9, 20)
            window_start = window_end - timedelta(days=days - 1)
            if windows:
                self.assertLessEqual(window_start, windows[-1][1] + timedelta(days=1))
            windows.append((window_start, window_end))
            result = self.service.prepare_remote(
                self.collection_payload(
                    window_start.isoformat(), window_end.isoformat()
                )
            )
            self.store_garmin_snapshot(result)
            if end_date is None:
                break
        self.assertEqual(windows[-1][1], date(2026, 9, 20))
        self.assertEqual(self.service.automatic_sync_window(2), (2, None))

    def test_one_day_runs_keep_the_wide_window_of_the_days_first_run(self):
        first = self.service.prepare_remote(
            self.collection_payload("2026-09-14", "2026-09-20")
        )
        self.assertEqual(
            first["provider_sync"]["daily_read_window"],
            {"start": "2026-09-14", "end": "2026-09-20"},
        )
        self.store_garmin_snapshot(first)
        later = self.collection_payload("2026-09-20", "2026-09-20")
        del later["provider_sync"]["daily_metrics_on"]

        merged = self.service.prepare_remote(later)

        self.assertEqual(
            merged["provider_sync"]["read_window"],
            {"start": "2026-09-20", "end": "2026-09-20"},
        )
        self.assertEqual(
            merged["provider_sync"]["daily_read_window"],
            {"start": "2026-09-14", "end": "2026-09-20"},
        )
        # A short retry run must not replace the wide window.
        retry = self.collection_payload("2026-09-20", "2026-09-20")
        self.assertEqual(
            self.service.prepare_remote(retry)["provider_sync"]["daily_read_window"],
            {"start": "2026-09-14", "end": "2026-09-20"},
        )

    def test_stored_state_without_a_wide_window_gets_the_reconciliation_span(self):
        self.store_garmin_snapshot(
            {"provider_sync": {"daily_metrics_on": "2026-09-20"}}
        )
        later = self.collection_payload("2026-09-20", "2026-09-20")
        del later["provider_sync"]["daily_metrics_on"]

        merged = self.service.prepare_remote(later)

        self.assertEqual(
            merged["provider_sync"]["daily_read_window"],
            {"start": "2026-09-14", "end": "2026-09-20"},
        )

    def test_failed_wide_read_gives_later_runs_no_window(self):
        failed = self.service.prepare_remote(
            self.collection_payload("2026-09-14", "2026-09-20", failed="daily_stats")
        )
        self.assertIsNone(failed["provider_sync"]["daily_read_window"])
        self.store_garmin_snapshot(failed)
        later = self.collection_payload("2026-09-20", "2026-09-20")
        del later["provider_sync"]["daily_metrics_on"]

        merged = self.service.prepare_remote(later)

        self.assertIsNone(merged["provider_sync"]["daily_read_window"])

    def test_a_wide_window_of_an_earlier_day_is_not_kept(self):
        self.store_garmin_snapshot(
            self.service.prepare_remote(
                self.collection_payload("2026-09-13", "2026-09-19")
            )
        )
        later = self.collection_payload("2026-09-20", "2026-09-20")
        del later["provider_sync"]["daily_metrics_on"]

        merged = self.service.prepare_remote(later)

        self.assertNotIn("daily_read_window", merged["provider_sync"])

    def test_awaited_run_status_requires_the_latest_complete_read_of_the_window(
        self,
    ):
        synced_at = "2026-09-20T12:00:00"
        status = self.service.awaited_run_status
        self.store_garmin_snapshot(
            self.service.prepare_remote(
                self.collection_payload("2026-09-18", "2026-09-20")
            )
        )
        self.assertEqual(status(3, None, synced_at), "ok")
        self.assertEqual(status(2, date(2026, 9, 19), synced_at), "ok")
        self.assertIsNone(status(4, None, synced_at))
        self.assertIsNone(status(3, None, "2026-09-19T12:00:00"))
        self.assertIsNone(status(3, None, None))
        self.store_garmin_snapshot(
            self.service.prepare_remote(
                self.collection_payload("2026-09-18", "2026-09-20", failed="activities")
            )
        )
        self.assertIsNone(status(3, None, synced_at))
        self.store_garmin_snapshot(
            self.service.prepare_remote(
                self.collection_payload(
                    "2026-09-18", "2026-09-20", failed="daily_stats"
                )
            )
        )
        self.assertEqual(status(3, None, synced_at), "partial")

    def test_awaited_run_status_ignores_start_merged_from_an_older_run(self):
        self.store_garmin_snapshot(
            self.service.prepare_remote(
                self.collection_payload("2026-06-29", "2026-09-19")
            )
        )
        short = self.service.prepare_remote(
            self.collection_payload("2026-09-19", "2026-09-20")
        )
        self.store_garmin_snapshot(short)

        self.assertEqual(short["start"], "2026-06-29")
        self.assertEqual(
            short["provider_sync"]["read_window"],
            {"start": "2026-09-19", "end": "2026-09-20"},
        )
        self.assertEqual(
            self.service.awaited_run_status(2, None, "2026-09-20T12:00:00"), "ok"
        )
        self.assertIsNone(
            self.service.awaited_run_status(84, None, "2026-09-20T12:00:00")
        )

    def setUp(self):
        self.database = temp_database(self, "test.sqlite3")
        self.key_values = KeyValueRepository(lambda: "2026-09-20T12:00:00")
        self.sync_state = SyncStateRepository(
            self.database,
            self.key_values,
            lambda: "2026-09-20T12:00:00",
        )
        with self.database.unit_of_work() as db:
            initialize_schema(db)
        self.service = GarminPayloadService(
            self.database,
            self.key_values,
            self.sync_state,
            lambda: date(2026, 9, 20),
        )

    def store_garmin_snapshot(self, payload):
        with self.database.unit_of_work() as db:
            if isinstance(payload, str):
                self.key_values.set(db, garmin_payload.STATE_KEY, payload)
                return
            GarminSnapshotWriter(self.key_values, lambda: UTC).write(
                db, {"synced_at": "2026-09-20T12:00:00", **payload}
            )

    def stored_view(self):
        with self.database.reader() as db:
            return garmin_store.read_view(db)

    def store_intervals_snapshot(self, activities):
        snapshot_seed.save_snapshot(
            self.sync_state,
            {"synced_at": "2026-09-20T11:00:00", "recent_activities": activities},
        )

    def test_state_returns_empty_for_missing_invalid_and_non_object_json(self):
        self.assertEqual(self.service.state(), {})
        self.store_garmin_snapshot("not-json")
        self.assertEqual(self.service.state(), {})
        self.store_garmin_snapshot("[]")
        self.assertEqual(self.service.state(), {})
        self.store_garmin_snapshot("[" * 100_000 + "]" * 100_000)
        self.assertEqual(self.service.state(), {})

    def test_fixture_merges_partial_history_and_preserves_raw_records(self):
        intervals = {
            "id": "intervals-canonical",
            "start_date_local": "2026-09-19T08:00:00",
            "type": "Ride",
            "moving_time": 3600,
            "distance": 30000,
        }
        self.store_intervals_snapshot([intervals])
        previous = {
            "start": "2026-09-10",
            "daily_stats": [{"calendarDate": "2026-09-18", "totalSteps": 19000}],
            "source_freshness": {
                "daily_stats": {
                    "freshness": "current",
                    "fetched_at": "2026-09-18T10:00:00",
                    "observed_at": "2026-09-18",
                }
            },
            "sport_max_hr": {"running": 196},
            "morning_body_battery": {"status": "ready", "attempts": 2},
            "performance_history": [{"date": "2026-09-14", "metrics": {"ftp": 300}}],
        }
        self.store_garmin_snapshot(previous)
        first_activity = {
            "activityId": 101,
            "external_id": "shared-external-id",
            "startTimeLocal": "2026-09-19 08:00:00",
            "activityType": {"typeKey": "cycling"},
            "duration": 3600,
            "distance": 30000,
            "maxHR": 190,
            "garmin_specific": {"sample": "preserved-a"},
        }
        second_activity = {
            **first_activity,
            "activityId": 102,
            "maxHR": 205,
            "garmin_specific": {"sample": "preserved-b"},
        }
        payload = {
            "synced_at": "2026-09-20T10:00:00",
            "start": "2026-09-15",
            "end": "2026-09-20",
            "errors": [{"source": "daily_stats", "message": "synthetic partial read"}],
            "daily_stats": [{"calendarDate": "2026-09-20", "totalSteps": 20000}],
            "activities": [first_activity, second_activity],
            "performance_history": [{"date": "2026-09-15", "metrics": {"ftp": 310}}],
        }

        result = self.service.prepare_fixture(payload)

        self.assertIs(result, payload)
        self.assertEqual(payload["start"], "2026-09-10")
        self.assertEqual(
            payload["source_freshness"]["daily_stats"]["freshness"], "partial"
        )
        self.assertEqual(
            [record["calendarDate"] for record in payload["daily_stats"]],
            ["2026-09-20"],
        )
        self.store_garmin_snapshot(payload)
        self.assertEqual(
            {record["calendarDate"] for record in self.stored_view()["daily_stats"]},
            {"2026-09-20", "2026-09-18"},
        )
        self.assertEqual(payload["activities"], [first_activity, second_activity])
        self.assertEqual(
            payload["activities"][1]["garmin_specific"], {"sample": "preserved-b"}
        )
        # Canonical reads (#1416): equipment pairs canonical records at read time.
        self.assertNotIn("activity_matches", payload)
        # The dead sport max HR aggregate is no longer written (#1686).
        self.assertNotIn("sport_max_hr", payload)
        self.assertNotIn("morning_body_battery", payload)
        self.assertEqual(
            self.service.state()["morning_body_battery"],
            {"status": "ready", "attempts": 2},
        )
        # No performance history is derived any more (#4866): the read's own stays.
        self.assertEqual(
            payload["performance_history"],
            [{"date": "2026-09-15", "metrics": {"ftp": 310}}],
        )
        self.assertNotIn("provider_metrics", payload)
        self.assertEqual(
            payload["provider_sync"],
            {
                "read_window": {"start": "2026-09-15", "end": "2026-09-20"},
                "pagination": {
                    "fixture": {"windows": 1, "records": 2, "complete": True}
                },
            },
        )

    def test_remote_deduplicates_external_ids_and_keeps_match_ids(self):
        intervals = {
            "id": "intervals-run",
            "start_date_local": "2026-09-19T08:00:00",
            "type": "Run",
            "moving_time": 1800,
            "distance": 8000,
        }
        self.store_intervals_snapshot([intervals])
        self.store_garmin_snapshot({"sport_max_hr": {"cycling": 188}})
        first_activity = {
            "external_id": "same-api-id",
            "startTimeLocal": "2026-09-18 08:00:00",
            "activityType": {"typeKey": "running"},
            "duration": 1800,
            "distance": 8000,
            "maxHR": 190,
            "garmin_specific": {"sample": "first"},
        }
        second_activity = {
            **first_activity,
            "maxHR": 210,
            "garmin_specific": {"sample": "second"},
        }
        matching_activity = {
            "activityId": 203,
            "startTimeLocal": "2026-09-19 08:00:00",
            "activityType": {"typeKey": "running"},
            "duration": 1800,
            "distance": 8000,
        }
        matching_without_id = {
            "startTimeLocal": "2026-09-19 08:00:00",
            "activityType": {"typeKey": "running"},
            "duration": 1800,
            "distance": 8000,
        }
        payload = {
            "synced_at": "2026-09-20T10:00:00",
            "errors": [],
            "provider_sync": {"pagination": {"activities": {"complete": True}}},
            "activities": [
                first_activity,
                second_activity,
                matching_activity,
                matching_without_id,
            ],
        }

        result = self.service.prepare_remote(payload)

        self.assertIs(result, payload)
        self.assertEqual(
            payload["activities"],
            [first_activity, matching_activity, matching_without_id],
        )
        # Canonical reads (#1416): equipment pairs canonical records at read time.
        self.assertNotIn("activity_matches", payload)
        self.assertNotIn("sport_max_hr", payload)
        self.assertEqual(
            snapshot_seed.latest_snapshot(self.database)["recent_activities"],
            [intervals],
        )


if __name__ == "__main__":
    unittest.main()
