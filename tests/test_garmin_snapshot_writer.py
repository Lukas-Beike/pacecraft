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

from backend.canonical.vocabulary import ProviderId
from backend.db import garmin_store
from backend.db.repositories import KeyValueRepository
from backend.db.schema import initialize_schema
from backend.performance.morning_battery_service import MorningBatteryStore
from backend.providers.garmin import merge_weight_snapshots
from backend.providers.garmin_health_mapping import map_garmin_health
from backend.sync.canonical_coverage_store import CanonicalCoverageStore
from backend.sync.canonical_ingest import CanonicalIngestCounters
from backend.sync.garmin import activity_deletion_window
from backend.sync.garmin_snapshot_writer import (
    ANALYSIS_SOURCES,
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
    def test_write_returns_canonical_counters_and_stores_the_activity(self) -> None:
        counters = self.writer.write(self.db, payload())
        self.assertIsInstance(counters, CanonicalIngestCounters)
        self.assertEqual(counters.written, 1)
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM provider_records").fetchone()[0], 1
        )

    def test_sections_are_stored_per_element_and_state_stays_small(self) -> None:
        value = payload(
            sleep=[{"calendarDate": "2026-10-08", "note": "Rübe"}],
            hrv=[{"calendarDate": "2026-10-08"}, {"calendarDate": "2026-10-09"}],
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
        self.assertEqual(ids, ["hrv/2026-10-08", "hrv/2026-10-09", "sleep/2026-10-08"])
        state = garmin_store.read_state(self.db)
        self.assertEqual(state["custom_marker"], "kept")
        self.assertNotIn("sleep", state)
        view = garmin_store.read_view(self.db, {"sleep"})
        self.assertEqual(view["sleep"][0]["note"], "Rübe")

    def test_a_repeated_write_changes_no_row(self) -> None:
        value = payload(sleep=[{"calendarDate": "2026-10-08"}])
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
        self.writer.write(self.db, payload(sleep=[{"calendarDate": "2026-10-08"}]))
        self.writer.write(self.db, payload(hrv=[{"calendarDate": "2026-10-09"}]))
        self.assertEqual(
            garmin_store.section_names(self.db), frozenset({"sleep", "hrv"})
        )

    def test_the_raw_daily_families_are_stored_replaced_and_mapped_to_nothing(
        self,
    ) -> None:
        # #4800: kept as read; the health mapper has no section for them.
        raw = {
            "hrv_readings": {"hrvReadings": [{"value": 61}]},
            "wellness_activities": [{"id": "a1"}, {"id": "a2"}],
            "menstrual_cycle": {"summary": {"phase": "x"}, "dayview": {"flag": True}},
        }
        self.writer.write(self.db, payload(**raw))
        view = garmin_store.read_view(self.db, set(raw))
        self.assertEqual({section: view[section] for section in raw}, raw)
        self.assertEqual(garmin_store.section_names(self.db), frozenset(raw))
        state = garmin_store.read_state(self.db)
        self.assertFalse(set(raw) & set(state))

        # The newest answer replaces the stored one.
        self.writer.write(self.db, payload(wellness_activities=[{"id": "a2"}]))
        self.assertEqual(
            garmin_store.read_view(self.db, {"wellness_activities"})[
                "wellness_activities"
            ],
            [{"id": "a2"}],
        )
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0
        )
        mapped = map_garmin_health(
            raw, zone=ZONE, retrieved_at=datetime(2026, 10, 10, 8, tzinfo=UTC)
        )
        self.assertEqual((mapped.records, mapped.issues), ((), ()))

    def test_the_sdk_raw_sections_are_replaced_and_the_hand_logged_stress_accumulates(
        self,
    ) -> None:
        # #4801: four SDK answers are kept raw, the hand-logged stress is mapped and
        # its days accumulate like the other bounded windows.
        raw = {
            "health_status": {"metrics": [{"value": 61}]},
            "stamina_curve": {"latest": {"curve": [1]}},
            "body_battery_message": {"calendarDate": "2026-10-10", "deltaValue": 7},
            "exercise_stats": [
                {
                    "calendarDate": "2026-10-09",
                    "exerciseSummaries": [{"category": "A"}],
                },
                {
                    "calendarDate": "2026-10-10",
                    "exerciseSummaries": [{"category": "B"}],
                },
            ],
        }
        self.writer.write(self.db, payload(**raw))
        self.writer.write(
            self.db,
            payload(
                exercise_stats=[{"calendarDate": "2026-10-10", "exerciseSummaries": []}]
            ),
        )
        view = garmin_store.read_view(self.db, set(raw))
        self.assertEqual(view["health_status"], raw["health_status"])
        self.assertEqual(view["body_battery_message"], raw["body_battery_message"])
        # The whole section is replaced: the earlier day went with the old answer.
        self.assertEqual(
            view["exercise_stats"],
            [{"calendarDate": "2026-10-10", "exerciseSummaries": []}],
        )
        self.assertEqual(
            self.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0], 0
        )

        self.writer.write(
            self.db,
            payload(
                manual_stress=[{"calendarDate": "2026-10-09", "manualStressLevel": 30}]
            ),
        )
        self.writer.write(
            self.db,
            payload(
                manual_stress=[{"calendarDate": "2026-10-10", "manualStressLevel": 55}]
            ),
        )
        self.assertEqual(
            garmin_store.read_view(self.db, {"manual_stress"})["manual_stress"],
            [
                {"calendarDate": "2026-10-09", "manualStressLevel": 30},
                {"calendarDate": "2026-10-10", "manualStressLevel": 55},
            ],
        )
        rows = self.db.execute(
            "SELECT metric, value FROM observations ORDER BY observed_on"
        ).fetchall()
        self.assertEqual(
            [(row["metric"], row["value"]) for row in rows],
            [("manual_stress", 30.0), ("manual_stress", 55.0)],
        )

    def test_a_raw_family_answer_replaces_its_whole_section_not_only_its_days(
        self,
    ) -> None:
        # #4800: rows of earlier days would otherwise accumulate for good.
        self.writer.write(
            self.db,
            payload(
                food_logs=[
                    {"id": "a1", "calendarDate": "2026-10-01"},
                    {"id": "a2", "calendarDate": "2026-10-09"},
                ]
            ),
        )
        self.writer.write(
            self.db, payload(food_logs=[{"id": "a3", "calendarDate": "2026-10-09"}])
        )
        self.assertEqual(
            garmin_store.read_view(self.db, {"food_logs"})["food_logs"],
            [{"id": "a3", "calendarDate": "2026-10-09"}],
        )

    def test_sync_time_is_read_in_the_zone_from_the_provider(self) -> None:
        self.writer.write(self.db, payload())
        self.zone_provider.assert_called_once_with()
        fetched_at = self.db.execute(
            "SELECT fetched_at FROM provider_records"
        ).fetchone()[0]
        self.assertEqual(fetched_at, "2026-10-10T08:00:00+02:00")

    def test_payload_without_a_sync_time_still_stores_state(self) -> None:
        value = payload()
        del value["synced_at"]
        counters = self.writer.write(self.db, value)
        self.assertEqual(counters, CanonicalIngestCounters())
        self.assertNotIn("activities", garmin_store.read_state(self.db))

    def test_repeated_writes_never_delete_canonical_activities(self) -> None:
        self.writer.write(self.db, payload())
        self.writer.write(self.db, payload(activities=[]))
        state = self.db.execute("SELECT state FROM activity_records").fetchone()[0]
        self.assertEqual(state, "active")


