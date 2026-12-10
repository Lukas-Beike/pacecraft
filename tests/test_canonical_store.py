"""Canonical persistence: write outcomes, natural keys, deletion marks and row fetching.

Each test uses a temporary SQLite file with the schema initialized. No provider
account, network, real data directory or encryption key is involved.
"""

from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from intervals_wellness_stub import (
    map_intervals_athlete_thresholds,
)

from backend.canonical.records import (
    ActivityRecord,
    MetricValue,
    Observation,
    Provenance,
)
from backend.canonical.vocabulary import (
    Environment,
    LoadModel,
    MetricKind,
    ProviderId,
    RecordingOrigin,
    SourceKind,
    Sport,
)
from backend.db import canonical_store
from backend.db.canonical_store import WriteOutcome
from backend.db.schema import initialize_schema

RETRIEVED_AT = datetime(2026, 10, 11, 8, 0, tzinfo=UTC)
STAMP = "2026-10-11T08:00:00+00:00"
LATER = "2026-10-12T08:00:00+00:00"
ACTIVITY_START = datetime(2026, 6, 1, 7, 0, tzinfo=UTC)


def provenance(
    source_record_id: str | None = "act-1",
    *,
    provider: ProviderId | None = ProviderId.INTERVALS,
) -> Provenance:
    return Provenance(
        provider=provider,
        source_kind=(
            SourceKind.PROVIDER_REPORTED
            if provider is not None
            else SourceKind.ATHLETE_ENTERED
        ),
        source_record_id=source_record_id,
        recorded_by=RecordingOrigin.UNKNOWN,
        retrieved_at=RETRIEVED_AT,
        label=None,
    )


def activity(
    source_record_id: str = "act-1",
    *,
    name: str | None = "Synthetic ride",
    load: float | None = 50.0,
    started_at: datetime = ACTIVITY_START,
) -> ActivityRecord:
    return ActivityRecord(
        activity_id="unused",
        provenance=provenance(source_record_id),
        sport=Sport.RIDE,
        environment=Environment.OUTDOOR,
        started_at=started_at,
        duration_s=3600.0,
        distance_m=30000.0,
        load=load,
        load_model=LoadModel.INTERVALS_TRAINING_LOAD,
        avg_hr=140.0,
        avg_power=210.0,
        name=name,
    )


def observation(
    value: float = 72.5,
    *,
    kind: MetricKind = MetricKind.WEIGHT,
    observed_on: date = date(2026, 10, 1),
    observed_at: datetime | None = None,
    sport: Sport | None = None,
    provider: ProviderId | None = ProviderId.INTERVALS,
    source_record_id: str | None = None,
) -> Observation:
    return Observation(
        kind=kind,
        value=MetricValue(value=value, unit=kind.unit),
        observed_on=observed_on,
        observed_at=observed_at,
        provenance=provenance(source_record_id, provider=provider),
        sport=sport,
    )


