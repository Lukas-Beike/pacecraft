"""Focused tests for persistent synchronization-job execution."""

from __future__ import annotations

import unittest
from datetime import UTC, date, datetime
from inspect import signature
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock, patch

from backend.canonical.vocabulary import GARMIN_ID
from backend.errors import AppError
from backend.sync.executor import (
    RETIRED_JOB_REASON,
    GarminJobAdapter,
    GarminSyncJobOwner,
    HistoricalSyncJobOwner,
    SyncJobExecutor,
    dispatch_provider_job,
    is_retired_job,
)


class RecordingService:
    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        self.result = {"status": "ok"} if result is None else result
        self.error = error
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def sync(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        if self.error:
            raise self.error
        return self.result


class RecordingWellness:
    def __init__(self) -> None:
        self.result: dict[str, Any] = {"status": "ok"}
        self.is_available = True
        self.calls: list[tuple[int, date]] = []

    def available(self) -> bool:
        return self.is_available

    def backfill(self, days: int, end: date) -> dict[str, Any]:
        self.calls.append((days, end))
        return self.result


class RecordingStateRepository:
    def __init__(self, period: int = 30) -> None:
        self.period = period
        self.calls: list[tuple[Any, ...]] = []
        self.cursor_updates: list[tuple[str, str, str]] = []

    def sync_period(self, *args: Any) -> int:
        self.calls.append(args)
        return self.period

    def update_cursor(self, provider: str, stream: str, cursor: str) -> None:
        self.cursor_updates.append((provider, stream, cursor))


class RecordingFixtureLoader:
    def __init__(self, path: Path | None = None) -> None:
        self.fixture_path = path

    def path(self) -> Path | None:
        return self.fixture_path


class RecordingOutcomes:
    def __init__(self, fallback_status: str = "completed") -> None:
        self.fallback_status = fallback_status
        self.complete_calls: list[tuple[str, Any]] = []
        self.failure_calls: list[tuple[dict[str, Any], BaseException]] = []
        self.complete_error: Exception | None = None
        self.failure_error: Exception | None = None
        self.update_calls: list[tuple[str, str]] = []

    def update(self, job_id: str, status: str, **_: Any) -> None:
        self.update_calls.append((job_id, status))

    def complete(
        self, job_id: str, result: Any, *, job: dict[str, Any] | None = None
    ) -> str:
        self.complete_calls.append((job_id, result))
        if self.complete_error:
            raise self.complete_error
        return self.fallback_status

    def record_failure(self, job: dict[str, Any], error: BaseException) -> None:
        self.failure_calls.append((job, error))
        if self.failure_error:
            raise self.failure_error


class RecordingQueue:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def enqueue(self, *args: Any, **kwargs: Any) -> None:
        self.calls.append((args, kwargs))

    def backfill_continued(
        self,
        provider: str,
        end_date: str,
        created_since: str,
        job_type: str = "historical_backfill",
        exclude_job_id: str = "",
    ) -> bool:
        return any(
            args[0] == provider
            and args[1] == job_type
            and args[2]["end_date"] == end_date
            for args, _kwargs in self.calls
        )


def build_historical_sync(
    state: Any, queue: Any, earliest: date = date(2000, 1, 1)
) -> HistoricalSyncJobOwner:
    return HistoricalSyncJobOwner(
        sync_state_repository=state,
        queue_service=queue,
        local_now=lambda: datetime(2026, 9, 20, 12, tzinfo=UTC),
        sync_period_defaults={"intervals": 90, "garmin": 30},
        all_sync_days=-1,
        sync_chunk_days=90,
        sync_earliest_date=earliest,
    )


class SyncJobExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.garmin = RecordingService()
        self.wellness = RecordingWellness()
        self.state = RecordingStateRepository()
        self.outcomes = RecordingOutcomes()
        self.queue = RecordingQueue()
        self.fixture = RecordingFixtureLoader()
        self.executor = self.make_executor()

    def make_executor(self, after_job: Any = None) -> SyncJobExecutor:
        historical_sync = build_historical_sync(self.state, self.queue)
        self.after_job_calls: list[bool] = []
        return SyncJobExecutor(
            job_owners={
                GARMIN_ID: GarminJobAdapter(
                    jobs=GarminSyncJobOwner(
                        historical_sync=historical_sync,
                        garmin_sync_service=self.garmin,
                        garmin_fixture_loader=self.fixture,
                        all_sync_days=-1,
                        wellness_history_service=self.wellness,
                    )
                ),
            },
            historical_sync=historical_sync,
            outcome_service=self.outcomes,
            all_sync_days=-1,
            after_job=after_job or (lambda job: self.after_job_calls.append(True)),
        )

    def test_executor_has_concrete_owner_dependencies_not_parameter_bag(self) -> None:
        parameters = signature(SyncJobExecutor).parameters
        self.assertLessEqual(len(parameters), 7)
        self.assertEqual(
            set(parameters),
            {
                "job_owners",
                "historical_sync",
                "outcome_service",
                "all_sync_days",
                "after_job",
            },
        )

    @staticmethod
    def job(
        provider: str, job_type: str = "refresh", payload: Any = None
    ) -> dict[str, Any]:
        return {
            "id": "job-123",
            "provider": provider,
            "type": job_type,
            "payload": {} if payload is None else payload,
        }

    def test_a_job_of_a_retired_provider_or_type_ends_unrun(self) -> None:
        # Jobs an earlier release queued (Intervals.icu and Wahoo reads and
        # writes, weather, calendar, the nutrition push #4031) call no service.
        for provider, job_type, payload in (
            ("intervals", "plan_push", {"entries": []}),
            ("intervals", "competition_push", {"reason": "manual"}),
            ("intervals", "nutrition_sync", {"date": "2026-09-24"}),
            ("wahoo", "refresh", {}),
            ("calendar", "refresh", {}),
            ("weather", "refresh", {"force": False}),
            ("garmin", "stream_backfill", {}),
        ):
            with self.subTest(provider=provider, job_type=job_type):
                self.outcomes.complete_calls.clear()
                job = self.job(provider, job_type, payload)
                self.assertTrue(is_retired_job(job))

                self.executor.run(job)

                self.assertEqual(
                    self.outcomes.complete_calls,
                    [("job-123", {"status": "skipped", "reason": RETIRED_JOB_REASON})],
                )
                self.assertEqual(self.outcomes.failure_calls, [])
                self.assertEqual(self.garmin.calls, [])
                self.assertEqual(self.after_job_calls, [])

    def test_a_live_job_is_not_retired(self) -> None:
        for job_type in ("refresh", "historical_backfill", "wellness_backfill"):
            with self.subTest(job_type=job_type):
                self.assertFalse(is_retired_job(self.job("garmin", job_type)))

    def test_garmin_historical_default_starts_after_two_day_refresh_window(
        self,
    ) -> None:
        self.garmin.result = {"status": "ok"}

        self.executor.execute(self.job("garmin", "historical_backfill", {"days": 30}))

        self.assertEqual(self.garmin.calls[-1][1]["end_date"], date(2026, 9, 18))

    def test_garmin_refresh_forwards_explicit_catchup_end_date(self) -> None:
        self.executor.execute(
            self.job("garmin", payload={"days": 90, "end_date": "2025-05-29"})
        )
        self.assertEqual(self.garmin.calls[-1][1]["days"], 90)
        self.assertEqual(self.garmin.calls[-1][1]["end_date"], date(2025, 5, 29))
        self.assertTrue(self.garmin.calls[-1][1]["include_recovery"])
        self.assertNotIn("historical_next_end", self.garmin.result)

    def test_garmin_refresh_without_days_resolves_the_garmin_sync_period(self) -> None:
        self.executor.execute(self.job("garmin"))

        self.assertEqual(self.garmin.calls[-1][1]["days"], 30)
        self.assertEqual(self.state.calls[-1][0], "garmin")

    def test_garmin_historical_fixture_omits_end_date(self) -> None:
        self.fixture.fixture_path = Path("fixture.json")
        self.garmin.result = {"status": "partial"}

        result = self.executor.execute(
            self.job(
                "garmin",
                "historical_backfill",
                {"days": 30, "end_date": "2026-06-01"},
            )
        )

        self.assertEqual(result["historical_next_end"], "2026-05-02")
        self.assertEqual(
            self.garmin.calls,
            [
                (
                    (),
                    {
                        "days": 30,
                        "operation_id": "job-123",
                        "reason": "Persistenter Providerjob",
                        "include_recovery": False,
                    },
                )
            ],
        )

    def test_a_wellness_backfill_chunk_reads_history_only(self) -> None:
        self.wellness.result = {"status": "ok", "window_records": 4}

        result = self.executor.execute(
            self.job(
                "garmin", "wellness_backfill", {"days": 90, "end_date": "2026-09-01"}
            )
        )

        self.assertEqual(self.wellness.calls, [(90, date(2026, 9, 1))])
        self.assertEqual(self.garmin.calls, [])
        self.assertEqual(result["historical_next_end"], "2026-06-03")

    def test_a_wellness_backfill_without_credentials_moves_no_cursor(self) -> None:
        self.wellness.is_available = False

        result = self.executor.execute(
            self.job("garmin", "wellness_backfill", {"end_date": "2026-09-01"})
        )

        self.assertEqual(result["reason"], "not_configured")
        self.assertEqual(self.wellness.calls, [])
        self.assertEqual(self.state.cursor_updates, [])

    def test_backfill_below_the_floor_ends_without_a_fetch(self) -> None:
        self.executor.run(
            self.job(
                "garmin", "historical_backfill", {"days": 90, "end_date": "1999-12-01"}
            )
        )

        self.assertEqual(self.garmin.calls, [])
        self.assertEqual(self.queue.calls, [])
        self.assertEqual(
            self.state.cursor_updates, [("garmin", "historical", "2000-01-01")]
        )

    def test_historical_window_uses_a_configured_floor(self) -> None:
        historical = build_historical_sync(self.state, self.queue, date(2020, 1, 1))

        days, end = historical.window(
            {"days": 90, "end_date": "2020-02-01"}, "historical_backfill", lambda: 30
        )

        self.assertEqual((days, end), (32, date(2020, 2, 1)))

    def test_historical_chain_stops_after_two_empty_chunks_and_parks_cursor(
        self,
    ) -> None:
        self.garmin.result = {"status": "ok", "window_records": 0}
        job = self.job(
            "garmin",
            "historical_backfill",
            {"days": 90, "end_date": "2026-09-01"},
        )

        self.executor.run(job)

        first = self.queue.calls[0][0][2]
        self.assertEqual(first["empty_chunks"], 1)
        self.assertEqual(self.state.cursor_updates, [])

        self.queue.calls.clear()
        self.executor.run(
            self.job("garmin", "historical_backfill", {**first, "days": 90})
        )

        self.assertEqual(self.queue.calls, [])
        self.assertEqual(
            self.state.cursor_updates, [("garmin", "historical", "2000-01-01")]
        )

    def test_chunk_without_a_record_count_is_not_empty(self) -> None:
        self.garmin.result = {"status": "ok"}
        self.executor.run(
            self.job(
                "garmin",
                "historical_backfill",
                {"days": 90, "end_date": "2026-09-01", "empty_chunks": 1},
            )
        )

        self.assertEqual(len(self.queue.calls), 1)
        self.assertNotIn("empty_chunks", self.queue.calls[0][0][2])

    def test_run_stops_historical_chain_after_partial_window(self) -> None:
        self.outcomes.fallback_status = "partial"
        self.garmin.result = {"status": "partial"}
        job = self.job(
            "garmin",
            "historical_backfill",
            {"days": 90, "end_date": "2026-09-01"},
        )

        self.executor.run(job)

        self.assertEqual(self.queue.calls, [])

    def test_run_survives_failure_while_recording_failure(self) -> None:
        self.garmin.error = RuntimeError("provider failure")
        self.outcomes.failure_error = RuntimeError("store failure")
        job = self.job("garmin")

        with self.assertLogs("intervals_coach", level="ERROR") as logs:
            self.executor.run(job)

        self.assertEqual(self.outcomes.update_calls, [("job-123", "failed")])
        self.assertNotIn("store failure", " ".join(logs.output))

    def test_completed_job_runs_the_after_job_hook(self) -> None:
        self.executor.run(self.job("garmin"))
        self.assertEqual(self.after_job_calls, [True])

    def test_a_contended_job_is_requeued_not_completed_or_failed(self) -> None:
        self.outcomes.fallback_status = "queued"
        job = self.job("garmin")

        self.executor.run(job)

        self.assertEqual(len(self.outcomes.complete_calls), 1)
        self.assertEqual(self.outcomes.failure_calls, [])
        self.assertEqual(self.after_job_calls, [])

    def test_failed_job_skips_the_after_job_hook(self) -> None:
        self.garmin.error = RuntimeError("provider failure")
        self.executor.run(self.job("garmin"))
        self.assertEqual(self.after_job_calls, [])

    def test_failing_after_job_hook_keeps_the_completed_outcome(self) -> None:
        def broken(job: Any) -> None:
            raise RuntimeError("hook failure")

        executor = self.make_executor(after_job=broken)
        with self.assertLogs("intervals_coach", level="ERROR") as logs:
            executor.run(self.job("garmin"))
        self.assertEqual(len(self.outcomes.complete_calls), 1)
        self.assertEqual(self.outcomes.failure_calls, [])
        self.assertNotIn("hook failure", " ".join(logs.output))

    def test_run_records_execution_failure_without_reraising(self) -> None:
        failure = RuntimeError("isolated provider failure")
        self.garmin.error = failure
        job = self.job("garmin")

        self.executor.run(job)

        self.assertEqual(self.outcomes.failure_calls, [(job, failure)])
        self.assertEqual(self.outcomes.complete_calls, [])

    def test_run_leaves_already_running_retry_classification_to_outcome_service(
        self,
    ) -> None:
        temporary = AppError(409, "busy", reason="temporary_error")
        self.outcomes.complete_error = temporary
        self.garmin.result = {"status": "already_running"}
        job = self.job("garmin")

        self.executor.run(job)

        self.assertEqual(self.outcomes.failure_calls, [(job, temporary)])
        self.assertEqual(self.queue.calls, [])

    def test_validation_error_keeps_existing_app_error_mapping(self) -> None:
        with self.assertRaises(AppError) as raised:
            self.executor.execute(self.job("garmin", "refresh", {"unknown": True}))
        self.assertEqual(raised.exception.status, 400)
        self.assertEqual(raised.exception.reason, "invalid_job_request")


class HistoricalWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.historical = build_historical_sync(
            RecordingStateRepository(), RecordingQueue()
        )

    def test_explicit_days_do_not_resolve_the_provider_default(self) -> None:
        resolved: list[bool] = []

        def sync_days() -> int:
            resolved.append(True)
            return 30

        self.assertEqual(
            self.historical.window({"days": 12}, "refresh", sync_days), (12, None)
        )
        self.assertEqual(resolved, [])
        self.assertEqual(self.historical.window({}, "refresh", sync_days), (30, None))
        self.assertEqual(resolved, [True])

    def test_backfill_uses_the_provider_refresh_span_as_its_end_boundary(self) -> None:
        self.assertEqual(
            self.historical.window({"days": 500}, "historical_backfill", lambda: 2),
            (90, date(2026, 9, 18)),
        )


class ProviderJobAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.job = {"id": "job-123", "provider": "garmin", "type": "refresh"}

    def test_the_adapter_delegates_to_the_owner(self) -> None:
        jobs = Mock()
        jobs.execute.return_value = {"status": "ok"}
        adapter = GarminJobAdapter(jobs=jobs)

        self.assertEqual(
            adapter.execute(self.job, {"days": 3}, "manual", job_type="refresh"),
            {"status": "ok"},
        )
        jobs.execute.assert_called_once_with(self.job, {"days": 3}, "manual")

    def test_only_a_finished_refresh_retries_the_pending_body_writes(self) -> None:
        jobs, body_push = Mock(), Mock()
        jobs.execute.return_value = {"status": "ok"}
        adapter = GarminJobAdapter(jobs=jobs, body_push=body_push)

        adapter.execute(self.job, {}, "manual", job_type="historical_backfill")
        body_push.retry_pending.assert_not_called()

        adapter.execute(self.job, {}, "manual", job_type="refresh")
        body_push.retry_pending.assert_called_once_with()

    def test_only_a_finished_refresh_retries_the_pending_wahoo_weight(self) -> None:
        jobs, weight_push = Mock(), Mock()
        jobs.execute.return_value = {"status": "ok"}
        adapter = GarminJobAdapter(jobs=jobs, weight_push=weight_push)

        adapter.execute(self.job, {}, "manual", job_type="historical_backfill")
        weight_push.retry_pending.assert_not_called()
        jobs.execute.side_effect = RuntimeError("failed refresh")
        with self.assertRaises(RuntimeError):
            adapter.execute(self.job, {}, "manual", job_type="refresh")
        weight_push.retry_pending.assert_not_called()

        jobs.execute.side_effect = None
        adapter.execute(self.job, {}, "manual", job_type="refresh")
        weight_push.retry_pending.assert_called_once_with()


class DispatchProviderJobTests(unittest.TestCase):
    def test_unknown_provider_keeps_the_existing_rejection(self) -> None:
        envelope = {"provider": "unknown", "type": "refresh", "payload": {}}

        with self.assertRaises(AppError) as raised:
            dispatch_provider_job({}, {"id": "job-1"}, envelope)

        self.assertEqual(raised.exception.status, 400)
        self.assertEqual(str(raised.exception), "Unbekannter Providerjob.")
        self.assertEqual(raised.exception.reason, "invalid_job_request")


def _fake_owner(result: dict[str, Any] | None = None) -> Mock:
    """A provider job owner that records its calls and returns a fixed outcome."""
    return Mock(execute=Mock(return_value=result or {"status": "completed"}))


class ProviderJobOwnerDispatchTests(unittest.TestCase):
    """Drive orchestration through a fake owner registered under the Garmin id."""

    def setUp(self) -> None:
        self.owner = _fake_owner({"status": "completed", "rows": 3})
        self.job = {
            "id": "job-garmin",
            "provider": GARMIN_ID,
            "type": "refresh",
            "payload": {"reason": "garmin sync"},
        }
        self.envelope = {
            "provider": GARMIN_ID,
            "type": "refresh",
            "payload": {"reason": "garmin sync"},
        }

    def executor(self, owner: Mock, **extra: Any) -> SyncJobExecutor:
        return SyncJobExecutor(
            job_owners={GARMIN_ID: owner},
            historical_sync=extra.pop("historical_sync", Mock()),
            outcome_service=cast(Any, extra.pop("outcomes", RecordingOutcomes())),
            all_sync_days=-1,
        )

    def test_dispatch_routes_the_owner_by_provider_id(self) -> None:
        result = dispatch_provider_job({GARMIN_ID: self.owner}, self.job, self.envelope)

        self.assertEqual(result, {"status": "completed", "rows": 3})
        self.owner.execute.assert_called_once_with(
            self.job, {"reason": "garmin sync"}, "garmin sync", job_type="refresh"
        )

    def test_executor_normalizes_the_stored_job_and_runs_the_owner(self) -> None:
        result = self.executor(self.owner).execute(self.job)

        self.assertEqual(result, {"status": "completed", "rows": 3})
        self.owner.execute.assert_called_once_with(
            self.job, {"reason": "garmin sync"}, "garmin sync", job_type="refresh"
        )

    def test_run_completes_the_job_and_queues_its_declared_follow_up(self) -> None:
        expected = {"status": "completed", "historical_next_end": "2026-01-01"}
        outcomes = RecordingOutcomes()
        historical = Mock()

        self.executor(
            _fake_owner(expected), outcomes=outcomes, historical_sync=historical
        ).run(self.job)

        self.assertEqual(outcomes.complete_calls, [("job-garmin", expected)])
        historical.queue_next.assert_called_once_with(self.job, expected, "completed")
        self.assertEqual(outcomes.failure_calls, [])

    def test_unknown_provider_is_retired_before_dispatch(self) -> None:
        job = {**self.job, "provider": "unregistered"}
        outcomes = RecordingOutcomes()

        self.executor(self.owner, outcomes=outcomes).run(job)

        self.assertEqual(
            outcomes.complete_calls,
            [("job-garmin", {"status": "skipped", "reason": RETIRED_JOB_REASON})],
        )
        self.owner.execute.assert_not_called()

    def test_unknown_provider_is_rejected_by_normalization(self) -> None:
        job = {**self.job, "provider": "unregistered"}

        with self.assertRaises(AppError) as raised:
            self.executor(self.owner).execute(job)

        self.assertEqual(raised.exception.status, 400)
        self.assertEqual(raised.exception.reason, "invalid_job_request")
        self.owner.execute.assert_not_called()


class BackfillChainHookTests(unittest.TestCase):
    """The completion hook runs once when a backfill chain ends, not per chunk."""

    def run_chunk(
        self, job_type: str, result: dict[str, Any], fallback_status: str = "completed"
    ) -> list[dict[str, Any]]:
        hooked: list[dict[str, Any]] = []
        executor = SyncJobExecutor(
            job_owners={GARMIN_ID: _fake_owner(result)},
            historical_sync=Mock(),
            outcome_service=cast(Any, RecordingOutcomes(fallback_status)),
            all_sync_days=-1,
            after_job=lambda job: hooked.append(dict(job)),
        )
        job = {"id": "job-chain", "provider": GARMIN_ID, "type": job_type}
        envelope = {"provider": GARMIN_ID, "type": job_type, "payload": {}}
        with patch(
            "backend.sync.executor.normalize_sync_job_request", return_value=envelope
        ):
            executor.run(job)
        return hooked

    def test_a_chunk_that_hands_over_to_a_next_chunk_skips_the_hook(self) -> None:
        for job_type in ("historical_backfill", "wellness_backfill"):
            with self.subTest(job_type=job_type):
                hooked = self.run_chunk(
                    job_type,
                    {"status": "ok", "historical_next_end": "2026-01-01"},
                )
                self.assertEqual(hooked, [])

    def test_the_chunk_that_ends_the_chain_runs_the_hook_once(self) -> None:
        for job_type in ("historical_backfill", "wellness_backfill"):
            with self.subTest(job_type=job_type):
                hooked = self.run_chunk(
                    job_type, {"status": "ok", "historical_next_end": None}
                )
                self.assertEqual([job["type"] for job in hooked], [job_type])

    def test_a_partial_chunk_stops_the_chain_and_runs_the_hook(self) -> None:
        hooked = self.run_chunk(
            "historical_backfill",
            {"status": "partial", "historical_next_end": "2026-01-01"},
            fallback_status="partial",
        )

        self.assertEqual(len(hooked), 1)

    def test_a_refresh_job_always_runs_the_hook(self) -> None:
        hooked = self.run_chunk(
            "refresh", {"status": "ok", "historical_next_end": "2026-01-01"}
        )

        self.assertEqual(len(hooked), 1)


if __name__ == "__main__":
    unittest.main()
