import unittest
from datetime import date

from backend.performance.freshness import (
    GarminSyncStatus,
    garmin_source_freshness,
    measurement_age,
)


class MeasurementAgeTests(unittest.TestCase):
    def test_today_earlier_and_future(self):
        current = date(2026, 9, 20)
        self.assertEqual(
            measurement_age("2026-09-20T07:00:00", current),
            {"measurement_status": "today", "measurement_age_days": 0},
        )
        self.assertEqual(
            measurement_age("2026-09-18", current),
            {"measurement_status": "earlier", "measurement_age_days": 2},
        )
        self.assertEqual(
            measurement_age("2026-09-21", current),
            {"measurement_status": "future", "measurement_age_days": -1},
        )

    def test_invalid_and_none_are_unknown(self):
        current = date(2026, 9, 20)
        expected = {"measurement_status": "unknown", "measurement_age_days": None}
        self.assertEqual(measurement_age(None, current), expected)
        self.assertEqual(measurement_age("malformed", current), expected)

    def test_current_date_is_required(self):
        with self.assertRaises(TypeError):
            measurement_age("2026-09-20")
        with self.assertRaises(TypeError):
            garmin_source_freshness(GarminSyncStatus.from_state({}))


class GarminSourceFreshnessTests(unittest.TestCase):
    def test_only_dict_sources_are_projected(self):
        snapshot = {
            "source_freshness": {
                "sleep": {"freshness": "current", "observed_at": "2026-09-20"},
                "invalid": None,
                "other": "not-a-dict",
            }
        }
        self.assertEqual(
            garmin_source_freshness(
                GarminSyncStatus.from_state(snapshot), date(2026, 9, 20)
            ),
            {
                "sleep": {
                    "freshness": "current",
                    "observed_at": "2026-09-20",
                    "measurement_status": "today",
                    "measurement_age_days": 0,
                }
            },
        )
