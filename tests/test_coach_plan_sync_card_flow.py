"""Sync from tool call to queued provider job.

Real services run on a temporary SQLite database: dialogue classification, tool
preparation, plan selection, planning authority and the job queue. A retry by
job, the full MCP credential's sync bounds and every provider refresh target are
driven through that chain. No network, no real ``.env``.
"""

from __future__ import annotations

import hashlib
import json
import threading
import unittest
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from unittest import mock

from support import temp_database

from backend.coach.dialogue_action import CoachDialogueActionService
from backend.coach.proposal_creation import CoachProposalCreationService
from backend.coach.sync_tools import CoachSyncToolService
from backend.coach.tool_execution_service import CoachStructuredToolExecutionService
from backend.coach.tool_preparation import CoachStructuredToolPreparationService
from backend.db import DatabaseManager, row_factory
from backend.db.repositories import KeyValueRepository
from backend.db.schema import initialize_schema
from backend.errors import AppError
from backend.planning import planned_units
from backend.runtime.events import StateEventBuffer
from backend.runtime.maintenance import MaintenanceGate
from backend.sync.authority import PlanningAuthorityService
from backend.sync.commands import ProviderRefreshCommandService
from backend.sync.conflict_commands import SyncConflictCommandService
from backend.sync.daily import DailySyncMarkerService
from backend.sync.jobs import SyncJobStore
from backend.sync.plan_commands import PlanPushCommandService
from backend.sync.plan_selection import StructuredPlanSyncService
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
from backend.sync.queue import SyncJobQueueService

NOW = datetime(2026, 11, 9, 8, 0, tzinfo=UTC)
SESSION = "owner-session"
CONVERSATION = "conversation-1"
TURN = "turn-1"
# The week of the athlete's report: three strength sessions, three runs, one ride.
WEEK = [
    ("00000000-0000-4000-8000-000000000001", "2026-11-09", "WeightTraining"),
    ("00000000-0000-4000-8000-000000000002", "2026-11-10", "Run"),
    ("00000000-0000-4000-8000-000000000003", "2026-11-11", "WeightTraining"),
    ("00000000-0000-4000-8000-000000000004", "2026-11-12", "Run"),
    ("00000000-0000-4000-8000-000000000005", "2026-11-13", "VirtualRide"),
    ("00000000-0000-4000-8000-000000000006", "2026-11-14", "WeightTraining"),
    ("00000000-0000-4000-8000-000000000007", "2026-11-15", "Run"),
]
OTHER_UNIT = "00000000-0000-4000-8000-0000000000ff"


def _payload(name: str, day: str, sport: str) -> str:
    return json.dumps({"name": name, "date": day, "type": sport}, sort_keys=True)


RACE = "race-1"
STRENGTH_IDS = [WEEK[0][0], WEEK[2][0], WEEK[5][0]]
SELECTED = "selected"


@dataclass(frozen=True)
class CardFlow:
    """The real Coach services of one card chain over one temporary database."""

    database: DatabaseManager
    sync_tools: CoachSyncToolService
    creation: CoachProposalCreationService
    preparation: CoachStructuredToolPreparationService
    inline_refreshes: dict[str, Any]
    queue: SyncJobQueueService
    tools: CoachStructuredToolExecutionService


