import math
import unittest
from datetime import date

from performance_day_support import garmin_body_from_payload
from support import temp_database

from backend.athlete.body_entry import BodyEntryService
from backend.errors import AppError
from backend.performance.body import body_history as _body_history
from backend.performance.body import read_body_history
from backend.performance.freshness import GarminSyncStatus
from backend.sync.canonical_table_reader import CanonicalTableReader

TODAY = date(2026, 10, 6)


def body_history(snapshot, garmin, today, **kwargs):
    """The body history; the stored snapshot is not an input, so it is ignored."""
    del snapshot
    kwargs.setdefault("canonical", garmin_body_from_payload(garmin, today))
    return _body_history(
        GarminSyncStatus.from_state(garmin),
        today,
        **kwargs,
    )


def _series(result, window, metric, source):
    return next(
        item
        for item in result["windows"][window]["metrics"][metric]
        if item["source"] == source
    )


class BodyHistoryTests(unittest.TestCase):
    def test_a_longer_period_reads_one_window_named_after_its_days(self):
        garmin = {"weight": [{"date": "2026-10-04", "weightKg": 72}]}
        result = body_history({}, garmin, TODAY, periods=(365,))
        self.assertEqual(list(result["windows"]), ["365d"])
        self.assertEqual(result["default_window"], "365d")
        window = result["windows"]["365d"]
        self.assertEqual(
            (window["start"], window["end"], window["days"]),
            ("2025-10-07", "2026-10-06", 365),
        )
        self.assertEqual(len(window["metrics"]["weight_kg"][0]["points"]), 365)
        base = body_history({}, garmin, TODAY)
        self.assertEqual(list(base["windows"]), ["28d", "91d"])
        self.assertEqual(base["default_window"], "91d")

    def test_the_change_is_the_last_edge_mean_minus_the_first(self):
        # 28 days ending 2026-10-06: first edge 2026-09-09..15, last edge 2026-09-30..10-06.
        weigh_ins = [
            ("2026-09-09", 74.2),
            ("2026-09-12", 73.9),
            ("2026-09-15", 73.4),
            ("2026-09-20", 99.0),
            ("2026-09-30", 72.8),
            ("2026-10-02", 72.1),
            ("2026-10-06", 72.4),
        ]
        garmin = {"weight": [{"date": day, "weightKg": kg} for day, kg in weigh_ins]}
        result = body_history({}, garmin, TODAY)
        edges = _series(result, "28d", "weight_kg", "Garmin Connect")["edge_means"]
        # Hand-worked: (74.2 + 73.9 + 73.4) / 3 = 73.83; (72.8 + 72.1 + 72.4) / 3 = 72.43.
        self.assertEqual(
            edges,
            {
                "span_days": 7,
                "first_mean": 73.83,
                "last_mean": 72.43,
                "change": -1.4,
                "first_count": 3,
                "last_count": 3,
            },
        )
        # An edge without a weigh-in gives no change.
        sparse = {"weight": [{"date": "2026-09-09", "weightKg": 74.0}]}
        lone = body_history({}, sparse, TODAY)
        self.assertIsNone(
            _series(lone, "28d", "weight_kg", "Garmin Connect")["edge_means"]
        )

    def test_windows_and_gaps_come_from_garmin_alone(self):
        result = body_history(
            {},
            {
                "synced_at": "garmin-sync",
                "weight": [{"date": "2026-10-04", "weightKg": 72}],
                "source_freshness": {"weight": {"fetched_at": "garmin-fetch"}},
            },
            TODAY,
        )
        self.assertEqual(result["windows"]["28d"]["days"], 28)
        self.assertEqual(result["windows"]["91d"]["days"], 91)
        for metric in ("weight_kg", "body_fat_pct"):
            self.assertEqual(
                [
                    item["source"]
                    for item in result["windows"]["28d"]["metrics"][metric]
                ],
                ["Garmin Connect"],
            )
        points = _series(result, "28d", "weight_kg", "Garmin Connect")["points"]
        self.assertEqual(points[-3]["value"], 72)
        self.assertEqual(points[-3]["synced_at"], "garmin-fetch")
        self.assertIsNone(points[-1]["value"])

    def test_manual_profile_values_are_not_historical_and_invalid_garmin_values_drop(
        self,
    ):
        result = body_history(
            {"synced_at": "sync", "profile": {"weight_kg": 80, "body_fat_pct": 20}},
            {"weight": [{"date": "2026-10-06", "weightKg": math.inf, "bodyFat": 80}]},
            TODAY,
        )
        self.assertTrue(
            all(
                point["value"] is None
                for point in _series(result, "28d", "weight_kg", "Garmin Connect")[
                    "points"
                ]
            )
        )
        self.assertTrue(
            all(
                point["value"] is None
                for point in _series(result, "28d", "body_fat_pct", "Garmin Connect")[
                    "points"
                ]
            )
        )

    def test_garmin_daily_record_uses_latest_timestamp_and_converts_pounds(self):
        snapshot = {
            "weight": [
                {
                    "timestampGMT": "2026-10-01T18:00:00Z",
                    "weight": 154.3,
                    "unit": "lb",
                    "bodyFat": 18,
                },
                {
                    "timestampGMT": "2026-10-01T07:00:00Z",
                    "weight": 160,
                    "unit": "lb",
                    "bodyFat": 20,
                },
            ]
        }
        self.assertEqual(
            garmin_body_from_payload(snapshot, TODAY).garmin_weight_kg,
            {date(2026, 10, 1): 69.99},
        )


class ReadBodyHistoryTests(unittest.TestCase):
    def test_an_entered_weight_reaches_the_base_and_the_longer_read(self):
        manager = temp_database(self, schema=True)
        BodyEntryService(
            manager, lambda: "2026-10-06T08:00:00+00:00", lambda: TODAY
        ).save({"date": "2026-10-05", "kg": 80.4})
        reader = CanonicalTableReader()

        base = read_body_history(manager, reader, TODAY)
        self.assertEqual(["28d", "91d"], list(base["windows"]))
        self.assertEqual(base, read_body_history(manager, reader, TODAY, 91))
        point = base["windows"]["28d"]["metrics"]["weight_kg"][0]["points"][-2]
        self.assertEqual((80.4, "eingetragen"), (point["value"], point["source_label"]))
        year = read_body_history(manager, reader, TODAY, 365)
        self.assertEqual(["365d"], list(year["windows"]))
        self.assertNotIn("cycling_w_per_kg", year["windows"]["365d"]["metrics"])
        for days in (28, 30, -1):
            with self.subTest(days=days), self.assertRaises(AppError) as refused:
                read_body_history(manager, reader, TODAY, days)
            self.assertEqual(400, refused.exception.status)


if __name__ == "__main__":
    unittest.main()
