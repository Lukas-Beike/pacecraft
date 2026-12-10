"""Unit tests for the concrete daily and startup schedule policies."""

from __future__ import annotations

import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Any, Literal, cast
from unittest.mock import Mock

from backend.canonical.vocabulary import GARMIN_ID
from backend.sync.gates import ProviderResyncGate
from backend.sync.schedule_policies import GarminSchedulePolicy
from backend.sync.scheduler import StartupSyncScheduler, StartupSyncSchedulerConfig


class _FakePolicy:
    """Answers scheduling questions from fixed flags and records refreshes."""

    def __init__(self, *, configured: bool = True, blocked: bool = False) -> None:
        self._configured = configured
        self._blocked = blocked
        self.refresh_calls: list[tuple[str, str]] = []

    def configured(self) -> bool:
        return self._configured

    def blocked(self) -> bool:
        return self._blocked

    def refresh_payload(
        self, trigger: Literal["daily", "startup"], reason: str
    ) -> dict[str, Any]:
        self.refresh_calls.append((trigger, reason))
        return {"days": 14, "reason": reason, "trigger": trigger}


class _Profile:
    def __init__(self, location: str = "Synthetic city") -> None:
        self.location = location

    def get(self) -> dict[str, str]:
        return {"weather_location": self.location}


class _Garmin:
    def __init__(self, configured: bool = True, end_date: date | None = None) -> None:
        self.is_configured = configured
        self.end_date = end_date
        self.window_requests: list[int] = []

    details_due = False
    daily_retry_due = False
    sdk_overdue = False

    def configured(self) -> bool:
        return self.is_configured

    def startup_refresh_due(self, change_due) -> bool:
        return True

    def automatic_sync_window(self, minimum_days: int) -> tuple[int, date | None]:
        self.window_requests.append(minimum_days)
        return 9, self.end_date


class _SyncState:
    def __init__(self) -> None:
        self.period_reads: list[tuple[str, Any, int]] = []

    def sync_period(self, provider: str, defaults: Any, all_days: int) -> int:
        self.period_reads.append((provider, defaults, all_days))
        return 21

    def cursor(self, provider: str, kind: str) -> dict[str, Any]:
        return {}

    def adopt_intervals_export_time(self) -> None:
        pass


class _Database:
    def __init__(self) -> None:
        self.opened = 0

    @contextmanager
    def unit_of_work(self) -> Iterator[object]:
        self.opened += 1
        yield object()


class _KeyValues:
    def __init__(self, sync_running: str | None = None) -> None:
        self.sync_running = sync_running

    def get(self, _db: object, key: str) -> str | None:
        return self.sync_running if key == "sync_running" else None


class _Gate:
    def __init__(self, resetting: bool) -> None:
        self.resetting = resetting
        self.checks = 0

    def is_resetting(self) -> bool:
        self.checks += 1
        return self.resetting


class GarminSchedulePolicyTests(unittest.TestCase):
    def test_blocked_follows_the_garmin_resync_gate_like_wahoo(self) -> None:
        gate = ProviderResyncGate("Garmin")
        policy = GarminSchedulePolicy(cast(Any, _Garmin()), 7, gate)

        self.assertFalse(policy.blocked())
        gate.begin_reset()
        self.assertTrue(policy.blocked())
        gate.end_reset()
        self.assertFalse(policy.blocked())

    def test_a_policy_not_due_at_start_queues_no_start_refresh(self) -> None:
        class StartupGated(_FakePolicy):
            due = False

            def startup_due(self) -> bool:
                return self.due

        queue = _ScheduleQueue()
        policy = StartupGated()
        for due, queued in ((False, 0), (True, 1)):
            policy.due = due
            _startup({GARMIN_ID: policy}, queue).schedule()
            self.assertEqual(queue.refresh_providers().count(GARMIN_ID), queued)

        # A check that fails never stops the start: the refresh is queued as before.
        class Failing(_FakePolicy):
            def startup_due(self) -> bool:
                raise RuntimeError("synthetic")

        queue = _ScheduleQueue()
        _startup({GARMIN_ID: Failing()}, queue).schedule()
        self.assertEqual(queue.refresh_providers().count(GARMIN_ID), 1)

    def test_during_a_refresh_only_an_active_change_check_reads_the_day(self) -> None:
        # #4507: without a Personal API key there is no light read to keep.
        for active in (True, False):
            check = Mock(active=Mock(return_value=active))
            GarminSchedulePolicy(
                cast(Any, _Garmin()), 7, change_check=check
            ).during_refresh()
            self.assertEqual(int(active), check.during_refresh.call_count)
        GarminSchedulePolicy(cast(Any, _Garmin()), 7).during_refresh()

    def test_configured_reads_live_service_and_is_never_blocked(self) -> None:
        garmin = _Garmin(configured=False)
        policy = GarminSchedulePolicy(cast(Any, garmin), 7)
        self.assertFalse(policy.configured())
        garmin.is_configured = True
        self.assertTrue(policy.configured())
        self.assertFalse(policy.blocked())

    def test_payload_without_end_date(self) -> None:
        garmin = _Garmin()
        policy = GarminSchedulePolicy(cast(Any, garmin), 7)
        self.assertEqual(
            policy.refresh_payload("daily", "auto"), {"days": 9, "reason": "auto"}
        )
        self.assertEqual(garmin.window_requests, [7])

    def test_payload_with_end_date_in_iso_format(self) -> None:
        garmin = _Garmin(end_date=date(2025, 5, 29))
        policy = GarminSchedulePolicy(cast(Any, garmin), 7)
        self.assertEqual(
            policy.refresh_payload("startup", "startup"),
            {"days": 9, "reason": "startup", "end_date": "2025-05-29"},
        )


class _ScheduleQueue:
    """Records enqueued jobs; no provider is active."""

    def __init__(self) -> None:
        self.enqueued: list[dict[str, Any]] = []

    def active(self, provider: str, job_type: str = "refresh") -> bool:
        return False

    def enqueue(
        self,
        provider: str,
        job_type: str,
        payload: dict[str, Any],
        *,
        requested_by: str,
    ) -> None:
        self.enqueued.append(
            {
                "provider": provider,
                "job_type": job_type,
                "payload": dict(payload),
                "requested_by": requested_by,
            }
        )

    def refresh_providers(self) -> list[str]:
        return [
            str(job["provider"])
            for job in self.enqueued
            if job["job_type"] == "refresh"
        ]

    def refresh_payload(self, provider: str) -> dict[str, Any]:
        return next(
            job["payload"]
            for job in self.enqueued
            if job["provider"] == provider and job["job_type"] == "refresh"
        )


class _ScheduleMarkers:
    def __init__(self) -> None:
        self.checked: list[str] = []

    def is_due(self, provider: str) -> bool:
        self.checked.append(provider)
        return True


class _ScheduleGate:
    @contextmanager
    def operation(self) -> Iterator[None]:
        yield


def _startup(policies: dict[str, Any], queue: _ScheduleQueue) -> StartupSyncScheduler:
    return StartupSyncScheduler(
        cast(Any, queue),
        cast(Any, _SyncState()),
        config=StartupSyncSchedulerConfig(
            sync_chunk_days=30,
            sync_earliest_date=date(2020, 1, 1),
        ),
        schedule_policies=policies,
    )


if __name__ == "__main__":
    unittest.main()
