"""GarminSnapshotWriter: one write path for the Garmin element rows and canonical rows.

Temporary SQLite and mocked providers only. No Garmin account or token is used.
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from zoneinfo import ZoneInfo

from support import load_provider_fixture

from backend.canonical.vocabulary import ProviderId
from backend.db import garmin_activity_store, garmin_store
from backend.db.repositories import KeyValueRepository
from backend.db.schema import initialize_schema
from backend.providers.garmin import merge_weight_snapshots
from backend.providers.garmin_health_mapping import map_garmin_health
from backend.sync.canonical_coverage_store import CanonicalCoverageStore
from backend.sync.canonical_ingest import CanonicalIngestCounters
from backend.sync.garmin_snapshot_writer import (
    DAYTIME_SOURCES,
    NUTRITION_SOURCES,
    GarminSnapshotWriter,
)
from backend.sync.garmin_wellness_history import WELLNESS_SOURCES

ZONE = ZoneInfo("Europe/Berlin")
NOW = "2026-10-10T08:00:00+00:00"


def payload(**extra: Any) -> dict[str, Any]:
    return {
        "synced_at": "2026-10-10T08:00:00",
        "activities": [
            {
                "activityId": 910010,
                "activityName": "Rübe Ride",
                "activityType": {"typeKey": "cycling"},
                "startTimeLocal": "2026-10-08 07:15:00",
                "distance": 20000.0,
                "duration": 3600.0,
            }
        ],
        **extra,
    }


class WriterFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = sqlite3.connect(Path(self.temporary.name) / "writer.db")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        initialize_schema(self.db)
        self.db.commit()
        self.key_values = KeyValueRepository(lambda: NOW)
        self.zone_provider = Mock(return_value=ZONE)
        self.writer = GarminSnapshotWriter(self.key_values, self.zone_provider)


class ActivityFetchTimeTests(WriterFixture):
    """Only a complete activity read that reaches today moves the fetch time."""

    def coverage(self) -> Any:
        return CanonicalCoverageStore(self.key_values).load(
            self.db, ProviderId.GARMIN, zone=ZONE, allow_outdated=True
        )

    def write(self, synced_at: str, end: str, complete: bool = True) -> None:
        self.writer.write(
            self.db,
            payload(
                synced_at=synced_at,
                provider_sync={
                    "read_window": {"start": "2026-07-01", "end": end},
                    "pagination": {"activities": {"complete": complete}},
                },
            ),
        )

    def test_a_current_complete_read_sets_the_activity_fetch_time(self) -> None:
        self.write("2026-10-10T08:00:00", "2026-10-10")

        fetched = self.coverage().activities_retrieved_at
        self.assertEqual(fetched.isoformat(), "2026-10-10T08:00:00+02:00")

    def test_a_historical_chunk_or_partial_read_keeps_the_last_time(self) -> None:
        self.write("2026-10-10T08:00:00", "2026-10-10")
        self.write("2026-10-11T08:00:00", "2026-08-01")
        self.write("2026-10-12T08:00:00", "2026-10-12", complete=False)

        coverage = self.coverage()
        self.assertEqual(
            coverage.activities_retrieved_at.isoformat(), "2026-10-10T08:00:00+02:00"
        )
        self.assertEqual(coverage.retrieved_at.isoformat(), "2026-10-12T08:00:00+02:00")

    def test_without_a_current_read_the_fetch_time_stays_unknown(self) -> None:
        self.write("2026-10-11T08:00:00", "2026-08-01")

        self.assertIsNone(self.coverage().activities_retrieved_at)


class WriteTests(WriterFixture):
    def test_sections_are_stored_per_element_and_state_stays_small(self) -> None:
        value = payload(
            daily_stats=[{"calendarDate": "2026-10-08", "note": "Rübe"}],
            weight=[{"calendarDate": "2026-10-08"}, {"calendarDate": "2026-10-09"}],
            custom_marker="kept",
        )
        self.writer.write(self.db, value)
        ids = sorted(
            row[0]
            for row in self.db.execute(
                "SELECT source_record_id FROM provider_records "
                "WHERE record_kind = 'health'"
            )
        )
        self.assertEqual(
            ids, ["daily_stats/2026-10-08", "weight/2026-10-08", "weight/2026-10-09"]
        )
        state = garmin_store.read_state(self.db)
        self.assertEqual(state["custom_marker"], "kept")
        self.assertNotIn("daily_stats", state)
        view = garmin_store.read_view(self.db, {"daily_stats"})
        self.assertEqual(view["daily_stats"][0]["note"], "Rübe")

    def test_a_repeated_write_changes_no_row(self) -> None:
        value = payload(daily_stats=[{"calendarDate": "2026-10-08"}])
        self.writer.write(self.db, value)
        before = self.db.total_changes
        self.writer.write(self.db, value)
        # Only the state value and coverage bookkeeping may be touched.
        rows = self.db.execute(
            "SELECT COUNT(*) FROM provider_records WHERE record_kind = 'health'"
        ).fetchone()[0]
        self.assertEqual(rows, 1)
        self.assertLessEqual(self.db.total_changes - before, 4)

    def test_a_delta_leaves_sections_it_does_not_mention(self) -> None:
        self.writer.write(
            self.db, payload(daily_stats=[{"calendarDate": "2026-10-08"}])
        )
        self.writer.write(self.db, payload(weight=[{"calendarDate": "2026-10-09"}]))
        self.assertEqual(
            garmin_store.section_names(self.db), frozenset({"daily_stats", "weight"})
        )

    def test_a_retired_family_is_no_stored_section(self) -> None:
        # #4866: only the weigh-ins and the daily summaries are stored as rows;
        # any other key of a payload is small state.
        self.writer.write(
            self.db,
            payload(
                sleep=[{"calendarDate": "2026-10-08"}],
                food_logs=[{"id": "a1", "calendarDate": "2026-10-01"}],
            ),
        )
        self.assertEqual(garmin_store.section_names(self.db), frozenset())
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM provider_records").fetchone()[0], 0
        )
        mapped = map_garmin_health(
            {"sleep": [{"calendarDate": "2026-10-08", "sleepScore": 80}]},
            zone=ZONE,
            retrieved_at=datetime(2026, 10, 10, 8, tzinfo=UTC),
        )
        self.assertEqual((mapped.records, mapped.issues), ((), ()))

    def test_sync_time_is_read_in_the_zone_from_the_provider(self) -> None:
        self.writer.write(self.db, payload())
        self.zone_provider.assert_called_once_with()
        fetched_at = self.db.execute(
            "SELECT fetched_at FROM garmin_activities"
        ).fetchone()[0]
        self.assertEqual(fetched_at, "2026-10-10T08:00:00+02:00")


def listed(
    rows: list[Any], start: str = "2026-10-06", end: str = "2026-10-07", **pages: Any
) -> dict[str, Any]:
    """A run's activity list read of ``start`` to ``end``, complete by default."""
    return {
        "synced_at": "2026-10-08T06:00:00",
        "activities": rows,
        "provider_sync": {
            "read_window": {"start": start, "end": end},
            "pagination": {"activities": {"complete": True, **pages}},
        },
    }


