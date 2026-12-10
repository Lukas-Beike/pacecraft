"""Tests for the pure Garmin health mapper.

Fixtures are read from tests/fixtures/providers/garmin with the standard library
only. No provider, network, database or real data directory is involved.
"""

from __future__ import annotations

import json
import unittest
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

from backend.athlete.body_records import weighins
from backend.canonical.mapping import IssueReason, MappingResult
from backend.canonical.records import Observation
from backend.canonical.vocabulary import (
    MetricKind,
    ProviderId,
    RecordingOrigin,
    SourceKind,
    Sport,
)
from backend.providers.garmin import merge_weight_snapshots
from backend.providers.garmin_health_mapping import (
    GARMIN_LABEL,
    MAPPER_VERSION,
    map_garmin_health,
    weigh_in_days,
)

type Triple = tuple[str | None, str, IssueReason]

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "providers" / "garmin"
ZONE = ZoneInfo("Europe/Berlin")
RETRIEVED_AT = datetime(2026, 10, 11, 6, 0, tzinfo=ZONE)
DAY = "2026-10-10"

SNAPSHOT_SECTIONS = ("weight", "daily_stats")

# (kind, value, observed_on, sport or "-") for every observation in the fixtures.
EXPECTED_FIXTURE_ROWS: list[tuple[str, float, str, str]] = [
    ("weight", 72.1, "2026-10-08", "-"),
    ("weight", 71.5, "2026-10-10", "-"),
    ("steps", 8421.0, "2026-10-10", "-"),
    ("floors", 7.0, "2026-10-10", "-"),
    ("daily_energy_total", 2310.0, "2026-10-10", "-"),
]

EXPECTED_FIXTURE_ISSUES: list[Triple] = []

# (label, sections, expected issues, expected observation count)
GARBAGE_CASES: list[tuple[str, dict[str, object], list[Triple], int]] = [
    (
        "section is a number",
        {"daily_stats": 5},
        [(None, "daily_stats", IssueReason.INVALID_TYPE)],
        0,
    ),
    (
        "record has no date",
        {"daily_stats": [{"totalSteps": 8421}]},
        [("daily_stats[0]", "calendarDate", IssueReason.MISSING)],
        0,
    ),
    (
        "steps are a boolean",
        {"daily_stats": [{"calendarDate": DAY, "totalSteps": True}]},
        [("daily_stats[0]", "totalSteps", IssueReason.INVALID_NUMBER)],
        0,
    ),
    (
        "weight is a boolean",
        {"weight": {"calendarDate": DAY, "weight": True, "unitKey": "kg"}},
        [("weight[0]", "weight", IssueReason.INVALID_NUMBER)],
        0,
    ),
    (
        "weight declared in kilograms is not reinterpreted as grams",
        {"weight": {"calendarDate": DAY, "weight": 72100, "unitKey": "kg"}},
        [("weight[0]", "weight", IssueReason.OUT_OF_RANGE)],
        0,
    ),
    (
        "weight has an unknown unit",
        {"weight": {"calendarDate": DAY, "weight": 72, "unitKey": "stone"}},
        [("weight[0]", "weight", IssueReason.UNKNOWN_VALUE)],
        0,
    ),
    (
        "weight unit is not text",
        {"weight": {"calendarDate": DAY, "weight": 72, "unitKey": 5}},
        [("weight[0]", "weight", IssueReason.UNKNOWN_VALUE)],
        0,
    ),
    (
        "weight record has no date",
        {"weight": [{"weight": 72100, "unitKey": "gram"}]},
        [("weight[0]", "calendarDate", IssueReason.MISSING)],
        0,
    ),
    (
        "body fat above 80 keeps the weight",
        {
            "weight": {
                "calendarDate": DAY,
                "weight": 72100,
                "unitKey": "gram",
                "bodyFat": 150,
            }
        },
        [("weight[0]", "bodyFat", IssueReason.OUT_OF_RANGE)],
        1,
    ),
    (
        "body fat is text",
        {
            "weight": {
                "calendarDate": DAY,
                "weight": 72100,
                "unitKey": "gram",
                "bodyFat": "lots",
            }
        },
        [("weight[0]", "bodyFat", IssueReason.INVALID_NUMBER)],
        1,
    ),
    (
        "weight is text but body fat is kept",
        {
            "weight": {
                "calendarDate": DAY,
                "weight": "heavy",
                "unitKey": "kg",
                "bodyFat": 18.5,
            }
        },
        [("weight[0]", "weight", IssueReason.INVALID_NUMBER)],
        1,
    ),
    (
        "device-keyed training status without devices maps nothing",
        {"daily_training_status": {"mostRecentTrainingStatus": {}}},
        [],
        0,
    ),
    (
        "weight date does not exist",
        {"weight": [{"calendarDate": "2026-02-30", "weight": 72, "unitKey": "kg"}]},
        [("weight[0]", "calendarDate", IssueReason.INVALID_TYPE)],
        0,
    ),
    (
        "weight and body fat record has no date and is reported once",
        {"weight": [{"weight": 72, "unitKey": "kg", "bodyFat": 18}]},
        [("weight[0]", "calendarDate", IssueReason.MISSING)],
        0,
    ),
    (
        "body fat record has no date",
        {"weight": [{"bodyFat": 18.5}]},
        [("weight[0]", "calendarDate", IssueReason.MISSING)],
        0,
    ),
    (
        "weight has only an unreadable epoch",
        {"weight": [{"timestampGMT": 1e300, "weight": 72, "unitKey": "kg"}]},
        [("weight[0]", "calendarDate", IssueReason.MISSING)],
        0,
    ),
    (
        "body fat unit is unknown",
        {"weight": {"calendarDate": DAY, "bodyFat": 18, "bodyFatUnit": "stone"}},
        [("weight[0]", "bodyFat", IssueReason.UNKNOWN_VALUE)],
        0,
    ),
    (
        "body fat unit is not text",
        {"weight": {"calendarDate": DAY, "bodyFat": 18, "bodyFatUnit": 5}},
        [("weight[0]", "bodyFat", IssueReason.UNKNOWN_VALUE)],
        0,
    ),
    (
        "scalar weight section is reported once",
        {"weight": 72.5},
        [(None, "weight", IssueReason.INVALID_TYPE)],
        0,
    ),
    (
        "scalar weight entries are reported by index",
        {"weight": ["x", 5, None]},
        [
            ("weight[0]", "weight", IssueReason.INVALID_TYPE),
            ("weight[1]", "weight", IssueReason.INVALID_TYPE),
        ],
        0,
    ),
    (
        "weight unit made only of symbols is unknown",
        {"weight": {"calendarDate": DAY, "weight": 72, "unitKey": "%"}},
        [("weight[0]", "weight", IssueReason.UNKNOWN_VALUE)],
        0,
    ),
    (
        "body fat unit made only of symbols is unknown",
        {"weight": {"calendarDate": DAY, "bodyFat": 18, "bodyFatUnit": "-"}},
        [("weight[0]", "bodyFat", IssueReason.UNKNOWN_VALUE)],
        0,
    ),
    (
        "invalid date on a weight object without a value is reported",
        {"weight": {"calendarDate": "soon", "weight": {"unitKey": "kg"}}},
        [("weight[0]", "calendarDate", IssueReason.INVALID_TYPE)],
        0,
    ),
    (
        "epoch too large for a float has no readable day",
        {"weight": {"timestampGMT": 10**400, "weight": 72, "unitKey": "kg"}},
        [("weight[0]", "calendarDate", IssueReason.MISSING)],
        0,
    ),
]