def wire_card_flow(case: unittest.TestCase) -> CardFlow:
    """Build the real Coach card chain on a temporary database for one case."""
    database = temp_database(case, "coach.sqlite", row_factory=row_factory)
    # A refresh the descriptor makes the Coach wait for runs inline, not queued.
    inline_refreshes = {
        descriptor.provider_id: mock.Mock(
            refresh=mock.Mock(return_value={"ok": True, "status": "completed"})
        )
        for descriptor in DEFAULT_PROVIDER_REGISTRY.all()
        if descriptor.coach_waits_for_completion
    }
    with database.unit_of_work() as db:
        initialize_schema(db)
        for local_id, day, sport in (*WEEK, (OTHER_UNIT, "2026-11-20", "Run")):
            db.execute(
                "INSERT INTO planned_units (local_id, payload, sync_dirty, sync_state, "
                "revision, tombstone, created_at, updated_at) "
                "VALUES (?, ?, 1, 'local', 1, 0, 'now', 'now')",
                (local_id, _payload(f"{sport} {day}", day, sport)),
            )
        db.execute(
            "INSERT INTO competitions (id, name, event_date, sport, priority, distance, "
            "target, course_profile, notes, created_at, updated_at) "
            "VALUES (?, 'Race', '2026-12-01', 'Run', 'A', '', '', '', '', 'now', 'now')",
            (RACE,),
        )
        db.execute(
            "INSERT INTO messages(id, role, content, client_turn_id, created_at) "
            "VALUES (1, 'user', 'Sync diese Woche', ?, 'now')",
            (TURN,),
        )
        db.execute(
            "INSERT INTO coach_commands(id, client_turn_id, conversation_id, intent, "
            "target_system, status, receipt, created_at, updated_at) "
            "VALUES ('command-1', ?, ?, '{}', 'intervals', 'complete', ?, 'now', 'now')",
            (
                TURN,
                CONVERSATION,
                json.dumps(
                    {"session_key": hashlib.sha256(SESSION.encode()).hexdigest()}
                ),
            ),
        )
    identifiers = iter(f"job-{index}" for index in range(1, 100))
    queue = SyncJobQueueService(
        SyncJobStore(database, NOW.isoformat, lambda: next(identifiers)),
        mock.Mock(spec=StateEventBuffer),
        MaintenanceGate(),
        threading.Event(),
        all_sync_days=-1,
        daily_sync_markers=DailySyncMarkerService(
            database, KeyValueRepository(NOW.isoformat), lambda: NOW
        ),
    )
    authority = PlanningAuthorityService(
        database, mock.Mock(), mock.Mock(), NOW.isoformat
    )
    plan_push = PlanPushCommandService(queue)
    sync_tools = CoachSyncToolService(
        queue,
        authority,
        SyncConflictCommandService(mock.Mock(), queue),
        StructuredPlanSyncService(database, authority, plan_push, 28),
        mock.Mock(),
        plan_push,
        ProviderRefreshCommandService(queue, inline_refreshes),
    )
    dispatcher = mock.Mock()
    dispatcher.execute.side_effect = lambda name, arguments, **kwargs: (
        sync_tools.execute(
            name,
            arguments,
            intent=kwargs["intent"],
            sync_job_ids=kwargs["sync_job_ids"],
        )
    )
    clock = [1000.0]
    creation = CoachProposalCreationService(
        database,
        now=lambda: clock[0],
        utc_now=NOW.isoformat,
        today=lambda: date(2026, 11, 9),
    )
    preparation = CoachStructuredToolPreparationService(
        CoachDialogueActionService(
            database,
            lambda: queue,
            mock.Mock(),
            lambda: date(2026, 11, 9),
        ),
        authority,
        frozenset(),
    )
    return CardFlow(
        database=database,
        sync_tools=sync_tools,
        creation=creation,
        preparation=preparation,
        inline_refreshes=inline_refreshes,
        queue=queue,
        tools=CoachStructuredToolExecutionService(
            database,
            KeyValueRepository(NOW.isoformat),
            mock.Mock(),
            mock.Mock(),
            creation,
            dispatcher,
            nullcontext(),
        ),
    )


def unit_entries(flow: CardFlow, ids: list[str]) -> list[dict[str, str]]:
    with flow.database.reader() as db:
        payloads = {
            row["local_id"]: row["payload"]
            for row in db.execute("SELECT local_id, payload FROM planned_units")
        }
    return [
        {
            "library_workout_id": local_id,
            # The content-only hash plan pushes record and check (#1916).
            "expected_payload_hash": planned_units.plan_push_payload_hash(
                payloads[local_id]
            ),
        }
        for local_id in ids
    ]