class GarminActivityFeedTests(WriterFixture):
    """The Garmin activity list's thin feed (athlete F1/F4, #4866)."""

    def stored(self) -> dict[str, dict[str, Any]]:
        rows = self.db.execute("SELECT * FROM garmin_activities").fetchall()
        return {row["garmin_activity_id"]: dict(row) for row in rows}

    def test_each_listed_activity_is_one_row_with_the_energy_fields(self) -> None:
        rows = load_provider_fixture("garmin/personal/activities.json")
        counters = self.writer.write(self.db, listed(rows))
        self.assertEqual(3, counters.written)
        ride, run, gym = (self.stored()[key] for key in ("920001", "920002", "920003"))
        self.assertEqual(
            ("ride", "virtual", 200.0, 3600.0, 690.0, None),
            (ride["sport"], ride["environment"], ride["avg_power"],
             ride["moving_duration_s"], ride["water_estimated_ml"], ride["workout_rpe"]),
        )  # fmt: skip
        # hrTimeInZone_4 + hrTimeInZone_5: 380 + 70 s.
        self.assertEqual(450.0, ride["high_zone_s"])
        self.assertEqual(
            ("2026-10-06T16:00:00+00:00", "2026-10-06T18:00:00+02:00", "2026-10-06"),
            (ride["started_at"], ride["started_at_local"], ride["local_date"]),
        )
        # directWorkoutRpe 70 of 10..100 is RPE 7 of 1..10; strides of 102 cm.
        self.assertEqual(
            ("run", "outdoor", 10000.0, 500.0, 7.0, 800.0, 1.02, 940.0),
            (run["sport"], run["environment"], run["distance_m"],
             run["elevation_gain_m"], run["workout_rpe"], run["high_zone_s"],
             run["step_length_m"], run["water_estimated_ml"]),
        )  # fmt: skip
        self.assertEqual(
            ("strength", 8.0, 0.0, 2700.0, 600.0),
            (gym["sport"], gym["workout_rpe"], gym["high_zone_s"],
             gym["elapsed_duration_s"], gym["steps"]),
        )  # fmt: skip
        # The thin feed is the only copy: no raw activity record.
        self.assertEqual(
            [], self.db.execute(
                "SELECT 1 FROM provider_records WHERE record_kind = 'activity'"
            ).fetchall(),
        )  # fmt: skip

    def test_a_repeated_read_changes_nothing(self) -> None:
        rows = load_provider_fixture("garmin/personal/activities.json")
        self.writer.write(self.db, listed(rows))
        before = self.stored()
        again = listed(rows)
        again["synced_at"] = "2026-10-08T09:00:00"
        counters = self.writer.write(self.db, again)
        self.assertEqual((0, 3), (counters.written, counters.unchanged))
        self.assertEqual(before, self.stored())

    def test_a_complete_read_removes_what_garmin_no_longer_lists(self) -> None:
        rows = load_provider_fixture("garmin/personal/activities.json")
        self.writer.write(self.db, listed(rows))
        # A partial read or a window without the day removes nothing.
        self.writer.write(self.db, listed(rows[:1], complete=False))
        self.writer.write(self.db, listed(rows[:1], end="2026-10-06"))
        self.assertEqual({"920001", "920002", "920003"}, set(self.stored()))
        counters = self.writer.write(self.db, listed(rows[:1]))
        self.assertEqual(2, counters.deleted)
        self.assertEqual({"920001"}, set(self.stored()))
        self.assertEqual(
            ["920001"],
            garmin_activity_store.read_ids(self.db, date(2026, 10, 1)),
        )

    def test_payload_without_a_sync_time_still_stores_state(self) -> None:
        value = payload()
        del value["synced_at"]
        counters = self.writer.write(self.db, value)
        self.assertEqual(counters, CanonicalIngestCounters())
        self.assertNotIn("activities", garmin_store.read_state(self.db))