def _fixture(name: str) -> object:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _fixture_sections() -> dict[str, object]:
    return {name: _fixture(name) for name in SNAPSHOT_SECTIONS}


def _map(
    sections: object,
    *,
    retrieved_at: datetime = RETRIEVED_AT,
    zone: tzinfo = ZONE,
) -> MappingResult[Observation]:
    return map_garmin_health(sections, zone=zone, retrieved_at=retrieved_at)


def _rows(result: MappingResult[Observation]) -> list[tuple[str, float, str, str]]:
    return sorted(
        (
            obs.kind.value,
            obs.value.value,
            obs.observed_on.isoformat(),
            "-" if obs.sport is None else obs.sport.value,
        )
        for obs in result.records
    )


def _issues(result: MappingResult[Observation]) -> list[Triple]:
    return [(issue.record_ref, issue.field, issue.reason) for issue in result.issues]


def _find(
    result: MappingResult[Observation],
    kind: MetricKind,
    sport: Sport | None = None,
) -> Observation:
    matches = [obs for obs in result.records if obs.kind is kind and obs.sport is sport]
    if len(matches) != 1:
        raise AssertionError(f"expected one {kind} observation, found {len(matches)}")
    return matches[0]


class FixtureSnapshotTests(unittest.TestCase):
    def test_fixture_snapshot_maps_expected_observations(self) -> None:
        result = _map(_fixture_sections())

        self.assertEqual(_rows(result), sorted(EXPECTED_FIXTURE_ROWS))
        self.assertEqual(_issues(result), EXPECTED_FIXTURE_ISSUES)

    def test_fixture_observations_carry_no_timestamp(self) -> None:
        result = _map(_fixture_sections())

        self.assertTrue(result.records)
        for obs in result.records:
            self.assertIsNone(obs.observed_at)
            self.assertEqual(obs.value.unit, obs.kind.unit)