def request_for(
    target: str, scope: list[str], *, sync_scope: str | None, remote_write: bool = True
) -> dict[str, Any]:
    """The model's validated request: the athlete's message, target and scope."""
    return {
        "summary": "Auftrag des Athleten",
        "source_message_ids": [1],
        "target": target,
        "scope": scope,
        "period": {"start": "2026-11-09", "end": "2026-11-15"},
        "constraints": [],
        "remote_write": remote_write,
        "sync_scope": sync_scope,
    }


def prepared_call(
    flow: CardFlow, tool: str, arguments: dict[str, Any], request: dict[str, Any]
) -> dict[str, Any]:
    """The model's tool call after dialogue classification and tool preparation."""
    arguments = {**arguments, "_request": request}
    action = flow.preparation.prepare(
        {"name": tool, "arguments": arguments, "action": {}},
        [],
        question="",
        cancelled=False,
        context={
            "messages": [{"id": 1, "role": "user"}],
            "current_user_message_id": 1,
        },
        allow_mutations=True,
    )
    return {"tool": tool, "arguments": arguments, "action": action}


def run_in_turn(flow: CardFlow, call: dict[str, Any]) -> dict[str, Any]:
    """Run the call as the MCP write path does, after the write gate allowed it."""
    return flow.tools.execute(
        {"name": call["tool"], "arguments": call["arguments"]},
        action=call["action"],
        context={},
        conversation_id=CONVERSATION,
        client_turn_id=TURN,
        session_csrf_hash=SESSION,
        sync_job_ids=[],
        cancel_event=None,
    )


def card_count(flow: CardFlow) -> int:
    with flow.database.reader() as db:
        return int(
            db.execute("SELECT COUNT(*) AS n FROM coach_action_proposals").fetchone()[
                "n"
            ]
        )


def queued_jobs(flow: CardFlow, job_type: str | None = None) -> list[dict[str, Any]]:
    with flow.database.reader() as db:
        return [
            dict(row)
            for row in db.execute(
                "SELECT id, provider, type, status, requested_by, payload "
                "FROM sync_jobs WHERE ? IS NULL OR type=? ORDER BY created_at, id",
                (job_type, job_type),
            )
        ]


def plan_sync_request(scope: list[str]) -> dict[str, Any]:
    return request_for("intervals", scope, sync_scope=SELECTED)


def _plan_sync_call(flow: CardFlow, *tokens: str) -> dict[str, Any]:
    return prepared_call(
        flow,
        "start_intervals_plan_sync",
        {"entries": unit_entries(flow, [WEEK[1][0]]), "reason": "Lauf"},
        plan_sync_request(["intervals_sync", *tokens]),
    )


def _named_plan_sync_call(flow: CardFlow) -> dict[str, Any]:
    """The model's own unit token authorizes the unit (#2342)."""
    return _plan_sync_call(flow, f"planned_unit:{WEEK[1][0]}")


def _competition_call(flow: CardFlow) -> dict[str, Any]:
    return prepared_call(
        flow,
        "sync_competitions",
        {"reason": "Wettkämpfe"},
        request_for(
            "intervals", ["local_competitions", "intervals_sync"], sync_scope=None
        ),
    )


REFRESH_TARGETS = ("calendar", "garmin", "wahoo", "weather")
WAITING_TARGETS = ("garmin", "wahoo")


# Provider -> (job type, label the athlete reads); each plan push is a remote
# write, each refresh a read.
RETRIED_JOBS = (
    ("intervals", "plan_push", "Intervals.icu"),
    ("garmin", "plan_push", "Garmin"),
    ("garmin", "refresh", "Garmin"),
    ("wahoo", "plan_push", "Wahoo"),
    ("wahoo", "refresh", "Wahoo"),
)


