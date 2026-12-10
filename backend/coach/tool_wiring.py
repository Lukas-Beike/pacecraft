"""Build the Coach command, dispatch and tool-round services (#2102).

Like the other Coach builders, every service reads the live owners from the
application context when it is built. The dispatcher is one stateless instance
per process, created on its first use.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

from backend.app.context import AppContext
from backend.coach.athlete_record_tools import CoachAthleteRecordToolService
from backend.coach.dialogue_action import CoachDialogueActionService
from backend.coach.mcp_credentials import McpCredentialStore
from backend.coach.mcp_snapshots import McpSnapshotStore
from backend.coach.mcp_undo import McpUndoService
from backend.coach.mcp_writes import (
    McpWriteLimits,
    McpWriteService,
)
from backend.coach.profile_update import CoachProfileUpdateService
from backend.coach.sync_tools import CoachSyncToolService
from backend.coach.tool_dispatch import CoachToolDispatchService
from backend.coach.tool_execution_service import CoachStructuredToolExecutionService
from backend.coach.tool_failures import CoachStructuredToolFailureService
from backend.coach.tool_preparation import CoachStructuredToolPreparationService
from backend.coach.tool_replay import CoachStructuredToolReplayService
from backend.coach.turn_undo import CoachTurnUndoService
from backend.coach.turn_write_gate import CoachWriteGateService
from backend.coach.undo_tools import CoachUndoToolService
from backend.coach.wiring import athlete_today
from backend.history.wiring import HistoryServices
from backend.sync.wiring import SyncCommandServices


@dataclass(frozen=True)
class CoachCommandToolServices:
    sync_tool_service: Callable[[], CoachSyncToolService]
    athlete_record_tool_service: Callable[[], CoachAthleteRecordToolService]
    profile_update_service: Callable[[], CoachProfileUpdateService]


@dataclass(frozen=True)
class CoachToolDispatchServices:
    service: Callable[[], CoachToolDispatchService]


@dataclass(frozen=True)
class CoachToolRoundServices:
    mcp_writes: Callable[[], McpWriteService]


def build_coach_command_tools(
    ctx: AppContext, *, sync_commands: SyncCommandServices
) -> CoachCommandToolServices:
    """Fresh sync and athlete mutation tool services per call."""

    def sync_tool_service() -> CoachSyncToolService:
        return CoachSyncToolService(
            ctx.sync_job_queue.service(),
            sync_commands.provider_refresh(),
            full_resync=ctx.provider_resync.full_resync_service(),
            operation_id=ctx.ids,
        )

    def body_entries(kind: str) -> Any:
        """Körper's entry service, with the dialogs' writes once the Coach
        turn commits: Garmin Connect (#3403) and, for a weight, Wahoo (#3559)."""

        def changed(day: date) -> str:
            def push() -> None:
                if kind == "weight":
                    ctx.wahoo.weight_push_service().start()
                ctx.garmin.body_push_service().push(day)

            ctx.database().after_commit(push)
            return "scheduled"

        if kind == "weight":
            return ctx.athlete.weight_entries(changed)
        if kind == "skinfolds":
            # The skinfold dialog's Garmin write, as for body fat (#3959).
            return ctx.athlete.skinfolds(changed)
        return ctx.athlete.body_fat_entries(changed)

    def athlete_record_tool_service() -> CoachAthleteRecordToolService:
        nutrition = ctx.nutrition
        return CoachAthleteRecordToolService(
            nutrition.diary_service(),
            nutrition.meal_library_service(),
            body_entries=body_entries,
            nutrition_services=nutrition,
        )

    def profile_update_service() -> CoachProfileUpdateService:
        return CoachProfileUpdateService(ctx.athlete.profile(), ctx.database())

    return CoachCommandToolServices(
        sync_tool_service, athlete_record_tool_service, profile_update_service
    )


def build_coach_tool_dispatch(
    ctx: AppContext, *, history: HistoryServices
) -> CoachToolDispatchServices:
    """One stateless dispatcher; its factories keep manager-bound services fresh."""

    @cache
    def service() -> CoachToolDispatchService:
        return CoachToolDispatchService(
            ctx.coach_read_tools.read_service,
            ctx.coach_command_tools.profile_update_service,
            ctx.coach_command_tools.athlete_record_tool_service,
            ctx.coach_command_tools.sync_tool_service,
            CoachUndoToolService(
                history.undo_service,
                mcp_undo=lambda: McpUndoService(
                    ctx.database,
                    history.undo_service,
                    lambda: CoachTurnUndoService(
                        ctx.database,
                        history.undo_service,
                        snapshots=McpSnapshotStore(
                            ctx.key_values,
                            lambda db, days: ctx.nutrition.intervals_push().changed(
                                db, days
                            ),
                        ),
                    ),
                    McpSnapshotStore(ctx.key_values),
                ),
            ),
        )

    return CoachToolDispatchServices(service)


def build_coach_tool_rounds(
    ctx: AppContext,
    *,
    root: Path,
    read_only_tools: Collection[str],
) -> CoachToolRoundServices:
    """Fresh structured tool rounds; the round limits are read on each call."""
    read_only = frozenset(read_only_tools)

    def execution_service() -> CoachStructuredToolExecutionService:
        return CoachStructuredToolExecutionService(
            ctx.database(),
            ctx.coach_tool_dispatch.service(),
            ctx.profile_mutation_coordinator,
        )

    def failure_service() -> CoachStructuredToolFailureService:
        return CoachStructuredToolFailureService(
            root,
            ctx.logger,
            frozenset(tool["name"] for tool in ctx.coach_dialogue_tools),
        )

    def replay_service() -> CoachStructuredToolReplayService:
        return CoachStructuredToolReplayService(read_only)

    def preparation_service() -> CoachStructuredToolPreparationService:
        return CoachStructuredToolPreparationService(
            CoachDialogueActionService(ctx.database()), read_only
        )

    def write_gate_service() -> CoachWriteGateService:
        return CoachWriteGateService(read_only, ctx.logger)

    limits_state = McpWriteLimits(
        McpCredentialStore(
            ctx.database, ctx.key_values, lambda: ctx.config().app_password
        ).authority_of,
        notify=lambda notification: ctx.push.notify(notification),
        cancel_queued=lambda jobs: ctx.sync_job_queue.service().cancel_queued(jobs),
    )

    def mcp_writes() -> McpWriteService:
        return McpWriteService(
            ctx.database,
            ctx.key_values,
            lambda: ctx.coach_dialogue_tools,
            preparation_service(),
            replay_service(),
            execution_service(),
            failure_service(),
            write_gate_service(),
            ctx.profile_mutation_coordinator,
            lambda: athlete_today(ctx)().isoformat(),
            limits_state,
        )

    return CoachToolRoundServices(mcp_writes)