class WeightWindowTests(WriterFixture):
    WINDOW = (date(2026, 10, 8), date(2026, 10, 9))

    def refresh(self, weighed: dict[str, int], window: Any) -> None:
        envelope = merge_weight_snapshots(
            [
                {
                    "dailyWeightSummaries": [
                        {
                            "summaryDate": day,
                            "latestWeight": {"calendarDate": day, "weight": grams},
                        }
                        for day, grams in weighed.items()
                    ]
                }
            ],
            garmin_store.read_view(self.db, {"weight"}).get("weight", []),
            window=window,
        )
        self.writer.write_refresh(
            self.db,
            fetched_at=NOW,
            sections={"weight": envelope},
            view={},
            windows={} if window is None else {"weight": window},
            allowed=NUTRITION_SOURCES,
        )

    def states(self) -> dict[str, str]:
        return {
            row["observed_on"]: row["state"]
            for row in self.db.execute(
                "SELECT observed_on, state FROM observations WHERE metric = 'weight'"
            )
        }

    def test_a_complete_window_retires_the_deleted_weigh_in_only(self) -> None:
        self.refresh(
            {"2026-10-01": 79000, "2026-10-08": 80000, "2026-10-09": 81900}, None
        )
        self.refresh({"2026-10-08": 80000}, self.WINDOW)

        self.assertEqual(
            self.states(),
            {"2026-10-01": "active", "2026-10-08": "active", "2026-10-09": "retired"},
        )
        rows = self.db.execute(
            "SELECT COUNT(*) FROM provider_records WHERE source_record_id LIKE 'weight/%'"
        ).fetchone()[0]
        self.assertEqual(rows, 1)

    def test_an_incomplete_refresh_retires_nothing(self) -> None:
        self.refresh({"2026-10-08": 80000, "2026-10-09": 81900}, None)
        self.refresh({"2026-10-08": 80000}, None)

        self.assertEqual(
            self.states(), {"2026-10-08": "active", "2026-10-09": "active"}
        )


class BodyBatteryPathTests(WriterFixture):
    def _uow(self):
        from contextlib import contextmanager

        @contextmanager
        def unit_of_work():
            yield self.db
            self.db.commit()

        return unit_of_work()