def failed_job(flow: CardFlow, provider: str, job_type: str) -> dict[str, Any]:
    """Queue one job of the provider and type and mark it failed."""
    if job_type == "plan_push":
        entries = unit_entries(flow, STRENGTH_IDS)
        if provider != "intervals":
            entries = [
                {"local_id": entry["library_workout_id"], **entry} for entry in entries
            ]
        job = flow.queue.enqueue(
            provider,
            "plan_push",
            {"entries": entries, "reason": "Synthetic retry"},
            requested_by="coach",
            item_operations=[
                {
                    "item_key": entry["library_workout_id"],
                    "operation": "plan_push",
                    "payload_hash": entry["expected_payload_hash"],
                }
                for entry in unit_entries(flow, STRENGTH_IDS)
            ],
        )
    else:
        job = flow.queue.enqueue(
            provider, "refresh", {"reason": "Synthetic retry", "days": 7}
        )
    with flow.database.unit_of_work() as db:
        db.execute("UPDATE sync_jobs SET status='failed' WHERE id=?", (job["id"],))
    return job


def retry_call(
    flow: CardFlow, job: dict[str, Any], *, target: str, scope: str, push: bool
) -> dict[str, Any]:
    return prepared_call(
        flow,
        "resolve_training_sync_conflict",
        {"job_id": job["id"]},
        request_for(
            target, [f"sync_job:{job['id']}", scope], sync_scope=None, remote_write=push
        ),
    )


def job_status(flow: CardFlow, job_id: str) -> str:
    return next(j["status"] for j in queued_jobs(flow) if j["id"] == job_id)


class RetryByJobProviderTests(unittest.TestCase):
    """A retry takes its target and sync scope from the job it retries."""

    def setUp(self) -> None:
        self.flow = wire_card_flow(self)

    def test_every_provider_and_job_type_retries_with_its_own_scope(self) -> None:
        for provider, job_type, label in RETRIED_JOBS:
            with self.subTest(provider=provider, job_type=job_type):
                self.flow = wire_card_flow(self)
                job = failed_job(self.flow, provider, job_type)
                push = job_type == "plan_push"
                call = retry_call(
                    self.flow,
                    job,
                    target=provider,
                    scope=f"{provider}_{'sync' if push else 'refresh'}",
                    push=push,
                )

                jobs: list[str] = []
                self.flow.sync_tools.execute(
                    "resolve_training_sync_conflict",
                    call["arguments"],
                    intent=call["action"],
                    sync_job_ids=jobs,
                )
                self.assertEqual([job["id"]], jobs)
                self.assertEqual("queued", job_status(self.flow, job["id"]))

    def test_a_named_push_retry_runs_without_a_card_unless_it_removes_from_garmin(
        self,
    ) -> None:
        # A retry is a named sync (#2342); an explicit Garmin removal keeps its
        # card, the orphan cleanup a card-free send added does not.
        orphan = "00000000-0000-4000-8000-0000000000ee"
        for provider, removed, expected in (
            ("intervals", None, "queued"),
            ("garmin", None, "queued"),
            ("garmin", STRENGTH_IDS[0], "approval_required"),
            ("garmin", orphan, "queued"),
        ):
            with self.subTest(provider=provider, removed=removed):
                self.flow = wire_card_flow(self)
                job = failed_job(self.flow, provider, "plan_push")
                if removed:
                    payload = json.loads(queued_jobs(self.flow)[0]["payload"])
                    payload["entries"][0] = {
                        "library_workout_id": removed,
                        "remove": True,
                    }
                    with self.flow.database.unit_of_work() as db:
                        db.execute(
                            "UPDATE sync_jobs SET payload=? WHERE id=?",
                            (json.dumps(payload), job["id"]),
                        )
                        # The pushed workout of a unit that no longer exists.
                        db.execute(
                            "INSERT INTO remote_links (entity_kind, local_id, provider,"
                            " remote_id, sync_state) VALUES ('planned_unit', ?,"
                            " 'garmin', 'garmin-orphan', 'synced')",
                            (orphan,),
                        )
                call = retry_call(
                    self.flow, job, target=provider, scope=f"{provider}_sync", push=True
                )

                result = run_in_turn(self.flow, call)

                self.assertEqual(expected, result["status"], result)
                self.assertEqual(
                    int(expected == "approval_required"), card_count(self.flow)
                )

    def test_a_push_retry_without_the_job_providers_sync_scope_is_denied(self) -> None:
        for provider, job_type, label in RETRIED_JOBS:
            if job_type != "plan_push":
                continue
            wrong = "garmin_sync" if provider != "garmin" else "intervals_sync"
            with self.subTest(provider=provider):
                job = failed_job(self.flow, provider, job_type)
                with self.assertRaises(AppError) as caught:
                    retry_call(self.flow, job, target=provider, scope=wrong, push=True)
                self.assertEqual(
                    (403, "remote_scope_denied"),
                    (caught.exception.status, caught.exception.reason),
                )
                self.assertIn(label, str(caught.exception))
                self.assertEqual("failed", job_status(self.flow, job["id"]))

    def test_a_retry_aimed_at_another_provider_is_denied_by_name(self) -> None:
        for provider, target in (("garmin", "intervals"), ("wahoo", "garmin")):
            with self.subTest(provider=provider):
                job = failed_job(self.flow, provider, "plan_push")
                with self.assertRaises(AppError) as caught:
                    retry_call(
                        self.flow,
                        job,
                        target=target,
                        scope=f"{target}_sync",
                        push=True,
                    )
                self.assertEqual("request_target", caught.exception.reason)
                self.assertIn(provider.capitalize(), str(caught.exception))

    def test_a_push_retry_declared_as_a_read_is_denied(self) -> None:
        for provider in ("garmin", "wahoo"):
            with self.subTest(provider=provider):
                job = failed_job(self.flow, provider, "plan_push")
                with self.assertRaises(AppError) as caught:
                    retry_call(
                        self.flow,
                        job,
                        target=provider,
                        scope=f"{provider}_refresh",
                        push=False,
                    )
                self.assertEqual("remote_scope_denied", caught.exception.reason)
                self.assertEqual("failed", job_status(self.flow, job["id"]))