class AliasAndUnitTests(unittest.TestCase):
    def test_multiple_records_in_a_list_each_map(self) -> None:
        result = _map(
            {
                "daily_stats": [
                    {"calendarDate": "2026-10-09", "totalSteps": 7000},
                    {"calendarDate": "2026-10-10", "totalSteps": 8421},
                ]
            }
        )

        self.assertEqual(
            _rows(result),
            [
                ("steps", 7000.0, "2026-10-09", "-"),
                ("steps", 8421.0, "2026-10-10", "-"),
            ],
        )

    def test_weight_converts_declared_units_to_kilograms(self) -> None:
        cases: list[tuple[str, float, float]] = [
            ("gram", 72100, 72.1),
            ("g", 72100, 72.1),
            (" Gram ", 72100, 72.1),
            ("kilogram", 72.4, 72.4),
            ("kg", 72.4, 72.4),
            ("lb", 160, 72.57),
            ("Pounds", 160, 72.57),
        ]
        for unit, raw, expected in cases:
            with self.subTest(unit=unit):
                result = _map(
                    {"weight": {"calendarDate": DAY, "weight": raw, "unitKey": unit}}
                )
                self.assertEqual(len(result.records), 1)
                obs = result.records[0]
                self.assertEqual(obs.kind, MetricKind.WEIGHT)
                self.assertEqual(obs.value.unit, "kg")
                self.assertAlmostEqual(obs.value.value, expected, places=2)

    def test_weight_without_unit_uses_the_legacy_magnitude_guess(self) -> None:
        # The legacy reader divides values above 300 by 1000 when no unit is given.
        cases: list[tuple[float, float]] = [(72100, 72.1), (72.4, 72.4), (300, 300)]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                result = _map({"weight": {"calendarDate": DAY, "weight": raw}})
                self.assertEqual(_rows(result), [("weight", expected, DAY, "-")])
                self.assertEqual(_issues(result), [])

    def test_nested_weights_inherit_the_date_and_accept_key_aliases(self) -> None:
        result = _map(
            {
                "weight": {
                    "calendarDate": "2026-08-30",
                    "entries": [
                        {"weightKg": 70},
                        {"weight_kg": 70},
                        {"date": "2026-08-31", "weight": 71},
                    ],
                }
            }
        )

        self.assertEqual(
            _rows(result),
            [
                ("weight", 70.0, "2026-08-30", "-"),
                ("weight", 70.0, "2026-08-30", "-"),
                ("weight", 71.0, "2026-08-31", "-"),
            ],
        )

    def test_weight_list_cap_and_excluded_summary_keys(self) -> None:
        entries = [
            {"date": "2026-08-30", "weightKg": 70 + index / 100} for index in range(501)
        ]
        result = _map(
            {
                "weight": {
                    "records": entries,
                    "minWeight": {"date": "2026-08-30", "weightKg": 999},
                    "max-weight": {"date": "2026-08-30", "weightKg": 999},
                    "weightDelta": {"date": "2026-08-30", "weightKg": 999},
                    "totalAverage": {"weightKg": 71.0},
                }
            }
        )

        values = [obs.value.value for obs in result.records]
        self.assertEqual((len(values), values[0], values[-1]), (500, 70.0, 74.99))
        self.assertEqual(result.issues, ())

    def test_weight_bounds_are_inclusive_in_kilograms(self) -> None:
        cases: list[tuple[dict[str, object], float | None]] = [
            ({"weightKg": 30}, 30.0),
            ({"weight_kg": 300}, 300.0),
            ({"weight": 154.323583, "unit": "lb"}, 70.0),
            ({"weight": 71000}, 71.0),
            ({"weight": 29.99}, None),
            ({"weight": 300.01}, None),
        ]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                result = _map({"weight": [{"calendarDate": DAY, **fields}]})
                if expected is None:
                    self.assertEqual(result.records, ())
                    self.assertEqual(
                        _issues(result),
                        [("weight[0]", "weight", IssueReason.OUT_OF_RANGE)],
                    )
                else:
                    (obs,) = result.records
                    self.assertAlmostEqual(obs.value.value, expected, places=2)

    def test_whitespace_weight_unit_uses_the_magnitude_guess(self) -> None:
        result = _map(
            {"weight": {"calendarDate": DAY, "weight": 72100, "unitKey": "  "}}
        )

        self.assertEqual(_rows(result), [("weight", 72.1, DAY, "-")])

    def test_nested_weight_without_a_value_is_silent(self) -> None:
        result = _map({"weight": {"calendarDate": DAY, "weight": {"unitKey": "kg"}}})

        self.assertEqual(result.records, ())
        self.assertEqual(result.issues, ())

    def test_unreadable_timestamps_leave_observed_at_empty(self) -> None:
        for timestamp in (True, 1e300, "soon, later today"):
            with self.subTest(timestamp=timestamp):
                result = _map(
                    {
                        "weight": {
                            "calendarDate": DAY,
                            "weight": 72,
                            "unitKey": "kg",
                            "timestampGMT": timestamp,
                        }
                    }
                )
                self.assertEqual(len(result.records), 1)
                self.assertIsNone(result.records[0].observed_at)

    def test_body_fat_records_do_not_share_weight_record_ids(self) -> None:
        result = _map(
            {
                "weight": [
                    {
                        "calendarDate": DAY,
                        "minWeight": {
                            "calendarDate": DAY,
                            "bodyFat": 20,
                            "unitKey": "%",
                        },
                    },
                    {"calendarDate": DAY, "weight": 70, "unitKey": "kg"},
                ]
            }
        )

        ids = sorted(obs.provenance.source_record_id or "" for obs in result.records)
        self.assertEqual(ids, ["body_fat:2026-10-10:1", "weight:2026-10-10:1"])

    def test_weight_is_read_from_weigh_in_section_aliases(self) -> None:
        for section in ("weigh_ins", "weighIns"):
            with self.subTest(section=section):
                result = _map(
                    {section: [{"calendarDate": DAY, "weight": 71.5, "unitKey": "kg"}]}
                )
                self.assertEqual(_rows(result), [("weight", 71.5, DAY, "-")])

    def test_weight_records_carry_timestamp_and_index_record_id(self) -> None:
        result = _map(
            {
                "weight": [
                    {
                        "calendarDate": DAY,
                        "weight": 72.1,
                        "unitKey": "kg",
                        "timestampGMT": "2026-10-10T06:30:00Z",
                    },
                    {"calendarDate": DAY, "weight": 71.9, "unitKey": "kg"},
                ]
            }
        )

        first, second = result.records
        self.assertEqual(first.observed_at, datetime(2026, 10, 10, 6, 30, tzinfo=UTC))
        self.assertIsNone(second.observed_at)
        self.assertEqual(first.provenance.source_record_id, f"weight:{DAY}:0")
        self.assertEqual(second.provenance.source_record_id, f"weight:{DAY}:1")

    def test_manual_weigh_in_is_provider_reported_and_recorded_by_manual(
        self,
    ) -> None:
        # #1672: a weigh-in typed into Garmin Connect is not a scale measurement.
        result = _map(
            {
                "weight": [
                    {
                        "calendarDate": DAY,
                        "weight": 72.1,
                        "unitKey": "kg",
                        "sourceType": "MANUAL",
                    },
                    {
                        "calendarDate": DAY,
                        "weight": 71.9,
                        "unitKey": "kg",
                        "sourceType": "INDEX_SCALE",
                    },
                ]
            }
        )

        manual, scale = result.records
        self.assertIs(manual.provenance.source_kind, SourceKind.PROVIDER_REPORTED)
        self.assertIs(manual.provenance.recorded_by, RecordingOrigin.MANUAL)
        self.assertIs(manual.provenance.provider, ProviderId.GARMIN)
        self.assertIs(scale.provenance.source_kind, SourceKind.DEVICE_MEASURED)
        self.assertIs(scale.provenance.recorded_by, RecordingOrigin.GARMIN)

    def test_weight_unit_alias_precedence(self) -> None:
        cases: list[dict[str, object]] = [
            {"unitKey": "gram", "unit": "lb", "weight": 72100},
            {"unit": "kg", "weight": 72.4},
            {"weightUnit": "kg", "weight": 72.4},
        ]
        expected = [72.1, 72.4, 72.4]
        for fields, value in zip(cases, expected, strict=True):
            with self.subTest(fields=fields):
                result = _map({"weight": {"calendarDate": DAY, **fields}})
                self.assertAlmostEqual(result.records[0].value.value, value, places=6)

    def test_body_fat_accepts_every_alias_without_weight(self) -> None:
        for alias in (
            "bodyFat",
            "body_fat",
            "bodyFatPercent",
            "bodyFatPercentage",
            "fatPercent",
        ):
            with self.subTest(alias=alias):
                result = _map({"weight": {"calendarDate": DAY, alias: 18.5}})
                self.assertEqual(_rows(result), [("body_fat", 18.5, DAY, "-")])
                self.assertEqual(
                    result.records[0].provenance.source_kind,
                    SourceKind.DEVICE_MEASURED,
                )

    def test_weight_daily_weight_summaries_nested_without_unit_maps_grams(self) -> None:
        # The recorded range answer also holds the undated aggregate ``totalAverage``
        # (#2467): it is no weigh-in, so it maps nothing and reports no issue.
        result = _map(
            {
                "weight": {
                    "dailyWeightSummaries": [
                        {
                            "summaryDate": "2026-09-07",
                            "latestWeight": {
                                "weight": 72800,
                            },
                        }
                    ],
                    "totalAverage": {
                        "from": 1788566400000,
                        "until": 1788652799999,
                        "weight": 72800.0,
                        "bodyFat": 18.5,
                    },
                }
            }
        )
        self.assertEqual(result.issues, ())
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].kind, MetricKind.WEIGHT)
        self.assertEqual(result.records[0].value.value, 72.8)
        self.assertEqual(result.records[0].observed_on, date(2026, 9, 7))
        self.assertEqual(
            result.records[0].provenance.source_record_id, "weight:2026-09-07:0"
        )

    def test_nested_weight_unit_and_body_fat_are_preserved(self) -> None:
        result = _map(
            {
                "weight": {
                    "dailyWeightSummaries": [
                        {
                            "summaryDate": DAY,
                            "latestWeight": {
                                "weight": 160,
                                "unit": "lb",
                                "bodyFat": 18,
                            },
                        }
                    ]
                }
            }
        )
        self.assertEqual(len(result.records), 2)
        self.assertAlmostEqual(result.records[0].value.value, 72.5747792)
        self.assertEqual(result.records[1].kind, MetricKind.BODY_FAT)
        self.assertEqual(result.records[1].value.value, 18)

    def test_nested_unitless_weight_uses_garmin_grams_without_guessing(self) -> None:
        result = _map(
            {
                "weight": {
                    "dailyWeightSummaries": [
                        {
                            "summaryDate": DAY,
                            "latestWeight": {"weight": 72.8},
                        }
                    ]
                }
            }
        )
        self.assertEqual(result.records, ())
        self.assertEqual(result.issues[0].reason, IssueReason.OUT_OF_RANGE)


