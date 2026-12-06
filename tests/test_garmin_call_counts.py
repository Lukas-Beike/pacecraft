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

    def test_calls_are_written_once_a_minute_and_a_busy_database_keeps_them(self):
        self.counts.record("sdk", "get_sync_timestamp")
        for _ in range(5):
            self.counts.record("sdk", "get_sync_timestamp")
        with self.manager.reader() as db:
            first = summarize_calls(db, self.clock)["last_24h"]["sdk"]["total"]
        # Only the first call wrote; the rest wait for the minute to pass.
        self.assertEqual(first, 1)
        self.clock = NOW + timedelta(minutes=1)
        self.counts.record("sdk", "get_sync_timestamp")
        with self.manager.reader() as db:
            self.assertEqual(
                summarize_calls(db, self.clock)["last_24h"]["sdk"]["total"], 7
            )

        # A closed database loses nothing: the calls stay pending until it works.
        self.manager.close()
        self.clock = NOW + timedelta(minutes=3)
        self.counts.record("sdk", "get_sync_timestamp")
        self.assertEqual(
            sum(self.counts._pending["202612061830"].values()), 1
        )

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