def _mcp(call: dict[str, Any]) -> dict[str, Any]:
    """The call as a full MCP credential runs it: no athlete message (#4402)."""
    request = {**call["action"]["request"], "source_message_ids": [-1]}
    return {**call, "action": {**call["action"], "request": request, "mcp_full": True}}


def _add_unit(flow: CardFlow, local_id: str, day: str, **fields: Any) -> None:
    """A virtual ride, or with ``fields`` a hidden or linked one."""
    payload = {"name": f"Ride {day}", "date": day, "type": "VirtualRide", **fields}
    with flow.database.unit_of_work() as db:
        db.execute(
            "INSERT INTO planned_units (local_id, payload, sync_dirty, sync_state, "
            "revision, tombstone, created_at, updated_at) "
            "VALUES (?, ?, 1, 'local', 1, 0, 'now', 'now')",
            (local_id, json.dumps(payload, sort_keys=True)),
        )


def _link_to_garmin(flow: CardFlow, *local_ids: str) -> None:
    with flow.database.unit_of_work() as db:
        for local_id in local_ids:
            db.execute(
                "INSERT INTO remote_links (entity_kind, local_id, provider, "
                "remote_id, sync_state) VALUES ('planned_unit', ?, 'garmin', ?, "
                "'synced')",
                (local_id, "garmin-" + local_id),
            )


def _ride_sync(flow: CardFlow, *ids: str) -> dict[str, Any]:
    return _mcp(
        prepared_call(
            flow,
            "start_intervals_plan_sync",
            {"entries": unit_entries(flow, list(ids))},
            plan_sync_request(
                ["intervals_sync", *(f"planned_unit:{local_id}" for local_id in ids)]
            ),
        )
    )


def _garmin_removal(flow: CardFlow, *ids: str) -> dict[str, Any]:
    return _mcp(
        prepared_call(
            flow,
            "push_strength_to_garmin",
            {"entries": [{"local_id": local_id, "remove": True} for local_id in ids]},
            request_for(
                "garmin",
                ["garmin_sync", *(f"planned_unit:{local_id}" for local_id in ids)],
                sync_scope=SELECTED,
            ),
        )
    )