class TimeAndZoneTests(unittest.TestCase):
    def test_naive_retrieved_at_is_rejected(self) -> None:
        naive = datetime(2026, 10, 11, 6, 0)  # noqa: DTZ001
        with self.assertRaises(ValueError):
            _map({}, retrieved_at=naive)


class ProvenanceTests(unittest.TestCase):
    def test_source_kinds_and_record_ids_are_set_per_metric(self) -> None:
        result = _map(
            {
                "daily_stats": {
                    "calendarDate": DAY,
                    "totalSteps": 8421,
                    "totalKilocalories": 2310,
                },
            }
        )

        cases: list[tuple[MetricKind, Sport | None, SourceKind, str]] = [
            (
                MetricKind.STEPS,
                None,
                SourceKind.DEVICE_MEASURED,
                f"daily_stats:{DAY}",
            ),
            (
                MetricKind.DAILY_ENERGY_TOTAL,
                None,
                SourceKind.PROVIDER_REPORTED,
                f"daily_stats:{DAY}",
            ),
        ]
        for kind, sport, source_kind, record_id in cases:
            with self.subTest(kind=kind.value):
                obs = _find(result, kind, sport)
                self.assertEqual(obs.provenance.source_kind, source_kind)
                self.assertEqual(obs.provenance.source_record_id, record_id)
                self.assertEqual(obs.provenance.provider, ProviderId.GARMIN)
                self.assertEqual(obs.provenance.recorded_by, RecordingOrigin.GARMIN)
                self.assertEqual(obs.provenance.retrieved_at, RETRIEVED_AT)
                self.assertEqual(obs.provenance.label, GARMIN_LABEL)
                self.assertIsNone(obs.observed_at)

    def test_observations_for_one_record_share_a_record_id(self) -> None:
        result = _map({"daily_stats": {"calendarDate": DAY, "totalSteps": 8421}})
        self.assertEqual(
            result.records[0].provenance.source_record_id, f"daily_stats:{DAY}"
        )

    def test_list_payloads_include_index_in_source_record_id(self) -> None:
        result = _map(
            {
                "daily_stats": [
                    {"calendarDate": DAY, "totalSteps": 7000},
                    {"calendarDate": DAY, "totalSteps": 8421},
                ]
            }
        )
        self.assertEqual(len(result.records), 2)
        self.assertEqual(
            result.records[0].provenance.source_record_id, f"daily_stats:{DAY}:0"
        )
        self.assertEqual(
            result.records[1].provenance.source_record_id, f"daily_stats:{DAY}:1"
        )