class _MappingCursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _MappingDb:
    """A connection whose rows are already mappings, as some row factories return."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def execute(self, _sql: str, _params: tuple[object, ...] = ()) -> _MappingCursor:
        return _MappingCursor(self._rows)


class StoreFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = sqlite3.connect(Path(self.temporary.name) / "store.db")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA foreign_keys = ON")
        initialize_schema(self.db)
        self.db.commit()

    def one(self, sql: str, params: tuple[object, ...] = ()) -> tuple[Any, ...]:
        row = self.db.execute(sql, params).fetchone()
        assert row is not None
        return row

    def count(self, table: str) -> int:
        return int(self.one(f"SELECT COUNT(*) FROM {table}")[0])


class CanonicalJsonTests(unittest.TestCase):
    def test_keys_are_sorted_and_text_is_kept_unescaped(self) -> None:
        self.assertEqual(
            canonical_store.canonical_json({"b": 1, "a": "ü"}),
            '{"a":"ü","b":1}',
        )

    def test_payload_hash_is_the_sha256_of_the_utf8_text(self) -> None:
        text = canonical_store.canonical_json({"a": "ü"})
        self.assertEqual(
            canonical_store.payload_hash(text),
            hashlib.sha256(text.encode("utf-8")).hexdigest(),
        )


class ProviderRecordStoreTests(StoreFixture):
    def write(
        self,
        payload: dict[str, Any],
        *,
        version: int = 1,
        now: str = STAMP,
        fetched_at: str = STAMP,
        refresh: bool = False,
    ):
        return canonical_store.upsert_provider_record(
            self.db,
            provider="intervals",
            record_kind="activity",
            source_record_id="rec-1",
            payload=payload,
            mapper_version=version,
            fetched_at=fetched_at,
            now=now,
            refresh_fetched_at=refresh,
        )

    def test_new_record_is_written_with_its_hash_and_version(self) -> None:
        self.assertIs(self.write({"name": "Ride"}), WriteOutcome.WRITTEN)
        text, digest, version, state = self.one(
            "SELECT payload, payload_hash, mapped_version, state FROM provider_records"
        )
        self.assertEqual(text, '{"name":"Ride"}')
        self.assertEqual(digest, canonical_store.payload_hash(text))
        self.assertEqual((version, state), (1, "active"))

    def test_same_payload_and_version_is_unchanged_and_not_rewritten(self) -> None:
        self.write({"name": "Ride"})
        self.assertIs(self.write({"name": "Ride"}, now=LATER), WriteOutcome.UNCHANGED)
        self.assertEqual(self.one("SELECT updated_at FROM provider_records")[0], STAMP)
        # Without the refresh (Wahoo, Intervals.icu) the first fetch time stays.
        self.write({"name": "Ride"}, now=LATER, fetched_at=LATER)
        self.assertEqual(self.one("SELECT fetched_at FROM provider_records")[0], STAMP)
        # A later Garmin delivery of the same payload takes only its fetch time, so
        # a re-projection stamps the time the live ingest stamped; an earlier one
        # never moves it back (#2782).
        for fetched_at in (LATER, STAMP):
            self.assertIs(
                self.write(
                    {"name": "Ride"}, now=LATER, fetched_at=fetched_at, refresh=True
                ),
                WriteOutcome.UNCHANGED,
            )
        self.assertEqual(
            tuple(
                self.one("SELECT payload, updated_at, fetched_at FROM provider_records")
            ),
            ('{"name":"Ride"}', STAMP, LATER),
        )

    def test_changed_payload_is_updated_in_place(self) -> None:
        self.write({"name": "Ride"})
        self.assertIs(
            self.write({"name": "Long ride"}, now=LATER), WriteOutcome.UPDATED
        )
        text, digest, updated_at = self.one(
            "SELECT payload, payload_hash, updated_at FROM provider_records"
        )
        self.assertEqual(text, '{"name":"Long ride"}')
        self.assertEqual(digest, canonical_store.payload_hash(text))
        self.assertEqual(updated_at, LATER)
        self.assertEqual(self.count("provider_records"), 1)

    def test_changed_mapper_version_alone_updates_the_record(self) -> None:
        self.write({"name": "Ride"})
        self.assertIs(self.write({"name": "Ride"}, version=2), WriteOutcome.UPDATED)
        self.assertEqual(self.one("SELECT mapped_version FROM provider_records")[0], 2)

    def test_a_deleted_record_seen_again_is_reactivated(self) -> None:
        self.write({"name": "Ride"})
        self.db.execute("UPDATE provider_records SET state = 'deleted'")
        self.assertIs(self.write({"name": "Ride"}, now=LATER), WriteOutcome.UPDATED)
        self.assertEqual(self.one("SELECT state FROM provider_records")[0], "active")


class ObservationStoreTests(StoreFixture):
    def write(self, item: Observation, *, now: str = STAMP) -> WriteOutcome:
        return canonical_store.upsert_observation(
            self.db, item, mapper_version=2, now=now
        )

    def test_natural_key_uses_provider_metric_sport_and_observation_time(self) -> None:
        by_day = observation(source_record_id="2026-10-01")
        self.assertEqual(
            canonical_store.observation_natural_key(by_day),
            "intervals|weight|||2026-10-01",
        )
        by_moment = observation(
            observed_at=datetime(2026, 10, 1, 7, 0, tzinfo=UTC),
            sport=Sport.RIDE,
            provider=None,
        )
        self.assertEqual(
            canonical_store.observation_natural_key(by_moment),
            "|weight|ride||2026-10-01T07:00:00+00:00",
        )

    def test_athlete_profile_weight_has_its_own_series_in_either_write_order(
        self,
    ) -> None:
        wellness = observation(72.5, source_record_id="2026-10-01")
        for athlete_id in ("i12345", None):
            athlete = observation(70.0, source_record_id=athlete_id)
            self.assertEqual(
                canonical_store.observation_natural_key(athlete),
                "intervals|weight||athlete|2026-10-01",
            )
            self.assertNotEqual(
                canonical_store.observation_natural_key(athlete),
                canonical_store.observation_natural_key(wellness),
            )
        athlete = observation(70.0, source_record_id="i12345")
        for first, second in ((wellness, athlete), (athlete, wellness)):
            self.db.execute("DELETE FROM observations")
            self.assertIs(self.write(first), WriteOutcome.WRITTEN)
            self.assertIs(self.write(second), WriteOutcome.WRITTEN)
            values = self.db.execute("SELECT value FROM observations").fetchall()
            self.assertEqual(sorted(row[0] for row in values), [70.0, 72.5])

    def test_athlete_profile_eftp_has_its_own_series(self) -> None:
        wellness = observation(
            258.0, kind=MetricKind.EFTP, sport=Sport.RIDE, source_record_id="2026-10-01"
        )
        athlete = observation(
            262.0, kind=MetricKind.EFTP, sport=Sport.RIDE, source_record_id="i12345"
        )
        self.assertEqual(
            canonical_store.observation_natural_key(athlete),
            "intervals|eftp|ride|athlete|2026-10-01",
        )
        self.assertEqual(
            canonical_store.observation_natural_key(wellness),
            "intervals|eftp|ride||2026-10-01",
        )
        self.assertIs(self.write(wellness), WriteOutcome.WRITTEN)
        self.assertIs(self.write(athlete), WriteOutcome.WRITTEN)
        self.assertEqual(self.count("observations"), 2)

    def test_athlete_body_fat_and_sportless_vo2max_have_their_own_series(
        self,
    ) -> None:
        for kind, sport, series in (
            (MetricKind.BODY_FAT, None, "athlete"),
            (MetricKind.VO2MAX, None, "athlete"),
            (MetricKind.VO2MAX, Sport.RIDE, ""),
        ):
            with self.subTest(kind=kind, sport=sport):
                self.db.execute("DELETE FROM observations")
                wellness = observation(
                    20.0, kind=kind, sport=sport, source_record_id="2026-10-01"
                )
                athlete = observation(
                    21.0, kind=kind, sport=sport, source_record_id="i12345"
                )
                self.assertEqual(
                    canonical_store.observation_natural_key(athlete),
                    f"intervals|{kind.value}|{sport.value if sport else ''}"
                    f"|{series}|2026-10-01",
                )
                self.assertIs(self.write(wellness), WriteOutcome.WRITTEN)
                expected = 2 if series else 1
                self.write(athlete)
                self.assertEqual(self.count("observations"), expected)

    def test_other_athlete_profile_kinds_share_the_daily_key(self) -> None:
        ftp = observation(
            260.0, kind=MetricKind.FTP, sport=Sport.RIDE, source_record_id="i12345"
        )
        self.assertEqual(
            canonical_store.observation_natural_key(ftp),
            "intervals|ftp|ride||2026-10-01",
        )

    def test_insert_unchanged_and_update_by_natural_key(self) -> None:
        self.assertIs(self.write(observation()), WriteOutcome.WRITTEN)
        self.assertIs(self.write(observation()), WriteOutcome.UNCHANGED)
        self.assertIs(self.write(observation(80.0), now=LATER), WriteOutcome.UPDATED)
        value, details, updated_at, count = self.one(
            "SELECT value, details, updated_at, "
            "(SELECT COUNT(*) FROM observations) FROM observations"
        )
        self.assertEqual((value, details, updated_at, count), (80.0, "{}", LATER, 1))

    def test_the_first_of_two_athlete_ride_settings_is_stored(self) -> None:
        # Both ride settings would share one key; the mapper keeps the first
        # (#1473), as the former snapshot reader did.
        mapped = map_intervals_athlete_thresholds(
            {
                "id": "i12345",
                "sportSettings": [
                    {"types": ["Ride"], "eftp": 250},
                    {"types": ["VirtualRide"], "eftp": 262},
                ],
            },
            observed_on=date(2026, 10, 1),
            retrieved_at=datetime(2026, 10, 1, 6, tzinfo=UTC),
        )
        for record in mapped.records:
            self.write(record)
        (value, count) = self.one(
            "SELECT value, (SELECT COUNT(*) FROM observations) FROM observations"
        )
        self.assertEqual((value, count), (250.0, 1))

    def test_different_sport_or_day_is_a_different_observation(self) -> None:
        self.write(observation())
        self.write(observation(observed_on=date(2026, 10, 2)))
        self.write(observation(sport=Sport.RUN))
        self.assertEqual(self.count("observations"), 3)


class FetchRowTests(unittest.TestCase):
    def test_tuple_rows_are_named_from_the_cursor_description(self) -> None:
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE t (a INTEGER, b TEXT)")
        db.execute("INSERT INTO t VALUES (1, 'x')")
        self.assertEqual(
            canonical_store._fetch_row(db, "SELECT a, b FROM t", ()),
            {"a": 1, "b": "x"},
        )

    def test_empty_result_is_none(self) -> None:
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE t (a INTEGER)")
        self.assertIsNone(canonical_store._fetch_row(db, "SELECT a FROM t", ()))

    def test_fetch_all_returns_named_rows_for_tuples_mappings_and_nothing(self) -> None:
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE t (a INTEGER)")
        db.execute("INSERT INTO t VALUES (1)")
        self.assertEqual(
            canonical_store._fetch_all(db, "SELECT a FROM t", ()), [{"a": 1}]
        )
        self.assertEqual(
            canonical_store._fetch_all(db, "SELECT a FROM t WHERE 0", ()), []
        )
        self.assertEqual(
            canonical_store._fetch_all(_MappingDb([{"a": 1}]), "SELECT a", ()),
            [{"a": 1}],
        )

    def test_mapping_rows_are_copied_as_they_are(self) -> None:
        db = _MappingDb([{"a": 1}])
        self.assertEqual(canonical_store._fetch_row(db, "SELECT a", ()), {"a": 1})
        self.assertIsNone(canonical_store._fetch_row(_MappingDb([]), "SELECT a", ()))


class ActivityMetricStoreTests(StoreFixture):
    def test_unreadable_details_have_no_max_hr(self) -> None:
        for details in (None, "{", "[]", "{}", '{"max_hr":"171"}', '{"max_hr":true}'):
            with self.subTest(details=details):
                self.assertIsNone(canonical_store.activity_max_hr(details))

    def test_unreadable_details_have_no_elapsed_duration(self) -> None:
        for details in (
            None,
            "",
            "{",
            "[]",
            "{}",
            '{"elapsed_duration_s":"4520"}',
            '{"elapsed_duration_s":true}',
            "[" * 100_000,
        ):
            with self.subTest(details=details[:20] if details else details):
                self.assertIsNone(canonical_store.activity_elapsed_duration(details))
        self.assertEqual(
            61.0, canonical_store.activity_elapsed_duration('{"elapsed_duration_s":61}')
        )

    def test_unreadable_extremes_and_device_type_are_none(self) -> None:
        for details in (
            None,
            "{",
            '{"device_type":"tablet"}',
            '{"device_type":5}',
            '{"max_speed_mps":"7"}',
            '{"steps":true}',
        ):
            with self.subTest(details=details):
                self.assertIsNone(canonical_store.activity_device_type(details))
                self.assertIsNone(canonical_store.activity_max_speed(details))
                self.assertIsNone(canonical_store.activity_steps(details))


class ObservationMetricWindowTests(StoreFixture):
    """Counts and newest days per metric follow the rows the tables serve."""

    def write(
        self,
        observed_on: date,
        *,
        mapper_version: int,
        kind: MetricKind = MetricKind.WEIGHT,
        provider: ProviderId = ProviderId.INTERVALS,
    ) -> None:
        canonical_store.upsert_observation(
            self.db,
            observation(kind=kind, observed_on=observed_on, provider=provider),
            mapper_version=mapper_version,
            now=STAMP,
        )

    def windows(
        self,
        versions: dict[str, int],
        oldest_versions: dict[str, int] | None = None,
    ) -> list[dict[str, Any]]:
        rows = canonical_store.observation_metric_windows(
            self.db, versions, oldest_versions=oldest_versions
        )
        return sorted(rows, key=lambda row: row["metric"])

    def test_current_rows_are_counted_with_their_newest_day(self) -> None:
        self.write(date(2026, 10, 1), mapper_version=2)
        self.write(date(2026, 10, 3), mapper_version=2)
        self.write(date(2026, 10, 2), mapper_version=2, kind=MetricKind.CTL)

        self.assertEqual(
            self.windows({"intervals": 2}),
            [
                {
                    "provider": "intervals",
                    "metric": "ctl",
                    "observations": 1,
                    "oldest": "2026-10-02",
                    "newest": "2026-10-02",
                },
                {
                    "provider": "intervals",
                    "metric": "weight",
                    "observations": 2,
                    "oldest": "2026-10-01",
                    "newest": "2026-10-03",
                },
            ],
        )

    def test_superseded_rows_are_not_counted_and_do_not_move_the_newest_day(
        self,
    ) -> None:
        self.write(date(2026, 10, 1), mapper_version=2)
        self.write(date(2026, 10, 5), mapper_version=1)

        [row] = self.windows({"intervals": 2})

        self.assertEqual(row["observations"], 1)
        self.assertEqual(row["newest"], "2026-10-01")

    def test_same_natural_key_at_a_newer_version_counts_once(self) -> None:
        self.write(date(2026, 10, 1), mapper_version=1)
        self.write(date(2026, 10, 1), mapper_version=2)

        [row] = self.windows({"intervals": 2})

        self.assertEqual(row["observations"], 1)

    def test_pending_reprojection_counts_rows_from_the_oldest_version(self) -> None:
        self.write(date(2026, 10, 1), mapper_version=1)
        self.write(date(2026, 10, 2), mapper_version=2)
        self.write(date(2026, 10, 3), mapper_version=3)

        [row] = self.windows({"intervals": 3}, {"intervals": 2})

        self.assertEqual(row["observations"], 2)
        self.assertEqual(row["newest"], "2026-10-03")
        [without_window] = self.windows({"intervals": 3})
        self.assertEqual(without_window["observations"], 1)

    def test_only_provider_metric_and_window_columns_are_selected(self) -> None:
        self.write(date(2026, 10, 1), mapper_version=2)

        [row] = self.windows({"intervals": 2})

        self.assertEqual(
            set(row), {"provider", "metric", "observations", "oldest", "newest"}
        )

    def test_other_providers_are_not_counted(self) -> None:
        self.write(date(2026, 10, 1), mapper_version=2, provider=ProviderId.GARMIN)

        self.assertEqual(self.windows({"intervals": 2}), [])

    def test_no_versions_yield_no_windows(self) -> None:
        self.write(date(2026, 10, 1), mapper_version=2)

        self.assertEqual(self.windows({}), [])


if __name__ == "__main__":
    unittest.main()
