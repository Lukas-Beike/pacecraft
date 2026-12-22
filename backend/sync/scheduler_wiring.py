"""Build the daily and startup synchronization schedulers (#2101).

The schedule policies are built fresh for each scheduler, so a scheduler sees the
configuration and the provider owners of the moment it was built.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from backend.app.context import AppContext
from backend.db.manager import background_writer
from backend.errors import AppError
from backend.sync import scheduler
from backend.sync.backfill_resume import BackfillChainResumer
from backend.sync.garmin_service import GARMIN_AUTOMATIC_SYNC_DAYS, GarminSyncService
from backend.sync.gates import ProviderResyncGate
from backend.sync.schedule_policies import (
    ProviderSchedulePolicy,
    build_schedule_policies,
)
from backend.sync.wiring import SyncWindow


@dataclass(frozen=True)
class SyncSchedulerServices:
    daily_scheduler: Callable[[], scheduler.DailySyncScheduler]
    backfill_resumer: Callable[[], BackfillChainResumer]
    startup_scheduler: Callable[[], scheduler.StartupSyncScheduler]
    daily_loop: Callable[[], scheduler.DailySyncLoop]


def build_sync_schedulers(
    ctx: AppContext,
    *,
    window: SyncWindow,
    garmin_resync_gate: ProviderResyncGate,
    retry_held: Callable[[str], bool],
    retry_due: Callable[[str], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> SyncSchedulerServices:
    """Schedulers over the live provider owners.

    The composition root passes the shared history window, the Garmin resync
    gate, the check that holds a provider's next automatic attempt after a
    failed refresh, and the loop's sleep.
    """

    def schedule_policies(
        garmin: GarminSyncService,
    ) -> Mapping[str, ProviderSchedulePolicy]:
        """Build the provider policies from the snapshot taken by the caller."""
        return build_schedule_policies(
            garmin=garmin,
            garmin_automatic_sync_days=GARMIN_AUTOMATIC_SYNC_DAYS,
            garmin_resync_gate=garmin_resync_gate,
            garmin_change_check=ctx.garmin.change_check(),
        )

    def backfill_resumer() -> BackfillChainResumer:
        """The resumer of stopped backfill chains for the current providers."""
        return BackfillChainResumer(
            ctx.sync_job_queue.service(),
            ctx.sync_persistence.state_repository(),
            schedule_policies(ctx.garmin.sync_service()),
            chunk_days=window.sync_chunk_days,
            earliest_date=window.sync_earliest_date,
        )

    def daily_scheduler() -> scheduler.DailySyncScheduler:
        """A daily schedule using the current provider configuration."""
        return scheduler.DailySyncScheduler(
            ctx.sync_job_queue.service(),
            ctx.sync_persistence.daily_markers(),
            ctx.maintenance,
            config=scheduler.DailySyncSchedulerConfig(
                auto_update_label=scheduler.AUTO_UPDATE_LABEL,
            ),
            schedule_policies=schedule_policies(ctx.garmin.sync_service()),
            retry_held=retry_held,
            retry_due=retry_due,
            backfill_resumer=backfill_resumer().resume,
        )

    def startup_scheduler() -> scheduler.StartupSyncScheduler:
        """A startup schedule using the current provider configuration."""
        return scheduler.StartupSyncScheduler(
            ctx.sync_job_queue.service(),
            ctx.sync_persistence.state_repository(),
            config=scheduler.StartupSyncSchedulerConfig(
                sync_chunk_days=window.sync_chunk_days,
                sync_earliest_date=window.sync_earliest_date,
            ),
            schedule_policies=schedule_policies(ctx.garmin.sync_service()),
        )

    def checkpoint_wal() -> None:
        """Truncate the WAL as deferrable work behind foreground writers."""
        with ctx.maintenance.operation(), background_writer():
            ctx.database().checkpoint_wal()

    def housekeeping() -> None:
        """Write the nightly backup when it is due (#3760), first so a failing
        later step never skips it; then prune finished jobs and send the new
        push notifications (#3914)."""
        if ctx.backup is not None:
            with ctx.maintenance.operation():
                ctx.backup.run_nightly()
        ctx.sync_job_queue.service().prune_finished()
        if ctx.push_checks is not None:
            # The checks take the maintenance gate themselves, around their
            # database steps only, never around a push service call.
            with background_writer():
                ctx.push_checks.check()
        # The Intervals.icu nutrition totals (#4867): retry pending days and keep
        # the freshness mark; a restore in progress skips this tick.
        try:
            with ctx.maintenance.operation():
                ctx.nutrition.intervals_push().retry_pending()
                # The Garmin mirror's failed Intervals.icu writes (#5132).
                ctx.garmin.intervals_mirror().retry_pending()
                # Draft meals of past days expire (athlete, #4932).
                ctx.nutrition.diary_service().expire_drafts()
        except AppError as exc:
            if exc.reason != "maintenance":
                raise

    def daily_loop() -> scheduler.DailySyncLoop:
        """The unstarted periodic loop and its stop event."""
        return scheduler.DailySyncLoop(
            daily_scheduler(),
            sleep=sleep,
            logger=ctx.logger,
            stop_event=threading.Event(),
            housekeeping=housekeeping,
            wal_checkpoint=checkpoint_wal,
        )

    return SyncSchedulerServices(
        daily_scheduler, backfill_resumer, startup_scheduler, daily_loop
    )
