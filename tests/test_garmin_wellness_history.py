"""One-off Garmin history backfill (#1730).

Synthetic payloads shaped after the sanitized 2026-11-03 SDK and Personal API
answers; temporary SQLite and fake clients only, no Garmin account or token.
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

from support import FakeManager

from backend.db import garmin_store
from backend.db.repositories import KeyValueRepository
from backend.db.schema import initialize_schema
from backend.errors import AppError
from backend.providers.garmin_wellness_history import (
    WellnessHistoryHooks,
    WellnessSourcePaused,
    collect_wellness_history,
)
from backend.sync.executor import GarminSyncJobOwner, HistoricalSyncJobOwner
from backend.sync.garmin_snapshot_writer import GarminSnapshotWriter
from backend.sync.garmin_wellness_history import (
    GarminWellnessHistoryService,
    summarize_daily_calories,
)

ZONE = ZoneInfo("Europe/Berlin")
NOW = "2026-11-06T20:00:00+00:00"
START = date(2021, 3, 1)
END = date(2021, 3, 2)


def _external_call(_service: str, _operation: str, call: Any, _details: Any) -> Any:
    return call()


def _skippable(error: BaseException) -> bool:
    return isinstance(error, ValueError)


HOOKS = WellnessHistoryHooks(skippable=_skippable)


class SdkClient:
    """A client answering the daily summary range and the weigh-in range."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def get_daily_summaries(self, start: str, end: str) -> dict[str, Any]:
        self.calls.append(("get_daily_summaries", (start, end)))
        return {
            "data": [
                {
                    "calendarDate": "2021-03-01",
                    "heartRate": {"minValue": 45, "restingValue": 46},
                },
                {"calendarDate": "2021-03-02", "heartRate": {"restingValue": 0}},
            ]
        }

    def get_weigh_ins(self, start: str, end: str) -> dict[str, Any]:
        self.calls.append(("get_weigh_ins", (start, end)))
        return {
            "dailyWeightSummaries": [
                {
                    "summaryDate": "2021-03-01",
                    "latestWeight": {
                        "samplePk": 77,
                        "calendarDate": "2021-03-01",
                        "weight": 90_000.0,
                        "timestampGMT": 1_614_585_600_000,
                    },
                }
            ]
        }


class CollectorTests(unittest.TestCase):
    def collect(
        self, client: Any, hooks: WellnessHistoryHooks = HOOKS
    ) -> dict[str, Any]:
        return collect_wellness_history(
            client, START, END, external_call=_external_call, hooks=hooks
        )

    def test_daily_summaries_are_read_in_ranges_of_at_most_31_days(
        self,
    ) -> None:
        client = SdkClient()
        collect_wellness_history(
            client,
            date(2021, 1, 1),
            date(2021, 3, 31),
            external_call=_external_call,
            hooks=HOOKS,
        )

        self.assertEqual(
            [args for name, args in client.calls if name == "get_daily_summaries"],
            [
                ("2021-01-01", "2021-01-31"),
                ("2021-02-01", "2021-03-03"),
                ("2021-03-04", "2021-03-31"),
            ],
        )

    def test_a_range_without_weigh_ins_is_no_record(self) -> None:
        client = SdkClient()
        client.get_weigh_ins = lambda _start, _end: {  # type: ignore[method-assign,assignment]
            "dailyWeightSummaries": [],
            "totalAverage": {"weight": None},
        }
        payload = self.collect(client)

        self.assertEqual(payload["weight"], [])
        self.assertEqual(payload["provider_sync"]["pagination"]["weight"]["records"], 0)

    def test_a_skippable_source_failure_skips_only_that_source(self) -> None:
        client = SdkClient()
        client.get_daily_summaries = lambda *_: "not a range"  # type: ignore[method-assign,assignment]
        failures: list[str] = []
        payload = self.collect(
            client,
            WellnessHistoryHooks(
                skippable=_skippable,
                capability_failure=lambda source, _error: failures.append(source),
            ),
        )

        self.assertEqual(payload["skipped_sources"], ["daily_stats"])
        self.assertNotIn("daily_stats", payload)
        # A skipped source leaves the shared capability pause state alone.
        self.assertEqual(failures, [])
        self.assertIn("weight", payload)

    def test_a_retryable_source_failure_counts_toward_the_pause(self) -> None:
        client = SdkClient()

        def fail(*_: Any) -> Any:
            raise RuntimeError("rate limited")

        client.get_daily_summaries = fail  # type: ignore[method-assign,assignment]
        failures: list[str] = []

        with self.assertRaises(RuntimeError):
            self.collect(
                client,
                WellnessHistoryHooks(
                    skippable=_skippable,
                    capability_failure=lambda source, _error: failures.append(source),
                ),
            )
        self.assertEqual(failures, ["daily_stats"])

    def test_a_paused_source_ends_the_read_before_any_call(self) -> None:
        client = SdkClient()

        with self.assertRaises(WellnessSourcePaused):
            self.collect(
                client,
                WellnessHistoryHooks(
                    skippable=_skippable,
                    capability_allowed=lambda source: source != "daily_stats",
                ),
            )
        self.assertEqual(client.calls, [])


