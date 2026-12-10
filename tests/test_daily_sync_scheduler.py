"""Isolated daily scheduler decision and gate regressions."""

from __future__ import annotations

import unittest
from contextlib import contextmanager
from datetime import date
from unittest.mock import Mock

from backend.errors import AppError
from backend.runtime.maintenance import MaintenanceGate
from backend.sync.schedule_policies import build_schedule_policies
from backend.sync.scheduler import (
    DailySyncLoop,
    DailySyncScheduler,
    DailySyncSchedulerConfig,
)


class _Queue:
    def __init__(self, active: set[str] | None = None):
        self.active_providers = active or set()
        self.jobs = []

    def active(self, provider: str) -> bool:
        return provider in self.active_providers

    def enqueue(self, provider, job_type, payload, *, requested_by):
        self.jobs.append((provider, job_type, payload, requested_by))


class _Markers:
    def __init__(self, due: dict[str, bool] | None = None):
        self.due = due or {"garmin": True}
        self.checked = []

    def is_due(self, provider: str) -> bool:
        self.checked.append(provider)
        return self.due.get(provider, False)


class _Garmin:
    def __init__(self, configured: bool = True):
        self.is_configured = configured

    def configured(self) -> bool:
        return self.is_configured

    def details_retry_due(self) -> bool:
        return False

    def daily_metrics_retry_due(self) -> bool:
        return False

    def sdk_read_overdue(self) -> bool:
        return False

    def automatic_sync_days(self, minimum_days):
        return getattr(self, "refresh_days", minimum_days)

    def automatic_sync_window(self, minimum_days):
        return (
            getattr(self, "refresh_days", minimum_days),
            getattr(self, "refresh_end_date", None),
        )


class _Database:
    @contextmanager
    def unit_of_work(self):
        yield object()


class _KeyValues:
    def __init__(self, sync_running: str | None = None):
        self.sync_running = sync_running

    def get(self, _db, key: str) -> str | None:
        return self.sync_running if key == "sync_running" else None


class _SyncState:
    def __init__(self, period: int = 14):
        self.period = period

    def sync_period(self, _provider, _defaults, _all_days) -> int:
        return self.period