def garmin_activity(identifier: int) -> dict[str, Any]:
    return {**payload()["activities"][0], "activityId": identifier}


def activity_states(db: sqlite3.Connection) -> dict[str, str]:
    return {
        row["provider_activity_id"]: row["state"]
        for row in db.execute(
            "SELECT provider_activity_id, state FROM activity_records"
        )
    }


class ActivityWindowTests(WriterFixture):
    def refresh(self, ids: list[int], windows: dict[str, Any]) -> None:
        self.writer.write_refresh(
            self.db,
            fetched_at=NOW,
            sections={"activities": [garmin_activity(item) for item in ids]},
            view={},
            windows=windows,
            allowed=ANALYSIS_SOURCES,
        )

    def test_a_complete_refresh_tombstones_the_activity_garmin_no_longer_returns(
        self,
    ) -> None:
        window = {"activities": (date(2026, 10, 1), date(2026, 10, 10))}
        self.refresh([1, 2], window)
        self.refresh([1], window)
        self.assertEqual(activity_states(self.db), {"1": "active", "2": "deleted"})

    def test_an_incomplete_refresh_deletes_no_activity(self) -> None:
        self.refresh([1, 2], {})
        self.refresh([1], {})
        self.assertEqual(activity_states(self.db), {"1": "active", "2": "active"})

    def test_a_complete_sync_tombstones_the_activity_garmin_no_longer_returns(
        self,
    ) -> None:
        sync = {
            "errors": [],
            "provider_sync": {
                "read_window": {"start": "2026-10-01", "end": "2026-10-10"},
                "pagination": {"activities": {"complete": True}},
            },
        }
        for ids in ([1, 2], [1]):
            value = payload(activities=[garmin_activity(item) for item in ids], **sync)
            counters = self.writer.write(
                self.db, value, deletion_window=activity_deletion_window(value)
            )
        self.assertEqual(counters.deleted, 1)
        self.assertEqual(activity_states(self.db), {"1": "active", "2": "deleted"})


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
    def test_body_battery_persist_goes_through_the_same_write_function(self) -> None:
        spy = Mock(wraps=self.writer)
        store = MorningBatteryStore(
            Mock(unit_of_work=lambda: self._uow()), self.key_values, spy
        )
        store.persist(
            date(2026, 10, 9),
            None,
            {"status": "ready", "sleep_date": "2026-10-09", "morning": {"value": 80}},
            None,
        )
        spy.write_refresh.assert_called_once()
        stored = garmin_store.read_state(self.db)
        self.assertEqual(stored["morning_body_battery"]["sleep_date"], "2026-10-09")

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
            "recovery refresh": refresh(ANALYSIS_SOURCES, window),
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