class DailyStatsTests(unittest.TestCase):
    def test_daily_stats_map_counts_and_energy_with_units(self) -> None:
        result = _map(
            {
                "daily_stats": {
                    "summaryDate": DAY,
                    "steps": 0,
                    "floorsUp": 3,
                    "totalCalories": "2400",
                    "activeKilocalories": 610,
                }
            }
        )

        self.assertEqual(
            _rows(result),
            [
                ("daily_energy_active", 610.0, DAY, "-"),
                ("daily_energy_total", 2400.0, DAY, "-"),
                ("floors", 3.0, DAY, "-"),
                ("steps", 0.0, DAY, "-"),
            ],
        )
        self.assertEqual(_find(result, MetricKind.STEPS).value.unit, "count")
        self.assertEqual(
            _find(result, MetricKind.DAILY_ENERGY_TOTAL).value.unit, "kcal"
        )
        self.assertIs(
            _find(result, MetricKind.STEPS).provenance.source_kind,
            SourceKind.DEVICE_MEASURED,
        )
        self.assertIs(
            _find(result, MetricKind.DAILY_ENERGY_ACTIVE).provenance.source_kind,
            SourceKind.PROVIDER_REPORTED,
        )
        self.assertEqual(_issues(result), [])

    def test_daily_stats_map_the_nested_range_endpoint_shape(self) -> None:
        result = _map(
            {
                "daily_stats": [
                    {
                        "calendarDate": DAY,
                        "calories": {
                            "burnedResting": 1800,
                            "burnedActive": 610,
                            "burnedTotal": 2410,
                        },
                        "movement": {
                            "steps": {"goal": 8000, "value": 9123},
                            "floorsAscended": {"goal": 10, "value": 12},
                        },
                    }
                ]
            }
        )

        self.assertEqual(
            _rows(result),
            [
                ("daily_energy_active", 610.0, DAY, "-"),
                ("daily_energy_resting", 1800.0, DAY, "-"),
                ("daily_energy_total", 2410.0, DAY, "-"),
                ("floors", 12.0, DAY, "-"),
                ("steps", 9123.0, DAY, "-"),
            ],
        )
        self.assertEqual(_issues(result), [])

    def test_daily_stats_map_the_wellness_days_end_as_minutes_after_midnight(
        self,
    ) -> None:
        # #3530: the day summary's wellness data ends at its local end time; a
        # day still counting ends early (12:18 = minute 738), a finished one at
        # the next midnight (1440). The flat per-day alias reads the same.
        # The nested wellnessChronology key is primary, local before GMT; the
        # flat names are aliases. GMT text and epoch milliseconds (UTC) read in
        # the profile's zone (Berlin, UTC+2 on DAY).
        next_day = (date.fromisoformat(DAY) + timedelta(days=1)).isoformat()
        epoch_ms = datetime.fromisoformat(f"{DAY}T10:18:00+00:00").timestamp() * 1000
        for label, record, minute in (
            ("nested local", {"wellnessChronology": {"endTimestampLocal": f"{DAY}T12:18:00.0",
                                                      "endTimestampGmt": f"{DAY}T05:00:00.0"}}, 738.0),
            ("nested gmt", {"wellnessChronology": {"endTimestampGmt": f"{DAY}T10:18:00.0"}}, 738.0),
            ("nested epoch ms", {"wellnessChronology": {"endTimestampLocal": epoch_ms}}, 738.0),
            ("finished", {"wellnessChronology": {"endTimestampLocal": f"{next_day}T00:00:00.0"}}, 1440.0),
            ("nested before flat", {"wellnessChronology": {"endTimestampLocal": f"{DAY}T12:18:00"},
                                    "wellnessEndTimeLocal": f"{DAY}T07:05:00"}, 738.0),
            ("flat local", {"endTimestampLocal": f"{DAY}T07:05:00.0"}, 425.0),
            ("flat gmt epoch", {"endTimestampGmt": epoch_ms}, 738.0),
            ("flat wellness local", {"wellnessEndTimeLocal": f"{DAY}T07:05:00.0"}, 425.0),
            ("flat wellness gmt", {"wellnessEndTimeGmt": f"{DAY}T05:05:00.0"}, 425.0),
        ):  # fmt: skip
            with self.subTest(label):
                result = _map({"daily_stats": [{"calendarDate": DAY, **record}]})
                self.assertEqual(
                    [("daily_wellness_end", minute, DAY, "-")], _rows(result)
                )
                self.assertEqual(_issues(result), [])
        # Unreadable or before the day: no value, and no issue for an extra field.
        for raw in ("12:18", "not a time", f"{DAY[:8]}01T23:00:00"):
            with self.subTest(raw=raw):
                result = _map(
                    {
                        "daily_stats": [
                            {"calendarDate": DAY, "wellnessEndTimeLocal": raw}
                        ]
                    }
                )
                self.assertEqual([], _rows(result))

    def test_daily_stats_map_hydration_intensity_minutes_and_daytime_spo2(
        self,
    ) -> None:
        # #4798: synthetic shapes; no recorded answer shows these blocks. The
        # SDK's flat names and the range endpoint's nested ones read alike; the
        # whole-day pulse ox is never the night SPO2.
        expected = [
            ("daytime_spo2", 96.0, DAY, "-"),
            ("daytime_spo2_lowest", 88.0, DAY, "-"),
            ("hydration_activity_intake", 250.0, DAY, "-"),
            ("hydration_goal", 2800.0, DAY, "-"),
            ("hydration_intake", 1500.0, DAY, "-"),
            ("intensity_minutes_goal", 150.0, DAY, "-"),
            ("intensity_minutes_moderate", 31.0, DAY, "-"),
            ("intensity_minutes_vigorous", 12.0, DAY, "-"),
            ("sweat_loss", 700.0, DAY, "-"),
        ]
        flat = {
            "valueInML": 1500,
            "goalInML": 2800,
            "sweatLossInML": 700,
            "activityIntakeInML": 250,
            "moderateIntensityMinutes": 31,
            "vigorousIntensityMinutes": 12,
            "intensityMinutesGoal": 150,
            "averageSpo2": 96,
            "lowestSpo2": 88,
        }
        nested = {
            "hydration": {
                "intakeInML": 1500,
                "goalInML": 2800,
                "sweatLossInML": 700,
                "activityIntakeInML": 250,
            },
            "intensityMinutes": {"moderate": 31, "vigorousMinutes": 12, "goal": 150},
            "pulseOx": {"avgValue": 96, "lowest": 88},
            "jetLag": {"someKey": 3},
        }
        for label, record in (("flat", flat), ("nested", nested)):
            with self.subTest(label):
                result = _map({"daily_stats": [{"calendarDate": DAY, **record}]})
                self.assertEqual(expected, _rows(result))
                self.assertEqual([], _issues(result))
                self.assertTrue(
                    {"spo2", "spo2_lowest"}.isdisjoint(row[0] for row in _rows(result))
                )
        # A flat value wins over its nested alias; the first nested name wins.
        mixed = _map(
            {
                "daily_stats": [
                    {
                        "calendarDate": DAY,
                        "averageSpo2": 97,
                        "pulseOx": {"avgValue": 90, "average": 91},
                        "hydration": {"valueInML": 100, "intakeInML": 200},
                    }
                ]
            }
        )
        self.assertEqual(
            [("daytime_spo2", 97.0, DAY, "-"), ("hydration_intake", 100.0, DAY, "-")],
            _rows(mixed),
        )
        # An object at a guessed path is no value: the next path stands.
        shaped = _map(
            {
                "daily_stats": [
                    {
                        "calendarDate": DAY,
                        "intensityMinutes": {
                            "moderate": {"value": 5},
                            "moderateMinutes": 31,
                        },
                    }
                ]
            }
        )
        self.assertEqual(
            [("intensity_minutes_moderate", 31.0, DAY, "-")], _rows(shaped)
        )
        self.assertEqual([], _issues(shaped))
        spo2 = _find(result, MetricKind.DAYTIME_SPO2)
        self.assertEqual("daytime", spo2.provenance.context.window)
        self.assertEqual("Garmin Connect", spo2.provenance.label)

    def test_daily_stats_hydration_and_pulse_ox_skip_zero_and_null(self) -> None:
        result = _map(
            {
                "daily_stats": [
                    {
                        "calendarDate": DAY,
                        "hydration": {"valueInML": 0, "goalInML": None},
                        "intensityMinutes": {"moderate": 0, "vigorous": None},
                        "pulseOx": {"avgValue": 0, "lowestValue": None},
                        "moderateIntensityMinutes": 0,
                    }
                ]
            }
        )
        self.assertEqual([], _rows(result))
        self.assertEqual([], _issues(result))

    def test_daily_stats_counts_are_rounded_like_the_serving_reader(self) -> None:
        result = _map(
            {
                "daily_stats": {
                    "calendarDate": DAY,
                    "totalSteps": 1000.6,
                    "floorsAscended": 4.4,
                }
            }
        )

        self.assertEqual(
            _rows(result), [("floors", 4.0, DAY, "-"), ("steps", 1001.0, DAY, "-")]
        )

    def test_daily_stats_wrapped_records_are_read(self) -> None:
        result = _map(
            {"daily_stats": {"records": [{"calendarDate": DAY, "totalSteps": 1000}]}}
        )

        self.assertEqual(_rows(result), [("steps", 1000.0, DAY, "-")])
        self.assertEqual(_issues(result), [])

    def test_daily_stats_outside_bounds_or_undated_are_reported(self) -> None:
        result = _map(
            {
                "daily_stats": [
                    {
                        "calendarDate": DAY,
                        "totalSteps": 250_000,
                        "totalKilocalories": 0,
                    },
                    {"totalSteps": 100},
                ]
            }
        )

        self.assertEqual(result.records, ())
        self.assertEqual(
            _issues(result),
            [
                ("daily_stats[0]", "totalSteps", IssueReason.OUT_OF_RANGE),
                ("daily_stats[0]", "totalKilocalories", IssueReason.OUT_OF_RANGE),
                ("daily_stats[1]", "calendarDate", IssueReason.MISSING),
            ],
        )


