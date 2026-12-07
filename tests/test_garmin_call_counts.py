"""Garmin calls per transport and method in 15-minute buckets (#4765)."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

from support import temp_database

from backend.db.repositories import KeyValueRepository
from backend.sync.garmin_call_counts import GarminCallCounts, summarize_calls

NOW = datetime(2026, 12, 6, 18, 40, tzinfo=UTC)


class GarminCallCountsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, "calls.db", schema=True)
        self.clock = NOW
        self.counts = GarminCallCounts(
            lambda: self.manager,
            KeyValueRepository(lambda: NOW.isoformat()),
            lambda: self.clock,
        )

    def summary(self) -> dict:
        self.counts.flush()
        with self.manager.reader() as db:
            return summarize_calls(db, self.clock)

    def test_calls_add_up_per_transport_and_method_for_the_hour_and_the_day(self):
        for _ in range(3):
            self.counts.record("personal", "get_activities_by_date")
        self.counts.record("sdk", "get_training_readiness")
        self.counts.record("sdk_write", "upload_workout")
        # Two hours earlier: in the day, not in the hour.
        self.clock = NOW - timedelta(hours=2)
        self.counts.record("personal", "get_activities_by_date")
        self.clock = NOW

        report = self.summary()

        self.assertEqual(
            report["last_hour"],
            {
                "personal": {"total": 3, "by_source": {"get_activities_by_date": 3}},
                "sdk": {"total": 1, "by_source": {"get_training_readiness": 1}},
                "writes": {"total": 1, "by_source": {"upload_workout": 1}},
            },
        )
        self.assertEqual(report["last_24h"]["personal"]["total"], 4)
        self.assertEqual(
            report["last_24h"]["personal"]["by_source"], {"get_activities_by_date": 4}
        )

    def test_an_unknown_transport_or_a_stray_name_is_never_stored_as_given(self):
        self.counts.record("other", "get_x")
        self.counts.record("sdk", "Bad Name!")

        report = self.summary()

        self.assertEqual(report["last_24h"]["personal"]["total"], 0)
        self.assertEqual(report["last_24h"]["sdk"]["by_source"], {"other": 1})

    def test_calls_wait_for_the_timer_and_a_busy_database_keeps_them(self):
        for _ in range(6):
            self.counts.record("sdk", "get_sync_timestamp")
        with self.manager.reader() as db:
            written = summarize_calls(db, self.clock)["last_24h"]["sdk"]["total"]
        # No call writes; the minute's timer does.
        self.assertEqual(written, 0)
        self.assertIsNotNone(self.counts._timer)
        self.counts._timed_flush()
        with self.manager.reader() as db:
            self.assertEqual(
                summarize_calls(db, self.clock)["last_24h"]["sdk"]["total"], 6
            )
        self.assertEqual(self.counts._pending, {})

        # A closed database loses nothing: the calls stay pending, the timer retries.
        self.manager.close()
        self.counts.record("sdk", "get_sync_timestamp")
        self.counts._timed_flush()
        self.assertEqual(sum(self.counts._pending["202612061830"].values()), 1)
        self.assertIsNotNone(self.counts._timer)
        self.counts._timer.cancel()

    def test_buckets_older_than_a_day_go_when_the_next_flush_writes(self):
        self.clock = NOW - timedelta(hours=30)
        self.counts.record("sdk", "get_sync_timestamp")
        self.counts.flush()
        self.clock = NOW
        self.counts.record("sdk", "get_sync_timestamp")
        self.counts.flush()

        with self.manager.reader() as db:
            keys = [
                row["key"]
                for row in db.execute(
                    "SELECT key FROM kv WHERE key LIKE 'garmin_calls_%'"
                ).fetchall()
            ]
        self.assertEqual(keys, ["garmin_calls_202612061830"])
        self.assertEqual(self.summary()["last_24h"]["sdk"]["total"], 1)


if __name__ == "__main__":
    unittest.main()