class _Coordination:
    def __init__(self, free: bool = True) -> None:
        self.free = free
        self.released = 0

    @contextmanager
    def operation(self):
        yield

    def acquire(self, *, timeout: float | None = None) -> bool:
        return self.free

    def release(self) -> None:
        self.released += 1


class _Cursors:
    def __init__(self) -> None:
        self.writes: list[tuple[str, str, str]] = []

    def update_cursor(
        self, provider: str, stream: str, cursor: str, high_water_mark: Any = None
    ) -> None:
        self.writes.append((provider, stream, cursor))


class _Reader:
    def __init__(self, client: Any, paused: bool = False) -> None:
        self.client = client
        self.paused = paused

    def fetch_wellness_history(self, start: date, end: date) -> dict[str, Any]:
        if self.paused:
            raise WellnessSourcePaused("daily_stats")
        return collect_wellness_history(
            self.client,
            start,
            end,
            external_call=_external_call,
            hooks=WellnessHistoryHooks(skippable=_skippable),
        )


class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = sqlite3.connect(Path(temporary.name) / "wellness.db")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        initialize_schema(self.db)
        self.db.commit()
        self.writer = GarminSnapshotWriter(
            KeyValueRepository(lambda: NOW), lambda: ZONE
        )
        self.cursors = _Cursors()
        self.coordination = _Coordination()

    def service(
        self, client: Any, paused: bool = False
    ) -> GarminWellnessHistoryService:
        return GarminWellnessHistoryService(
            reader=_Reader(client, paused),
            database_manager=FakeManager(self.db),
            snapshot_writer=self.writer,
            sync_state_repository=self.cursors,
            coordination=self.coordination,
            utc_now=lambda: NOW,
            configured=lambda: True,
        )

    def store(self, sections: dict[str, Any]) -> None:
        self.writer.write_refresh(
            self.db,
            fetched_at="2026-10-01T08:00:00+00:00",
            sections=sections,
            view={},
            windows={},
            allowed=frozenset(sections),
        )
        self.db.commit()

    def record_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM provider_records").fetchone()[0]

    def weight_rows(self) -> list[tuple[Any, ...]]:
        return [
            tuple(row)
            for row in self.db.execute(
                "SELECT id, payload FROM provider_records "
                "WHERE source_record_id LIKE 'weight%' ORDER BY id"
            )
        ]

    def metrics(self, day: str) -> dict[str, float]:
        return {
            row["metric"]: row["value"]
            for row in self.db.execute(
                "SELECT metric, value FROM observations WHERE provider = 'garmin' "
                "AND observed_on = ? AND state = 'active'",
                (day,),
            )
        }

    def test_diagnostics_count_ended_days_by_their_stored_calories(self) -> None:
        self.store(
            {
                "daily_stats": [
                    # Stored before Garmin had the calories: the resting part only.
                    {"calendarDate": "2026-11-07", "bmrKilocalories": 1700},
                    {"calendarDate": "2026-11-08", "totalKilocalories": 2500},
                    # A second summary of a day, stored under its own id key.
                    {"id": 7, "calendarDate": "2026-11-08", "totalKilocalories": 2500},
                    {"calendarDate": "2026-11-09", "totalKilocalories": 2600,
                     "activeKilocalories": 800},
                    # The range endpoint's nested form counts the same way.
                    {"calendarDate": "2026-11-14",
                     "calories": {"burnedTotal": 2400, "burnedActive": 600}},
                    # Today has not ended, and August lies outside the 90 days.
                    {"calendarDate": "2026-11-15"},
                    {"calendarDate": "2026-08-01"},
                ]
            }
        )  # fmt: skip
        self.assertEqual(
            summarize_daily_calories(self.db, date(2026, 11, 15)),
            {
                "days": 90,
                "complete": 2,
                "partial": 1,
                "without_calories": 1,
                "without_summary": 86,
                "several_summaries": 1,
            },
        )

    def test_backfill_adds_the_daily_summaries_and_the_weight(self) -> None:
        result = self.service(SdkClient()).backfill(2, END)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["start"], "2021-03-01")
        self.assertEqual(self.metrics("2021-03-01")["weight"], 90.0)
        self.assertEqual(
            self.cursors.writes, [("garmin", "wellness_history", "2021-03-01")]
        )
        self.assertEqual(self.coordination.released, 1)

    def test_stored_days_stay_untouched_and_nothing_is_deleted(self) -> None:
        stored_summary = {
            "calendarDate": "2021-03-01",
            "heartRate": {"restingValue": 50},
        }
        self.store({"daily_stats": [stored_summary]})
        before = self.record_count()
        client = SdkClient()

        self.service(client).backfill(2, END)

        self.assertGreaterEqual(self.record_count(), before)
        self.assertEqual(
            garmin_store.read_item(self.db, "daily_stats", "2021-03-01"),
            stored_summary,
        )

    def test_weigh_ins_merge_into_the_stored_envelope(self) -> None:
        recent = {
            "dailyWeightSummaries": [
                {
                    "summaryDate": "2026-11-04",
                    "latestWeight": {
                        "samplePk": 99,
                        "calendarDate": "2026-11-04",
                        "weight": 88_000.0,
                        "timestampGMT": 1_793_779_200_000,
                    },
                }
            ]
        }
        self.store({"weight": [recent]})

        self.service(SdkClient()).backfill(2, END)

        self.assertEqual(self.metrics("2026-11-04")["weight"], 88.0)
        self.assertEqual(self.metrics("2021-03-01")["weight"], 90.0)

    def test_weigh_ins_already_stored_rewrite_nothing(self) -> None:
        self.service(SdkClient()).backfill(2, END)
        stored = self.weight_rows()

        result = self.service(SdkClient()).backfill(2, END)

        self.assertNotIn("weight", result["written"])
        self.assertEqual(self.weight_rows(), stored)

    def test_a_paused_source_fails_the_chunk_as_rate_limited(self) -> None:
        with self.assertRaises(AppError) as raised:
            self.service(SdkClient(), paused=True).backfill(2, END)

        self.assertEqual(raised.exception.reason, "rate_limited")
        self.assertEqual(self.cursors.writes, [])

    def test_a_busy_garmin_sync_fails_the_chunk_without_a_read(self) -> None:
        self.coordination.free = False
        client = SdkClient()

        with self.assertRaises(AppError) as raised:
            self.service(client).backfill(2, END)

        self.assertEqual(raised.exception.reason, "provider_busy")
        self.assertEqual(client.calls, [])