def _weigh_in(day: str, grams: float, pk: int) -> dict[str, object]:
    """One reading in the range answer's ``latestWeight`` shape, with null fields."""
    return {
        "samplePk": pk,
        "calendarDate": day,
        "weight": grams,
        "sourceType": "INDEX_SCALE",
        "timestampGMT": f"{day}T06:00:00",
        **dict.fromkeys(("bmi", "bodyFat", "bodyWater", "boneMass", "muscleMass")),
        **dict.fromkeys(("physiqueRating", "visceralFat", "metabolicAge")),
    }


def _summaries(start: date, days: int) -> list[dict[str, object]]:
    return [
        {
            "summaryDate": (day := (start + timedelta(days=i)).isoformat()),
            "numOfWeightEntries": 1,
            "latestWeight": _weigh_in(day, 72000.0, i),
            "allWeightMetrics": [_weigh_in(day, 72000.0, i)],
        }
        for i in range(days)
    ]


class WeighInOnlyTests(unittest.TestCase):
    """#3718: only Garmin's weigh-ins are weights, and a long envelope keeps them all."""

    def weight_days(self, sections: object) -> list[str]:
        return sorted(
            {
                o.observed_on.isoformat()
                for o in _map(sections).records
                if o.kind is MetricKind.WEIGHT
            }
        )

    def test_history_weight_on_a_day_without_a_weigh_in_is_no_weigh_in(self) -> None:
        sections = {
            "performance_history": [
                {"date": "2026-08-14", "metrics": {"weight_kg": 76.0}}
            ],
            "weight": [{"dailyWeightSummaries": _summaries(date(2026, 9, 12), 1)}],
        }
        self.assertEqual(self.weight_days(sections), ["2026-09-12"])
        # The weigh-in line, and so the 6-month deficit, starts at the real one.
        self.assertEqual(list(weighins(_map(sections).records)), [date(2026, 9, 12)])

    def test_a_weigh_in_also_maps_its_body_composition_values(self) -> None:
        """#4799: grams become kilograms, null and 0 are no measure, an
        implausible value is an issue, each kind keeps the weight's day."""
        reading = {
            **_weigh_in("2026-09-12", 72000.0, 3),
            "bodyWater": 55.5,
            "boneMass": 3100,
            "muscleMass": 61250,
            "visceralFat": 7,
            "metabolicAge": 34,
            "physiqueRating": 0,
            "bmi": 23.4,
        }
        result = _map(
            {
                "weight": [
                    {
                        "dailyWeightSummaries": [
                            {"summaryDate": "2026-09-12", "latestWeight": reading}
                        ]
                    }
                ]
            }
        )
        self.assertEqual(
            _rows(result),
            [
                ("bmi", 23.4, "2026-09-12", "-"),
                ("body_water", 55.5, "2026-09-12", "-"),
                ("bone_mass", 3.1, "2026-09-12", "-"),
                ("metabolic_age", 34, "2026-09-12", "-"),
                ("muscle_mass", 61.25, "2026-09-12", "-"),
                ("visceral_fat", 7, "2026-09-12", "-"),
                ("weight", 72.0, "2026-09-12", "-"),
            ],
        )
        self.assertEqual(_issues(result), [])
        by_kind = {o.kind: o for o in result.records}
        self.assertEqual(by_kind[MetricKind.MUSCLE_MASS].value.unit, "kg")
        self.assertEqual(
            by_kind[MetricKind.MUSCLE_MASS].provenance.source_record_id,
            "muscle_mass:2026-09-12:0",
        )
        self.assertEqual(
            by_kind[MetricKind.MUSCLE_MASS].observed_at,
            by_kind[MetricKind.WEIGHT].observed_at,
        )
        bad = _map({"weight": [{**reading, "bodyWater": 5, "bmi": "x"}]})
        self.assertEqual(
            sorted((field, reason) for _, field, reason in _issues(bad)),
            [
                ("bmi", IssueReason.INVALID_NUMBER),
                ("bodyWater", IssueReason.OUT_OF_RANGE),
            ],
        )
        self.assertEqual(
            _rows(_map({"weight": [{"calendarDate": DAY, "bmi": 22.0}]})), []
        )

    def test_out_of_window_readings_of_a_range_answer_are_no_weigh_ins(self) -> None:
        envelope = {
            "dailyWeightSummaries": _summaries(date(2026, 9, 12), 1),
            "previousDateWeight": _weigh_in("2026-08-14", 76000.0, 90),
            "nextDateWeight": _weigh_in("2026-10-01", 71000.0, 91),
            "totalAverage": {"from": 0, "until": 0, "weight": 76000.0},
        }
        self.assertEqual(self.weight_days({"weight": [envelope]}), ["2026-09-12"])

    def test_weigh_in_days_name_the_answer_days_only(self) -> None:
        sections = {
            "weight": [{"dailyWeightSummaries": _summaries(date(2026, 9, 12), 2)}],
            "performance_history": [
                {"date": "2026-08-14", "metrics": {"weight_kg": 76.0}}
            ],
        }
        self.assertEqual(
            weigh_in_days(sections, RETRIEVED_AT), {"2026-09-12", "2026-09-13"}
        )

    def test_a_long_stored_envelope_keeps_every_weigh_in(self) -> None:
        # One budget for the whole envelope kept only its newest ~59 days.
        summaries = _summaries(date(2026, 5, 1), 180)
        merged = merge_weight_snapshots([{"dailyWeightSummaries": summaries}], None)
        days = self.weight_days({"weight": merged})
        self.assertEqual(len(days), 180)
        self.assertEqual(days[0], "2026-05-01")


