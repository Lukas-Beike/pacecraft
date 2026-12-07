"""Key names and value types of the stored Garmin daily summary, never a value (#4798).

Synthetic payloads and temporary storage only.
"""

from __future__ import annotations

import json
import unittest
from datetime import UTC, date, datetime

from support import temp_database

from backend.activities.garmin_activity_parts import store_parts
from backend.canonical.records import MetricValue, Observation, Provenance
from backend.canonical.section_items import split_section
from backend.canonical.vocabulary import (
    MetricKind,
    ProviderId,
    RecordingOrigin,
    SourceKind,
)
from backend.db import canonical_store, garmin_store
from backend.providers.canonical_plans import current_observation_mapper_versions
from backend.providers.garmin_daily_families import FAMILY_SECTIONS
from backend.sync.garmin_summary_keys import key_tree, summarize_summary_keys

TODAY = date(2026, 11, 23)
# Fake values that must never appear in the summary.
SECRET_TEXT = "value-that-must-never-appear"
SECRET_NUMBER = 7654321
SECRET_DAY = "2026-11-02"


class KeyTreeTests(unittest.TestCase):
    def test_keys_get_their_value_types_and_a_list_shows_its_first_item(self) -> None:
        record = {
            "calendarDate": SECRET_TEXT,
            "flag": True,
            "none": None,
            "count": 3,
            "ratio": 0.5,
            "rows": [{"inner": 1}, {"other": SECRET_TEXT}],
            "values": [SECRET_NUMBER],
            "hydration": {"valueInML": SECRET_NUMBER, "deeper": {"x": 1}},
        }
        self.assertEqual(
            key_tree(record),
            {
                "calendarDate": "string",
                "count": "number",
                "flag": "bool",
                "hydration": "object",
                "hydration.deeper": "object",
                "hydration.deeper.x": "number",
                "hydration.valueInML": "number",
                "none": "null",
                "ratio": "number",
                "rows": "list",
                "rows._item.inner": "number",
                "values": "list",
            },
        )

    def test_depth_and_size_are_bounded_and_unsafe_keys_dropped(self) -> None:
        deep = {"a": {"b": {"c": {"d": {"e": 1}}}}}
        self.assertEqual(set(key_tree(deep)), {"a", "a.b", "a.b.c", "a.b.c.d"})
        many = {f"key{index:03d}": index for index in range(300)}
        self.assertEqual(len(key_tree(many)), 200)
        unsafe = {
            "2026-11-23": 1,
            "12345": 1,
            "with space": 1,
            "semi;colon": 1,
            "k" * 61: 1,
            "ok_Key": 1,
        }
        self.assertEqual(key_tree(unsafe), {"ok_Key": "number"})


class SummaryKeysDiagnosticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, schema=True)

    def store(self, rows: list[dict]) -> None:
        with self.manager.unit_of_work() as db:
            garmin_store.put_section(
                db,
                "daily_stats",
                split_section(rows),
                fetched_at="2026-11-23T07:00:00+00:00",
                now="2026-11-23T08:00:00+00:00",
                mapper_version=1,
                replace=False,
            )

    def summary(self) -> dict:
        with self.manager.reader() as db:
            return summarize_summary_keys(db, TODAY)

    def test_nothing_stored_reports_empty_counts_and_no_hydration_row(self) -> None:
        summary = self.summary()
        self.assertEqual(summary["records"], 0)
        self.assertEqual(summary["keys"], {})
        self.assertEqual(
            summary["blocks"],
            {"hydration": 0, "intensityMinutes": 0, "pulseOx": 0, "jetLag": 0},
        )
        self.assertIs(summary["hydration_row_stored"], False)
        self.assertEqual(set(summary["observations"].values()), {0})

    def test_the_newest_record_gives_the_tree_and_the_window_the_counts(self) -> None:
        self.store(
            [
                {
                    "calendarDate": "2026-11-20",
                    "totalSteps": SECRET_NUMBER,
                    "hydration": {"valueInML": SECRET_NUMBER},
                },
                {
                    "calendarDate": "2026-11-21",
                    "totalSteps": 5,
                    "jetLag": {"flag": SECRET_TEXT},
                },
                {
                    "calendarDate": "2026-11-22",
                    "totalSteps": 6,
                    "hydration": {"valueInML": 3, "goalInML": None},
                    "pulseOx": {"avgValue": SECRET_NUMBER},
                    "intensityMinutes": {},
                },
                {"calendarDate": "2025-01-01", "oldKey": 1},
            ]
        )
        summary = self.summary()
        self.assertEqual(summary["records"], 3)
        self.assertEqual(
            summary["blocks"],
            {"hydration": 2, "intensityMinutes": 0, "pulseOx": 1, "jetLag": 1},
        )
        # The newest record's paths by type, each with the summaries carrying it.
        self.assertEqual(
            summary["keys"],
            {
                "number": {
                    "hydration.valueInML": 2,
                    "pulseOx.avgValue": 1,
                    "totalSteps": 3,
                },
                "null": {"hydration.goalInML": 1},
                "object": {"hydration": 2, "intensityMinutes": 1, "pulseOx": 1},
                "string": {"calendarDate": 3},
            },
        )
        # A flat per-day record carries no value: neither text nor number leaks.
        text = json.dumps(summary)
        self.assertNotIn(SECRET_TEXT, text)
        self.assertNotIn(str(SECRET_NUMBER), text)
        self.assertNotIn("2026-11", text)

    def test_each_raw_family_shows_its_key_tree_and_skip_state_without_values(
        self,
    ) -> None:
        # #4800: the raw daily families, the menstrual cycle included.
        answers = {
            "hrv_readings": {
                "calendarDate": SECRET_DAY,
                "hrvReadings": [{"readingValue": SECRET_NUMBER, "at": SECRET_TEXT}],
            },
            "wellness_activities": [
                {"id": "a1", "calories": SECRET_NUMBER},
                {"id": "a2", "calories": 1},
            ],
            "menstrual_cycle": {
                "summary": {"phase": SECRET_TEXT, "cycleStart": SECRET_DAY},
                "dayview": {SECRET_DAY: {"flow": SECRET_NUMBER}},
            },
        }
        with self.manager.unit_of_work() as db:
            for section, value in answers.items():
                garmin_store.put_section(
                    db,
                    section,
                    split_section(value),
                    fetched_at="2026-11-23T07:00:00+00:00",
                    now="2026-11-23T08:00:00+00:00",
                    mapper_version=1,
                    replace=False,
                )
            garmin_store.write_state(
                db,
                {
                    "provider_sync": {
                        "daily_families": {
                            "food_logs": {"empty": 7, "on": "2026-11-20"},
                            "fitness_age": {"empty": 7, "on": "2026-11-10"},
                            # Read today with an answer: not skipped (Gitar, #4817).
                            "weight_goal": {"empty": 0, "on": "2026-11-23"},
                            "user_settings": {
                                "empty": 2,
                                "on": "2026-11-22",
                                "failed": 3,
                            },
                        }
                    }
                },
                now="2026-11-23T08:00:00+00:00",
            )
        families = self.summary()["families"]

        self.assertEqual(set(families), set(FAMILY_SECTIONS))
        self.assertEqual(
            families["hrv_readings"],
            {
                "stored": 1,
                "empty_days": 0,
                "failed": 0,
                "skipped": False,
                "keys": {
                    "list": {"hrvReadings": 1},
                    "number": {"hrvReadings._item.readingValue": 1},
                    "string": {"calendarDate": 1, "hrvReadings._item.at": 1},
                },
            },
        )
        self.assertEqual(
            families["wellness_activities"]["keys"],
            {"number": {"calories": 2}, "string": {"id": 2}},
        )
        # A date used as a key name never appears; the cycle's own key names do.
        self.assertEqual(
            families["menstrual_cycle"]["keys"],
            {
                "object": {"summary": 1, "dayview": 1},
                "string": {"summary.phase": 1, "summary.cycleStart": 1},
            },
        )
        # Seven empty days put a family in the skip (probed weekly, whether or not
        # its probe is due today); a family read today is not skipped.
        self.assertEqual(
            (families["food_logs"]["stored"], families["food_logs"]["empty_days"]),
            (0, 7),
        )
        self.assertIs(families["food_logs"]["skipped"], True)
        self.assertIs(families["fitness_age"]["skipped"], True)
        self.assertIs(families["weight_goal"]["skipped"], False)
        self.assertEqual(families["user_settings"]["empty_days"], 2)
        self.assertEqual(families["user_settings"]["failed"], 3)
        text = json.dumps(self.summary())
        for secret in (SECRET_TEXT, str(SECRET_NUMBER), SECRET_DAY, "2026-11"):
            self.assertNotIn(secret, text)

    def test_sdk_reads_and_activity_parts_show_key_names_without_values(self) -> None:
        # #4801: the SDK families and the raw per-activity parts.
        sections = {
            "health_status": {
                "calendarDate": SECRET_DAY,
                "metrics": [{"metricType": SECRET_TEXT, "value": SECRET_NUMBER}],
            },
            "exercise_stats": [
                {
                    "calendarDate": SECRET_DAY,
                    "exerciseSummaries": [
                        {"category": SECRET_TEXT, "maxWeight": SECRET_NUMBER}
                    ],
                }
            ],
        }
        with self.manager.unit_of_work() as db:
            for section, value in sections.items():
                garmin_store.put_section(
                    db,
                    section,
                    split_section(value),
                    fetched_at="2026-11-23T07:00:00+00:00",
                    now="2026-11-23T08:00:00+00:00",
                    mapper_version=1,
                    replace=False,
                )
            store_parts(
                db,
                "1001",
                {
                    "time_in_gear": [
                        {"gearLabel": SECRET_TEXT, "seconds": SECRET_NUMBER}
                    ],
                    "stamina_zones": {"speed": [{"zone": 1}], "power": []},
                    "connect_iq_fields": [],
                },
                fetched_at="2026-11-23T08:00:00+00:00",
            )
            store_parts(
                db,
                "1002",
                {"time_in_gear": []},
                fetched_at="2026-11-23T09:00:00+00:00",
            )
        summary = self.summary()

        self.assertEqual(
            summary["families"]["health_status"]["keys"],
            {
                "list": {"metrics": 1},
                "number": {"metrics._item.value": 1},
                "string": {"calendarDate": 1, "metrics._item.metricType": 1},
            },
        )
        self.assertEqual(
            summary["families"]["exercise_stats"]["keys"]["number"],
            {"exerciseSummaries._item.maxWeight": 1},
        )
        # The activities each part is stored for (an empty answer counts), and the
        # key tree of the answers that hold something.
        self.assertEqual(
            summary["activity_parts"],
            {
                "time_in_gear": {
                    "stored": 2,
                    "keys": {
                        "number": {"seconds": 1},
                        "string": {"gearLabel": 1},
                    },
                },
                "stamina_zones": {
                    "stored": 1,
                    "keys": {
                        "list": {"speed": 1, "power": 1},
                        "number": {"speed._item.zone": 1},
                    },
                },
                "connect_iq_fields": {"stored": 1, "keys": {}},
            },
        )
        text = json.dumps(summary)
        for secret in (SECRET_TEXT, str(SECRET_NUMBER), SECRET_DAY, "2026-11"):
            self.assertNotIn(secret, text)

    def test_observations_of_the_new_kinds_are_counted(self) -> None:
        with self.manager.unit_of_work() as db:
            for kind, day in (
                (MetricKind.HYDRATION_INTAKE, date(2026, 11, 21)),
                (MetricKind.HYDRATION_INTAKE, date(2026, 11, 22)),
                (MetricKind.DAYTIME_SPO2, date(2026, 11, 22)),
                # The night SpO2 is another kind and stays out of the counts.
                (MetricKind.SPO2, date(2026, 11, 22)),
            ):
                canonical_store.upsert_observation(
                    db,
                    Observation(
                        kind=kind,
                        value=MetricValue(95.0, kind.unit),
                        observed_on=day,
                        observed_at=None,
                        provenance=Provenance(
                            provider=ProviderId.GARMIN,
                            source_kind=SourceKind.PROVIDER_REPORTED,
                            source_record_id=f"daily_stats:{day}",
                            recorded_by=RecordingOrigin.GARMIN,
                            retrieved_at=datetime(2026, 11, 23, tzinfo=UTC),
                            label="Garmin Connect",
                        ),
                    ),
                    mapper_version=current_observation_mapper_versions()["garmin"],
                    now="2026-11-23T08:00:00+00:00",
                )
        observations = self.summary()["observations"]
        self.assertEqual(observations["hydration_intake"], 2)
        self.assertEqual(observations["daytime_spo2"], 1)
        self.assertEqual(observations["sweat_loss"], 0)
        self.assertNotIn("spo2", observations)


if __name__ == "__main__":
    unittest.main()