def _garmin_send(flow: CardFlow, *ids: str) -> dict[str, Any]:
    return _mcp(
        prepared_call(
            flow,
            "push_strength_to_garmin",
            {"entries": [{"local_id": local_id} for local_id in ids]},
            request_for(
                "garmin",
                ["garmin_sync", *(f"planned_unit:{local_id}" for local_id in ids)],
                sync_scope=SELECTED,
            ),
        )
    )


def _queued_units(flow: CardFlow) -> set[str]:
    """The units every queued plan push names."""
    return {
        entry["library_workout_id"]
        for job in queued_jobs(flow, "plan_push")
        for entry in json.loads(job["payload"])["entries"]
    }


def _unit_id(index: int) -> str:
    return f"00000000-0000-4000-8000-{index:012d}"


class McpFullSyncBoundsTests(unittest.TestCase):
    """A full MCP credential's sync (#4402, #4432): no card, at any date, at
    most 14 deletions at Intervals.icu and 7 removals of the app's own Garmin
    workouts. What the client names is refused past those bounds before
    anything is queued; of the leftovers the server adds, the nearest are
    carried within them and the rest is counted as left for the app (#4424)."""

    def setUp(self) -> None:
        self.flow = wire_card_flow(self)

    def refused(self, call: dict[str, Any]) -> None:
        with self.assertRaises(AppError) as caught:
            run_in_turn(self.flow, call)
        self.assertEqual("mcp_sync_bounds", caught.exception.reason)
        self.assertIn("Pacecraft-App", str(caught.exception))
        self.assertEqual([], queued_jobs(self.flow))
        self.assertEqual(0, card_count(self.flow))

    def test_a_sync_in_its_window_runs_without_a_card_and_counts_its_effects(
        self,
    ) -> None:
        linked = _unit_id(901)
        _add_unit(self.flow, linked, "2026-11-20", remote_event_id="e-901")
        # A replaced ride whose event the sync removes (#2373).
        _add_unit(
            self.flow, _unit_id(902), "2026-11-21", archived=True, remote_event_id="e2"
        )
        # A run Intervals.icu skips is not counted.
        result = run_in_turn(self.flow, _ride_sync(self.flow, WEEK[4][0], linked))
        self.assertEqual("queued", result["status"], result)
        self.assertEqual(
            {
                "created": 1,
                "changed": 1,
                "deleted": 1,
                "left_for_app": 0,
                "mcp_deleted": 0,
                "mcp_turns": [],
            },
            result["sync_counts"],
        )
        self.assertEqual(0, card_count(self.flow))
        self.assertEqual(1, len(queued_jobs(self.flow, "plan_push")))
        skipped = run_in_turn(self.flow, _ride_sync(self.flow, WEEK[1][0]))
        self.assertEqual(0, skipped["sync_counts"]["created"])

    def test_a_far_future_unit_and_leftover_are_synced(self) -> None:
        far, late = _unit_id(903), _unit_id(905)
        _add_unit(self.flow, far, "2027-05-01")
        _add_unit(self.flow, late, "2027-04-20", archived=True, remote_event_id="e2")
        result = run_in_turn(self.flow, _ride_sync(self.flow, far))
        self.assertEqual(
            {
                "created": 1,
                "changed": 0,
                "deleted": 1,
                "left_for_app": 0,
                "mcp_deleted": 0,
                "mcp_turns": [],
            },
            result["sync_counts"],
        )
        self.assertEqual({far, late}, _queued_units(self.flow))

    def test_more_deletions_than_14_named_by_the_client_refuse_the_sync(
        self,
    ) -> None:
        hidden = [_unit_id(300 + index) for index in range(15)]
        for index, local_id in enumerate(hidden):
            _add_unit(
                self.flow,
                local_id,
                "2027-01-10",
                archived=True,
                remote_event_id=f"e-{index}",
            )
        self.refused(_ride_sync(self.flow, *hidden))

    def test_the_nearest_14_intervals_leftovers_go_and_the_rest_waits(self) -> None:
        for index in range(16):
            _add_unit(
                self.flow,
                _unit_id(100 + index),
                f"2026-11-{10 + index}",
                local_deleted=True,
                remote_event_id=f"e-{index}",
            )
        result = run_in_turn(self.flow, _ride_sync(self.flow, WEEK[4][0]))
        self.assertEqual(14, result["sync_counts"]["deleted"])
        self.assertEqual(2, result["sync_counts"]["left_for_app"])
        # Nearest first: the two latest wait.
        self.assertNotIn(_unit_id(114), _queued_units(self.flow))
        self.assertNotIn(_unit_id(115), _queued_units(self.flow))
        # The app's own sync carries every leftover, as before.
        self.flow = wire_card_flow(self)
        for index in range(16):
            _add_unit(
                self.flow,
                _unit_id(100 + index),
                f"2026-11-{10 + index}",
                local_deleted=True,
                remote_event_id=f"e-{index}",
            )
        run_in_turn(self.flow, _named_plan_sync_call(self.flow))
        self.assertEqual(17, len(_queued_units(self.flow)))

    def test_a_garmin_removal_takes_only_own_workouts_up_to_seven(
        self,
    ) -> None:
        _link_to_garmin(self.flow, STRENGTH_IDS[0])
        result = run_in_turn(self.flow, _garmin_removal(self.flow, STRENGTH_IDS[0]))
        self.assertEqual("queued", result["status"], result)
        self.assertEqual(
            {
                "created": 0,
                "changed": 0,
                "deleted": 1,
                "left_for_app": 0,
                "mcp_deleted": 0,
                "mcp_turns": [],
            },
            result["sync_counts"],
        )
        self.assertEqual(0, card_count(self.flow))
        # A workout this app never sent, named by the client, is refused.
        self.flow = wire_card_flow(self)
        self.refused(_garmin_removal(self.flow, STRENGTH_IDS[1]))
        # Sent workouts of units that cannot be sent any more: the send removes
        # those in the window along with the chosen one, at most 7 in all.
        leftovers = [(_unit_id(910 + index), "2026-11-30") for index in range(7)]
        for case, extra, left in (
            ("past day", [(_unit_id(904), "2026-11-01")], 0),
            ("seven", leftovers[:6], 0),
            ("eight", leftovers, 1),
        ):
            with self.subTest(case=case):
                self.flow = wire_card_flow(self)
                _link_to_garmin(self.flow, STRENGTH_IDS[0])
                for local_id, day in extra:
                    _add_unit(self.flow, local_id, day, type="WeightTraining")
                    _link_to_garmin(self.flow, local_id)
                result = run_in_turn(
                    self.flow, _garmin_removal(self.flow, STRENGTH_IDS[0])
                )
                counts = result["sync_counts"]
                self.assertEqual(
                    (1 + len(extra) - left, left),
                    (counts["deleted"], counts["left_for_app"]),
                )

    def test_past_units_are_refused_never_counted(self) -> None:
        # What the executors would not touch is never counted (#4436): a live
        # unit past the export horizon, a hidden unit before today, a Garmin
        # send before today.
        for local_id, day, fields, build in (
            (_unit_id(960), "2026-11-01", {}, _ride_sync),
            (
                _unit_id(961),
                "2026-11-05",
                {"archived": True, "remote_event_id": "e-x"},
                _ride_sync,
            ),
            (_unit_id(962), "2026-11-08", {"type": "WeightTraining"}, _garmin_send),
        ):
            with self.subTest(local_id=local_id):
                self.flow = wire_card_flow(self)
                _add_unit(self.flow, local_id, day, **fields)
                self.refused(build(self.flow, local_id))

    def test_a_garmin_send_reaches_only_the_next_14_days(self) -> None:
        # Garmin takes today and the next 13 days, over MCP too (athlete
        # decision 2026-12-01, #4456); today is 2026-11-09.
        last = _unit_id(950)
        _add_unit(self.flow, last, "2026-11-22", type="WeightTraining")
        result = run_in_turn(self.flow, _garmin_send(self.flow, last))
        self.assertEqual(1, result["sync_counts"]["created"])
        for day in ("2026-11-23", "2027-05-20"):
            with self.subTest(day=day):
                self.flow = wire_card_flow(self)
                late = _unit_id(951)
                _add_unit(self.flow, late, day, type="WeightTraining")
                self.refused(_garmin_send(self.flow, late))

    def test_the_whole_competition_manifest_goes_unless_a_race_conflicts(
        self,
    ) -> None:
        # The competition push binds and pushes the whole manifest
        # (mark_competitions_authoritative, the job's records), races months
        # ahead included (#4432).
        with self.flow.database.unit_of_work() as db:
            db.execute(
                "UPDATE competitions SET event_date='2027-08-01' WHERE id=?", (RACE,)
            )
        result = run_in_turn(self.flow, _mcp(_competition_call(self.flow)))
        self.assertEqual(
            {
                "created": 1,
                "changed": 0,
                "deleted": 0,
                "left_for_app": 0,
                "mcp_deleted": 0,
                "mcp_turns": [],
            },
            result["sync_counts"],
        )
        # Nothing is marked local_override, so the job's identity check stays
        # on and a race already at Intervals.icu ends in conflict (#4436).
        with self.flow.database.reader() as db:
            state = db.execute(
                "SELECT sync_state FROM competitions WHERE id=?", (RACE,)
            ).fetchone()["sync_state"]
        self.assertEqual("local", state)
        # A race in conflict is resolved only in the app, never silently.
        self.flow = wire_card_flow(self)
        with self.flow.database.unit_of_work() as db:
            db.execute(
                "UPDATE competitions SET sync_state='conflict' WHERE id=?", (RACE,)
            )
        self.refused(_mcp(_competition_call(self.flow)))


