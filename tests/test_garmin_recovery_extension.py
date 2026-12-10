"""Garmin recovery extension: HRV metadata, stress, resting energy and Body Battery.

Synthetic Garmin sections only; no account, network or real data is used.
"""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from backend.canonical.vocabulary import (
    MetricKind,
    ObservationAggregation,
    SourceKind,
)
from backend.providers.garmin_health_mapping import map_garmin_health

ZONE = ZoneInfo("Europe/Berlin")
RETRIEVED_AT = datetime(2026, 10, 11, 6, 0, tzinfo=UTC)
DAY = "2026-10-10"


def _map(sections: object) -> list:
    return list(
        map_garmin_health(sections, zone=ZONE, retrieved_at=RETRIEVED_AT).records
    )


def _of(kind: MetricKind, sections: object) -> list:
    return [obs for obs in _map(sections) if obs.kind is kind]


class StressTests(unittest.TestCase):
    def stress(self, record: dict) -> list:
        return _of(
            MetricKind.STRESS, {"daily_stats": [{"calendarDate": DAY, **record}]}
        )

    def test_flat_daily_mean_is_stored_on_the_provider_scale(self) -> None:
        (stress,) = self.stress({"averageStressLevel": 34})
        self.assertEqual(stress.value.value, 34.0)
        self.assertEqual(stress.observed_on.isoformat(), DAY)
        self.assertIs(stress.aggregation, ObservationAggregation.MEAN)
        self.assertIs(stress.provenance.source_kind, SourceKind.PROVIDER_REPORTED)

    def test_nested_range_value_is_read_and_a_flat_value_wins(self) -> None:
        (nested,) = self.stress({"stress": {"avgLevel": 27}})
        self.assertEqual(nested.value.value, 27.0)
        (flat,) = self.stress({"stress": {"avgLevel": 27}, "averageStressLevel": 30})
        self.assertEqual(flat.value.value, 30.0)

    def test_zero_is_a_measurement(self) -> None:
        (stress,) = self.stress({"averageStressLevel": 0})
        self.assertEqual(stress.value.value, 0.0)

    def test_missing_and_invalid_values_are_not_measurements(self) -> None:
        self.assertEqual(self.stress({"totalSteps": 10}), [])
        for value in (-1, -2, 101, "high"):
            with self.subTest(value=value):
                result = map_garmin_health(
                    {
                        "daily_stats": [
                            {"calendarDate": DAY, "averageStressLevel": value}
                        ]
                    },
                    zone=ZONE,
                    retrieved_at=RETRIEVED_AT,
                )
                self.assertEqual(
                    [o for o in result.records if o.kind is MetricKind.STRESS], []
                )
                self.assertTrue(result.issues)

    def test_subjective_stress_is_never_read(self) -> None:
        self.assertEqual(self.stress({"stress": 3, "stressLevel": 2}), [])


class RestingEnergyTests(unittest.TestCase):
    def test_reported_resting_energy_is_a_provider_total(self) -> None:
        (resting,) = _of(
            MetricKind.DAILY_ENERGY_RESTING,
            {"daily_stats": [{"calendarDate": DAY, "bmrKilocalories": 1750}]},
        )
        self.assertEqual(resting.value.value, 1750.0)
        self.assertIs(resting.aggregation, ObservationAggregation.TOTAL)
        self.assertIs(resting.provenance.source_kind, SourceKind.PROVIDER_REPORTED)

    def test_absent_resting_energy_is_not_estimated(self) -> None:
        self.assertEqual(
            _of(
                MetricKind.DAILY_ENERGY_RESTING,
                {
                    "daily_stats": [
                        {
                            "calendarDate": DAY,
                            "totalKilocalories": 2400,
                            "activeKilocalories": 600,
                        }
                    ]
                },
            ),
            [],
        )


if __name__ == "__main__":
    unittest.main()