DAY = "2026-11-07"
FULL_DAY = {
    "calendarDate": DAY,
    "totalKilocalories": 2600,
    "activeKilocalories": 800,
    "bmrKilocalories": 1800,
    "totalSteps": 9000,
}
# What a read before the watch synced, or a degenerate answer, brings back.
EMPTY_READS = (
    {"calendarDate": DAY},
    {"calendarDate": DAY, "totalKilocalories": None, "activeKilocalories": None},
    {"calendarDate": DAY, "totalKilocalories": 0, "activeKilocalories": 0},
    {"calendarDate": DAY, "calories": {}},
)


class DailySummaryMergeTests(WriterFixture):
    """A read never replaces a stored daily value with an empty one (#3157)."""

    def writers(self) -> dict[str, Any]:
        """Each daily_stats writer's own call shape, keyed by the writer."""
        window = {"daily_stats": (date(2026, 11, 7), date(2026, 11, 7))}

        def refresh(allowed: frozenset[str], windows: dict[str, Any]) -> Any:
            return lambda row: self.writer.write_refresh(
                self.db,
                fetched_at=NOW,
                sections={"daily_stats": [row]},
                view={},
                windows=windows,
                allowed=allowed,
            )

        return {
            "main refresh": lambda row: self.writer.write(
                self.db, {"synced_at": NOW, "daily_stats": [row]}
            ),
            "refresh_nutrition": refresh(NUTRITION_SOURCES, window),
            "daytime values": refresh(DAYTIME_SOURCES, window),
            "wellness backfill": refresh(WELLNESS_SOURCES, {}),
        }

    def stored(self) -> Any:
        return garmin_store.read_item(self.db, "daily_stats", DAY)

    def calories(self) -> dict[str, float]:
        return {
            row["metric"]: row["value"]
            for row in self.db.execute(
                "SELECT metric, value FROM observations WHERE provider = 'garmin' "
                "AND observed_on = ? AND state = 'active'",
                (DAY,),
            )
        }

    def test_an_empty_read_keeps_the_stored_calories_in_every_writer(self) -> None:
        for name, write in self.writers().items():
            for empty in EMPTY_READS:
                with self.subTest(writer=name, read=empty):
                    self.writer.write(
                        self.db, {"synced_at": NOW, "daily_stats": [FULL_DAY]}
                    )
                    before = self.calories()
                    write(empty)
                    self.assertEqual({k: self.stored()[k] for k in FULL_DAY}, FULL_DAY)
                    self.assertEqual(self.calories(), before)

    def test_a_read_with_values_fills_and_updates_a_stored_day(self) -> None:
        for name, write in self.writers().items():
            with self.subTest(writer=name):
                self.writer.write(
                    self.db, {"synced_at": NOW, "daily_stats": [{"calendarDate": DAY,
                                                                 "bmrKilocalories": 1800}]}
                )  # fmt: skip
                write({**FULL_DAY, "totalKilocalories": 2700})
                self.assertEqual(self.stored()["totalKilocalories"], 2700)
                self.assertEqual(self.stored()["activeKilocalories"], 800)

    def test_a_nested_read_updates_a_stale_flat_value(self) -> None:
        # A mid-day per-day read stored flat keys; the final range read is nested.
        self.writer.write(
            self.db,
            {"synced_at": NOW, "daily_stats": [{"calendarDate": DAY,
                                                   "totalKilocalories": 2100}]},
        )  # fmt: skip
        self.writer.write(
            self.db,
            {"synced_at": NOW, "daily_stats": [{"calendarDate": DAY,
                "calories": {"burnedTotal": 2600, "burnedActive": 800}}]},
        )  # fmt: skip
        self.assertEqual(self.stored()["totalKilocalories"], 2600)
        self.assertEqual(self.stored()["calories"]["burnedActive"], 800)

    def test_a_complete_window_without_the_day_keeps_its_summary(self) -> None:
        self.writer.write(self.db, {"synced_at": NOW, "daily_stats": [FULL_DAY]})
        self.writer.write_refresh(
            self.db,
            fetched_at=NOW,
            sections={"daily_stats": [{**FULL_DAY, "calendarDate": "2026-11-08"}]},
            view={},
            windows={"daily_stats": (date(2026, 11, 6), date(2026, 11, 8))},
            allowed=NUTRITION_SOURCES,
        )
        self.assertEqual(self.stored(), FULL_DAY)


if __name__ == "__main__":
    unittest.main()