class ProviderRefreshByCoachTests(unittest.TestCase):
    """A read-only refresh needs no card; each Coach refresh target reaches the queue."""

    def test_the_refresh_targets_are_the_registry_coach_targets(self) -> None:
        self.assertEqual(
            REFRESH_TARGETS,
            tuple(sorted(DEFAULT_PROVIDER_REGISTRY.coach_refresh_targets())),
        )

    def refresh(self, provider: str) -> tuple[dict[str, Any], list[str]]:
        self.flow = wire_card_flow(self)
        call = prepared_call(
            self.flow,
            "start_provider_refresh",
            {"reason": "aktuelle Daten"},
            request_for(
                provider, [f"{provider}_refresh"], sync_scope=None, remote_write=False
            ),
        )
        job_ids: list[str] = []
        result = self.flow.sync_tools.execute(
            "start_provider_refresh",
            call["arguments"],
            intent=call["action"],
            sync_job_ids=job_ids,
        )
        assert result is not None
        return result, job_ids

    def test_the_providers_the_coach_waits_for_are_garmin_and_wahoo(self) -> None:
        self.flow = wire_card_flow(self)
        self.assertEqual(WAITING_TARGETS, tuple(sorted(self.flow.inline_refreshes)))

    def test_each_other_target_queues_a_refresh_job_requested_by_the_coach(
        self,
    ) -> None:
        for provider in sorted(set(REFRESH_TARGETS) - set(WAITING_TARGETS)):
            with self.subTest(provider=provider):
                result, job_ids = self.refresh(provider)

                self.assertEqual("queued", result["status"])
                jobs = queued_jobs(self.flow)
                self.assertEqual(
                    [(provider, "refresh", "coach")],
                    [(j["provider"], j["type"], j["requested_by"]) for j in jobs],
                )
                self.assertEqual([jobs[0]["id"]], job_ids)

    def test_a_waited_for_target_refreshes_inline_without_a_job(self) -> None:
        for provider in WAITING_TARGETS:
            with self.subTest(provider=provider):
                result, job_ids = self.refresh(provider)

                self.assertEqual("completed", result["status"])
                self.flow.inline_refreshes[provider].refresh.assert_called_once()
                self.assertEqual(([], []), (queued_jobs(self.flow), job_ids))


if __name__ == "__main__":
    unittest.main()
