"""The executor and scheduler builders read the live owners (#2101)."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import ANY, MagicMock, Mock, patch

from backend.canonical.vocabulary import GARMIN_ID
from backend.sync import execution_wiring, scheduler, scheduler_wiring
from backend.sync.garmin_service import GARMIN_AUTOMATIC_SYNC_DAYS
from backend.sync.gates import ProviderResyncGate
from backend.sync.wiring import SyncWindow

WINDOW = SyncWindow({GARMIN_ID: 84}, -1, 90, date(2020, 1, 1))


class SyncJobExecutionBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = Mock(name="context")
        self.services = execution_wiring.build_sync_job_execution(
            self.ctx, window=WINDOW
        )

    def test_building_resolves_no_owner(self) -> None:
        ctx = self.ctx
        ctx.garmin.sync_service.assert_not_called()
        ctx.sync_job_queue.outcome_service.assert_not_called()
        for owner in (ctx.garmin, ctx.wahoo, ctx.sync_persistence, ctx.sync_job_queue):
            self.assertEqual([], owner.method_calls)

    def test_the_historical_owner_reads_the_window_clock_and_state(self) -> None:
        ctx = self.ctx
        with patch.object(
            execution_wiring.sync_executor, "HistoricalSyncJobOwner"
        ) as owner:
            self.services.executor()

        owner.assert_called_with(
            sync_state_repository=ctx.sync_persistence.state_repository.return_value,
            queue_service=ctx.sync_job_queue.service.return_value,
            local_now=ctx.clock.now,
            sync_period_defaults=WINDOW.sync_period_defaults,
            all_sync_days=-1,
            sync_chunk_days=90,
            sync_earliest_date=date(2020, 1, 1),
        )

    def test_the_garmin_owner_is_rebuilt_for_each_job(self) -> None:
        ctx = self.ctx
        with patch.object(execution_wiring.sync_executor, "SyncJobExecutor") as made:
            self.services.executor()
        owners = made.call_args.kwargs["job_owners"]
        # #4866: Garmin is the only sync provider.
        self.assertEqual({GARMIN_ID}, set(owners))

        with patch.object(execution_wiring.sync_executor, "GarminSyncJobOwner") as g:
            adapters = [owners[GARMIN_ID]._build() for _ in range(2)]

        self.assertEqual(2, ctx.garmin.sync_service.call_count)
        self.assertEqual(2, ctx.garmin.body_push_service.call_count)
        # A finished Garmin refresh also retries a pending Wahoo weight (#3559).
        self.assertIs(
            adapters[0]._weight_push, ctx.wahoo.weight_push_service.return_value
        )
        g.assert_called_with(
            historical_sync=ANY,
            garmin_sync_service=ctx.garmin.sync_service.return_value,
            garmin_fixture_loader=ctx.garmin.fixture_loader.return_value,
            all_sync_days=-1,
            wellness_history_service=ctx.garmin.wellness_history_service.return_value,
        )


class SyncSchedulerBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = Mock(name="context")
        self.retry_held = Mock(name="retry held")
        self.retry_due = Mock(name="retry due")
        self.sleep = Mock(name="sleep")
        self.gate = ProviderResyncGate("Garmin")
        self.services = scheduler_wiring.build_sync_schedulers(
            self.ctx,
            window=WINDOW,
            garmin_resync_gate=self.gate,
            retry_held=self.retry_held,
            retry_due=self.retry_due,
            sleep=self.sleep,
        )

    def test_building_resolves_no_owner(self) -> None:
        ctx = self.ctx
        ctx.config.assert_not_called()
        ctx.garmin.sync_service.assert_not_called()
        ctx.garmin.change_check.assert_not_called()
        ctx.sync_job_queue.service.assert_not_called()

    def test_policies_are_built_fresh_with_the_provider_options(self) -> None:
        ctx = self.ctx
        with (
            patch.object(scheduler_wiring, "build_schedule_policies") as build,
            patch.object(scheduler_wiring.scheduler, "StartupSyncScheduler") as startup,
        ):
            self.assertIs(self.services.startup_scheduler(), startup.return_value)
            self.services.startup_scheduler()

        self.assertEqual(2, build.call_count)
        build.assert_called_with(
            garmin=ctx.garmin.sync_service.return_value,
            garmin_automatic_sync_days=GARMIN_AUTOMATIC_SYNC_DAYS,
            garmin_resync_gate=self.gate,
            garmin_change_check=ctx.garmin.change_check.return_value,
        )
        startup.assert_called_with(
            ctx.sync_job_queue.service.return_value,
            ctx.sync_persistence.state_repository.return_value,
            config=scheduler.StartupSyncSchedulerConfig(
                sync_chunk_days=90, sync_earliest_date=date(2020, 1, 1)
            ),
            schedule_policies=build.return_value,
        )

    def test_the_daily_scheduler_carries_the_hold_marker_and_resumer(self) -> None:
        ctx = self.ctx
        with (
            patch.object(scheduler_wiring, "build_schedule_policies") as build,
            patch.object(scheduler_wiring.scheduler, "DailySyncScheduler") as daily,
            patch.object(scheduler_wiring, "BackfillChainResumer") as resumer,
        ):
            self.assertIs(self.services.daily_scheduler(), daily.return_value)

        daily.assert_called_once_with(
            ctx.sync_job_queue.service.return_value,
            ctx.sync_persistence.daily_markers.return_value,
            ctx.maintenance,
            config=scheduler.DailySyncSchedulerConfig(
                auto_update_label=scheduler.AUTO_UPDATE_LABEL
            ),
            schedule_policies=build.return_value,
            retry_held=self.retry_held,
            retry_due=self.retry_due,
            backfill_resumer=resumer.return_value.resume,
        )

    def test_the_backfill_resumer_gets_the_window_and_fresh_policies(self) -> None:
        ctx = self.ctx
        with (
            patch.object(scheduler_wiring, "build_schedule_policies") as build,
            patch.object(scheduler_wiring, "BackfillChainResumer") as resumer,
        ):
            self.assertIs(self.services.backfill_resumer(), resumer.return_value)

        resumer.assert_called_once_with(
            ctx.sync_job_queue.service.return_value,
            ctx.sync_persistence.state_repository.return_value,
            build.return_value,
            chunk_days=90,
            earliest_date=date(2020, 1, 1),
        )

    def test_the_loop_takes_the_sleep_and_the_logger(self) -> None:
        ctx = self.ctx
        with (
            patch.object(scheduler_wiring.scheduler, "DailySyncLoop") as loop,
            patch.object(scheduler_wiring.scheduler, "DailySyncScheduler"),
        ):
            self.assertIs(self.services.daily_loop(), loop.return_value)

        kwargs = loop.call_args.kwargs
        self.assertIs(kwargs["sleep"], self.sleep)
        self.assertIs(kwargs["logger"], ctx.logger)

    def test_the_wal_checkpoint_runs_as_background_work_under_the_gate(self) -> None:
        ctx = self.ctx
        ctx.maintenance = MagicMock(name="maintenance gate")
        with (
            patch.object(scheduler_wiring.scheduler, "DailySyncLoop") as loop,
            patch.object(scheduler_wiring.scheduler, "DailySyncScheduler"),
            patch.object(scheduler_wiring, "background_writer") as writer,
        ):
            self.services.daily_loop()
            loop.call_args.kwargs["wal_checkpoint"]()

        ctx.maintenance.operation.assert_called_once_with()
        writer.assert_called_once_with()
        ctx.database.return_value.checkpoint_wal.assert_called_once_with()

    def test_housekeeping_backs_up_prunes_and_pushes(self) -> None:
        ctx = self.ctx
        ctx.maintenance = MagicMock(name="maintenance gate")
        calls = []
        ctx.sync_job_queue.service.return_value.prune_finished.side_effect = lambda: (
            calls.append("prune")
        )
        ctx.backup.run_nightly.side_effect = lambda: calls.append("nightly backup")
        ctx.push_checks.check.side_effect = lambda: calls.append("push")
        retry = ctx.wahoo.weight_push_service.return_value.retry_pending
        retry.side_effect = lambda: calls.append("wahoo weight")
        intervals = ctx.nutrition.intervals_push.return_value.retry_pending
        intervals.side_effect = lambda: calls.append("intervals nutrition")
        with (
            patch.object(scheduler_wiring.scheduler, "DailySyncLoop") as loop,
            patch.object(scheduler_wiring.scheduler, "DailySyncScheduler"),
            patch.object(scheduler_wiring, "background_writer") as writer,
        ):
            self.services.daily_loop()
            loop.call_args.kwargs["housekeeping"]()

        # The nightly backup (#3760) runs first behind the gate, without the
        # writer; the push checks (#3914) are background writes that take the
        # gate themselves. A pending Wahoo weight waits for the next Garmin
        # refresh, never for the 5-minute housekeeping (#3559, #4866). The
        # Intervals.icu nutrition totals retry last, under their own gate (#4867).
        self.assertEqual(
            ["nightly backup", "prune", "push", "intervals nutrition"], calls
        )
        self.assertEqual(ctx.maintenance.operation.call_count, 2)
        self.assertEqual(writer.call_count, 1)


if __name__ == "__main__":
    unittest.main()