_AFTERNOON = {
    "calendarDate": DAY,
    "score": 41,
    "level": "LOW",
    "inputContext": "AFTER_POST_EXERCISE_RESET",
    "timestampLocal": "2026-10-10T15:20:00.0",
}
_MORNING = {
    "calendarDate": DAY,
    "score": 78,
    "level": "HIGH",
    "inputContext": "AFTER_WAKEUP_RESET",
    "timestampLocal": "2026-10-10T06:45:00.0",
}


class PersonalApiShapeTests(unittest.TestCase):
    """Keys the Personal API and the SDK's own response models use (#1826)."""


class ContractTests(unittest.TestCase):
    def test_mapper_version_is_pinned(self) -> None:
        self.assertEqual(MAPPER_VERSION, 31)

    def test_non_mapping_sections_yield_one_issue(self) -> None:
        for sections in (["sleep"], "sleep", None, 5):
            with self.subTest(sections=sections):
                result = _map(sections)
                self.assertEqual(result.records, ())
                self.assertEqual(
                    _issues(result),
                    [(None, "sections", IssueReason.INVALID_TYPE)],
                )

    def test_empty_and_null_payloads_are_silent(self) -> None:
        result = _map(
            {
                "sleep": None,
                "weight": None,
                "body_battery": None,
                "readiness": None,
                "running_threshold": None,
            }
        )

        self.assertEqual(result.records, ())
        self.assertEqual(result.issues, ())

    def test_unmapped_and_unknown_sections_are_ignored_silently(self) -> None:
        result = _map(
            {
                "activities": [{"activityId": 1}],
                "gear": {"id": 2},
                # Undated history rows are skipped.
                "training_status": {"acuteTrainingLoadDTO": {"acuteTrainingLoad": 480}},
                "unknown_provider_key": {"calendarDate": DAY, "value": 1},
            }
        )

        self.assertEqual(result.records, ())
        self.assertEqual(result.issues, ())

    def test_sparse_snapshot_yields_empty_result(self) -> None:
        result = _map({})

        self.assertEqual(result.records, ())
        self.assertEqual(result.issues, ())

    def test_issues_never_echo_raw_values(self) -> None:
        result = _map(
            {
                "daily_stats": {
                    "calendarDate": DAY,
                    "totalSteps": "RAW-VALUE-7731",
                }
            }
        )

        self.assertEqual(
            _issues(result),
            [("daily_stats[0]", "totalSteps", IssueReason.INVALID_NUMBER)],
        )
        self.assertNotIn("RAW-VALUE-7731", repr(result))

    def test_garbage_inputs_become_issues(self) -> None:
        for label, sections, expected_issues, count in GARBAGE_CASES:
            with self.subTest(label):
                result = _map(sections)
                self.assertEqual(_issues(result), expected_issues)
                self.assertEqual(len(result.records), count)


if __name__ == "__main__":
    unittest.main()