class DailySyncSchedulerTests(unittest.TestCase):
    def test_due_refresh_uses_source_specific_catchup_window(self):
        garmin = _Garmin()
        garmin.refresh_days = 8
        scheduler = self.make_scheduler(garmin=garmin)
        scheduler.schedule()
        job = next(job for job in self.queue.jobs if job[0] == "garmin")
        self.assertEqual(job[2]["days"], 8)

    def test_due_refresh_queues_capped_contiguous_garmin_window(self):
        garmin = _Garmin()
        garmin.refresh_days = 90
        garmin.refresh_end_date = date(2025, 5, 29)
        scheduler = self.make_scheduler(garmin=garmin)
        scheduler.schedule()
        job = next(job for job in self.queue.jobs if job[0] == "garmin")
        self.assertEqual(job[2]["days"], 90)
        self.assertEqual(job[2]["end_date"], "2025-05-29")

    def make_scheduler(
        self,
        *,
        queue=None,
        markers=None,
        garmin=None,
        sync_running=None,
        reset_gate=None,
        maintenance_gate=None,
    ):
        self.queue = queue or _Queue()
        self.markers = markers or _Markers()
        return DailySyncScheduler(
            self.queue,
            self.markers,
            maintenance_gate or MaintenanceGate(),
            config=DailySyncSchedulerConfig(
                auto_update_label="automatic refresh",
            ),
            schedule_policies=build_schedule_policies(
                garmin=garmin or _Garmin(),
                garmin_automatic_sync_days=2,
            ),
        )

    def test_enqueues_the_due_garmin_refresh_with_its_payload(self):
        scheduler = self.make_scheduler()

        scheduler.schedule()

        self.assertEqual(
            self.queue.jobs,
            [
                (
                    "garmin",
                    "refresh",
                    {"days": 2, "reason": "automatic refresh"},
                    "scheduler",
                ),
            ],
        )

    def test_skips_an_unconfigured_garmin_before_marker_checks(self):
        scheduler = self.make_scheduler(garmin=_Garmin(False))

        scheduler.schedule()

        self.assertEqual(self.queue.jobs, [])
        self.assertEqual(self.markers.checked, [])

    def test_skips_an_active_job_and_a_not_due_marker(self):
        queue = _Queue({"garmin"})
        markers = _Markers({"garmin": True})
        scheduler = self.make_scheduler(queue=queue, markers=markers)

        scheduler.schedule()

        self.assertEqual(self.queue.jobs, [])
        # An active job skips the provider before its due check (#2303).
        self.assertEqual(markers.checked, [])

        scheduler = self.make_scheduler(markers=_Markers({"garmin": False}))
        scheduler.schedule()
        self.assertEqual(self.queue.jobs, [])
        self.assertEqual(self.markers.checked, ["garmin"])

    def test_a_held_provider_gets_no_refresh_until_its_retry_is_due(self):
        held = {"garmin"}
        queue = _Queue()
        markers = _Markers()
        scheduler = DailySyncScheduler(
            queue,
            markers,
            MaintenanceGate(),
            config=DailySyncSchedulerConfig(
                auto_update_label="automatic refresh",
            ),
            schedule_policies=build_schedule_policies(
                garmin=_Garmin(), garmin_automatic_sync_days=2
            ),
            retry_held=lambda provider: provider in held,
        )

        scheduler.schedule()
        self.assertEqual([], queue.jobs)
        # A held provider's due check (the Garmin change check) never runs.
        self.assertNotIn("garmin", markers.checked)

        held.clear()
        scheduler.schedule()
        self.assertIn("garmin", [job[0] for job in queue.jobs])

    def test_a_policy_with_its_own_due_check_replaces_the_hourly_marker(self):
        class ChangeChecked:
            def __init__(self, due):
                self.due = due
                self.asked = 0

            def configured(self):
                return True

            def blocked(self):
                return False

            def refresh_due(self, marker_due):
                self.asked += 1
                return self.due

            def during_refresh(self):
                self.during = getattr(self, "during", 0) + 1

            def refresh_payload(self, _trigger, reason):
                return {"reason": reason}

        # #4507: while its refresh is active the policy keeps its light read,
        # asks no change and queues nothing.
        policy = ChangeChecked(True)
        queue = _Queue({"garmin"})
        DailySyncScheduler(
            queue,
            _Markers(),
            MaintenanceGate(),
            config=DailySyncSchedulerConfig(auto_update_label="automatic refresh"),
            schedule_policies={"garmin": policy},
        ).schedule()
        self.assertEqual((1, 0, []), (policy.during, policy.asked, queue.jobs))

        for due in (True, False):
            with self.subTest(due=due):
                policy = ChangeChecked(due)
                queue = _Queue()
                markers = _Markers({"garmin": not due})
                DailySyncScheduler(
                    queue,
                    markers,
                    MaintenanceGate(),
                    config=DailySyncSchedulerConfig(
                        auto_update_label="automatic refresh",
                    ),
                    schedule_policies={"garmin": policy},
                ).schedule()
                self.assertEqual(1, policy.asked)
                self.assertEqual([], markers.checked)
                self.assertEqual(due, bool(queue.jobs))

    def test_a_rate_limited_run_whose_wait_is_over_is_queued_without_the_due_check(
        self,
    ):
        # #4766: the Garmin change check decides only when nothing was announced.
        class ChangeChecked:
            asked = 0

            def configured(self):
                return True

            def blocked(self):
                return False

            def refresh_due(self, marker_due):
                self.asked += 1
                return False

            def refresh_payload(self, _trigger, reason):
                return {"reason": reason}

        for wait_over, held in ((True, False), (True, True), (False, False)):
            with self.subTest(wait_over=wait_over, held=held):
                policy = ChangeChecked()
                queue = _Queue()
                DailySyncScheduler(
                    queue,
                    _Markers(),
                    MaintenanceGate(),
                    config=DailySyncSchedulerConfig(
                        auto_update_label="automatic refresh",
                    ),
                    schedule_policies={"garmin": policy},
                    retry_held=lambda _provider, held=held: held,
                    retry_due=lambda _provider, wait_over=wait_over: wait_over,
                ).schedule()
                self.assertEqual(wait_over and not held, bool(queue.jobs))
                self.assertEqual(
                    policy.asked, 0 if wait_over and not held else int(not held)
                )

    def test_a_failing_due_check_is_logged_without_detail_and_the_loop_goes_on(
        self,
    ):
        class Failing(_Markers):
            def is_due(self, provider):
                raise RuntimeError("private provider detail")

        class Stop:
            count = 0

            def wait(self, _timeout):
                self.count += 1
                return self.count == 3

        scheduler = self.make_scheduler(markers=Failing())

        with self.assertLogs("intervals_coach", level="ERROR") as logged:
            DailySyncLoop(
                scheduler,
                sleep=lambda _seconds: None,
                logger=Mock(),
                stop_event=Stop(),
            ).run()

        self.assertEqual(self.queue.jobs, [])
        self.assertEqual(len(logged.records), 2)
        record = logged.records[0]
        self.assertEqual(record.event, "daily_sync_provider_failed")
        self.assertEqual(record.context["error_class"], "RuntimeError")
        self.assertNotIn("private provider detail", logged.output[0])

    def test_a_maintenance_refusal_still_stops_the_scheduling_pass(self):
        class Maintenance(_Queue):
            def enqueue(self, *args, **kwargs):
                raise AppError(503, "Wartung", reason="maintenance")

        scheduler = self.make_scheduler(queue=Maintenance())

        with self.assertRaises(AppError):
            scheduler.schedule()

    def test_housekeeping_failure_never_skips_the_scheduling(self):
        class Stop:
            count = 0

            def wait(self, _timeout):
                self.count += 1
                return self.count == 2

        scheduler = Mock()
        logger = Mock()
        DailySyncLoop(
            scheduler,
            sleep=lambda _seconds: None,
            logger=logger,
            stop_event=Stop(),
            housekeeping=Mock(side_effect=RuntimeError("private detail")),
        ).run()

        scheduler.schedule.assert_called_once_with()
        self.assertEqual(
            logger.error.call_args.kwargs["extra"]["event"], "sync_housekeeping_failed"
        )
        self.assertNotIn("private detail", repr(logger.error.call_args))

    def test_maintenance_gate_prevents_scheduling(self):
        gate = MaintenanceGate()
        scheduler = self.make_scheduler(maintenance_gate=gate)

        with gate.restore(), self.assertRaises(AppError) as raised:
            scheduler.schedule()

        self.assertEqual(raised.exception.reason, "maintenance")
        self.assertEqual(self.queue.jobs, [])

    def test_daily_loop_recovers_after_unexpected_schedule_error(self):
        class Iterations:
            count = 0

            def wait(self, _timeout):
                self.count += 1
                return self.count == 3

        class Scheduler:
            calls = 0

            def schedule(self):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("private detail")

        scheduler = Scheduler()
        logger = Mock()
        DailySyncLoop(
            scheduler,
            sleep=lambda _seconds: None,
            logger=logger,
            stop_event=Iterations(),
        ).run()

        self.assertEqual(scheduler.calls, 2)
        self.assertEqual(
            logger.error.call_args.kwargs["extra"]["context"]["error_class"],
            "RuntimeError",
        )
        self.assertNotIn("private detail", repr(logger.error.call_args))


if __name__ == "__main__":
    unittest.main()