class _State:
    def __init__(self) -> None:
        self.cursors: list[tuple[str, str, str]] = []

    def update_cursor(self, provider: str, stream: str, cursor: str, *_: Any) -> None:
        self.cursors.append((provider, stream, cursor))

    def sync_period(self, *_: Any) -> int:
        return 30


class _Queue:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def enqueue(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append((args, kwargs))

    def backfill_continued(
        self,
        provider: str,
        end_date: str,
        created_since: str,
        job_type: str,
        exclude_job_id: str = "",
    ) -> bool:
        return any(
            args[:2] == (provider, job_type) and args[2]["end_date"] == end_date
            for args, _ in self.calls
        )


class _Wellness:
    def __init__(self, records: int = 3, available: bool = True) -> None:
        self.records = records
        self.is_available = available
        self.calls: list[tuple[int, date]] = []

    def available(self) -> bool:
        return self.is_available

    def backfill(self, days: int, end: date) -> dict[str, Any]:
        self.calls.append((days, end))
        return {"status": "ok", "window_records": self.records}


class _Unused:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected call {name}")


class ExecutorTests(unittest.TestCase):
    def owner(self, wellness: Any) -> tuple[GarminSyncJobOwner, HistoricalSyncJobOwner]:
        self.state = _State()
        self.queue = _Queue()
        historical = HistoricalSyncJobOwner(
            sync_state_repository=cast(Any, self.state),
            queue_service=cast(Any, self.queue),
            local_now=lambda: datetime(2026, 11, 6, 12, tzinfo=UTC),
            sync_period_defaults={},
            all_sync_days=-1,
            sync_chunk_days=90,
            sync_earliest_date=date(2020, 1, 1),
        )
        owner = GarminSyncJobOwner(
            historical_sync=historical,
            garmin_sync_service=cast(Any, _Unused()),
            garmin_fixture_loader=cast(Any, _Unused()),
            all_sync_days=-1,
            wellness_history_service=wellness,
        )
        return owner, historical

    def test_the_first_chunk_ends_below_the_automatic_window_and_continues(
        self,
    ) -> None:
        wellness = _Wellness()
        owner, historical = self.owner(wellness)
        job = {"id": "job-1", "type": "wellness_backfill", "provider": "garmin"}

        result = owner.execute(job, {"days": 90}, "startup")
        historical.queue_next(job, result, "completed")

        self.assertEqual(wellness.calls, [(90, date(2026, 11, 4))])
        self.assertEqual(result["historical_next_end"], "2026-08-06")
        args, kwargs = self.queue.calls[0]
        self.assertEqual(args[:2], ("garmin", "wellness_backfill"))
        self.assertEqual(args[2]["end_date"], "2026-08-06")
        self.assertEqual(kwargs["requested_by"], "backfill")

    def test_two_empty_chunks_park_the_wellness_cursor_at_the_floor(self) -> None:
        owner, _ = self.owner(_Wellness(records=0))
        job = {"id": "job-2", "type": "wellness_backfill", "provider": "garmin"}

        result = owner.execute(
            job, {"days": 90, "end_date": "2023-01-01", "empty_chunks": 1}, "backfill"
        )

        self.assertIsNone(result["historical_next_end"])
        self.assertEqual(
            self.state.cursors, [("garmin", "wellness_history", "2020-01-01")]
        )

    def test_fixture_mode_skips_without_cursor_or_continuation(self) -> None:
        wellness = _Wellness(available=False)
        owner, historical = self.owner(wellness)
        job = {"id": "job-4", "type": "wellness_backfill", "provider": "garmin"}

        result = owner.execute(job, {"days": 90}, "startup")
        historical.queue_next(job, result, "completed")

        self.assertEqual(wellness.calls, [])
        self.assertEqual(self.state.cursors, [])
        self.assertEqual(self.queue.calls, [])

    def test_a_window_below_the_floor_ends_without_a_read(self) -> None:
        wellness = _Wellness()
        owner, _ = self.owner(wellness)
        job = {"id": "job-3", "type": "wellness_backfill", "provider": "garmin"}

        result = owner.execute(job, {"end_date": "2019-12-31"}, "backfill")

        self.assertIsNone(result["historical_next_end"])
        self.assertEqual(wellness.calls, [])
        self.assertEqual(
            self.state.cursors, [("garmin", "wellness_history", "2020-01-01")]
        )


if __name__ == "__main__":
    unittest.main()
