"""Shared setup for the planning and sync contracts that build synthetic units.

Disposable server state with a fixed athlete day and a workout builder; the tests
call the services directly (the in-app dialogue turn is gone, #4404).
"""

import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import server_test_support as fixtures
from support import (
    canonical_backfill_stopped,
    isolated_server,
    metric_export_stopped,
    reset_application_state,
)

from backend.activities.hr_cap import effective_caps
from backend.coach import mcp_surface, mcp_writes
from backend.errors import AppError

server = fixtures.server


def _fixture_template(case, workout):
    """The library template a harness workout comes from (#2379).

    Created on first use per sport, with the workout's content, and marked
    synced so it is no pending sync work of its own.
    """
    templates = case.__dict__.setdefault("templates", {})
    sport = workout["sport"]
    if sport not in templates:
        template = server.PLANNING_DATA.workout_library().create_template(
            {k: v for k, v in workout.items() if k not in {"date", "rationale"}}
        )
        templates[sport] = template["id"]
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "UPDATE workout_library SET sync_state='synced', sync_dirty=0 "
                "WHERE local_id=?",
                (template["id"],),
            )
    return templates[sport]


class DialogueHarness:
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="coach-dialogue-test-")
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.enterContext(isolated_server(server, root))
        # A provider refresh starts the derived passes and the delayed automatic
        # metric export in background threads; join both before the temporary
        # data directory is removed.
        self.enterContext(canonical_backfill_stopped(server))
        self.enterContext(metric_export_stopped(server))
        reset_application_state(server)
        fixed = patch.object(
            server.ATHLETE_CLOCK,
            "now",
            return_value=datetime(2026, 9, 7, 12, tzinfo=UTC),
        )
        fixed.start()
        self.addCleanup(fixed.stop)
        self.counter = 0

    def workout(
        self, day="2026-09-09", name="Oberkörper moderat + Core", sport="WeightTraining"
    ):
        workout = {
            "date": day,
            "name": name,
            "sport": sport,
            "description": "- 30m 60% Synthetic easy workout",
            "duration_minutes": 30,
            "target": "AUTO",
            "rationale": "Synthetic training goal",
        }
        if sport == "WeightTraining":
            # The Coach writes every strength unit with all three (#1802).
            workout["strength_structure"] = [{"name": "Rudern", "sets": 3, "reps": 10}]
            workout["session_focus"] = "upper"
            workout["strength_intensity"] = "moderate"
        elif sport in {"Run", "Ride", "VirtualRide"}:
            workout["session_focus"] = "easy"
            if sport == "Run":
                workout["hr_cap"] = effective_caps(None)["easy"]
        if sport in {"WeightTraining", "Run", "Ride", "VirtualRide"}:
            workout["template_id"] = _fixture_template(self, workout)
        return workout

    def state(self):
        return server.PLANNING_WORKFLOWS.structured_training_state_service().read()


CREDENTIAL = "a1b2c3d4"
PEER = "192.168.1.30"


class McpDialogueHarness(DialogueHarness):
    """Drive scripted tool calls through the MCP surface of a writing credential.

    The surface is the real MCP dispatch: scope check, the stripping of internal
    arguments, then the read tools or the Coach's write path under the MCP
    authority (``McpWriteService``). Each scripted call stands for the athlete's
    request in the MCP client; there is no stored message and no model.
    """

    def setUp(self):
        super().setUp()
        self.writes = server.APP.coach_tool_rounds.mcp_writes()
        self.time = datetime(2026, 9, 7, 12, tzinfo=UTC).timestamp()
        self.writes._now = lambda: self.time
        previous = self.writes._limits
        self.pushes = []
        # Schreibend, the one writing level (#4519).
        self.writes._limits = mcp_writes.McpWriteLimits(
            lambda _credential, _peer: "full",
            illness=previous.illness,
            notify=self.pushes.append,
            cancel_queued=previous.cancel_queued,
        )
        reads = server.APP.coach_read_tools.read_service
        self.surface = mcp_surface.McpCoachSurface(
            lambda: server.APP.coach_dialogue_tools, reads, lambda: self.writes
        )
        self.executed = []

    def request(
        self, scope, target="local", period=None, remote_write=False, sync_scope=None
    ):
        return {
            "summary": "Synthetic MCP request",
            "target": target,
            "scope": scope,
            "period": period,
            "constraints": [],
            "remote_write": remote_write,
            "sync_scope": sync_scope,
        }

    def call(
        self,
        name,
        arguments=None,
        scope=None,
        period=None,
        target="local",
        remote_write=False,
        sync_scope=None,
        call_id=None,
    ):
        """A scripted call in the shape ``turn`` runs: name, id and JSON arguments."""
        self.counter += 1
        arguments = dict(arguments or {})
        if scope is not None:
            arguments["_request"] = self.request(
                scope, target, period, remote_write, sync_scope
            )
        return {
            "output": [
                {
                    "type": "function_call",
                    "name": name,
                    "call_id": call_id or f"call-{self.counter}",
                    "arguments": json.dumps(arguments),
                }
            ]
        }

    def mcp(self, name, arguments):
        """One MCP call; a refusal of the surface itself reads as a failed result."""
        # An identical call right after its twin is a client retry the server
        # replays; any other call comes after the replay window.
        if not self.executed or self.executed[-1][:2] != (name, arguments):
            self.time += 130
        try:
            result = self.surface.call("full", name, arguments, CREDENTIAL, PEER)
        except AppError as error:
            result = {
                "ok": False,
                "status": "failed",
                "reason": error.reason or "app_error",
                "error": str(error),
            }
        self.executed.append((name, arguments, result))
        return result

    def assert_not_offered(self, name):
        """A tool without an MCP scope is neither listed nor run by the surface."""
        self.assertNotIn(name, self.surface.offered("full"))
        result = self.mcp(name, {})
        self.assertEqual(result["reason"], "tool_scope_denied")

    def turn(self, message, steps, turn=None, **kwargs):
        """Run the scripted tool calls in order; a text step ends the turn.

        Returns the turn's receipt (status and the result of each call) and the
        list of the calls made. ``message`` is the athlete's request in the
        client and takes no part.
        """
        receipts = []
        history = []
        for step in steps:
            if not callable(step):
                break
            response = step({"input": list(history)})
            outputs = []
            for item in response.get("output", []):
                result = self.mcp(item["name"], json.loads(item["arguments"]))
                receipts.append(
                    {"tool": item["name"], "call_id": item["call_id"], "result": result}
                )
                history.append(item)
                outputs.append(
                    {
                        "type": "function_call_output",
                        "call_id": item["call_id"],
                        "output": json.dumps(result),
                    }
                )
            history.extend(outputs)
        done = [step["result"].get("ok") for step in receipts]
        status = "failed"
        if all(done):
            status = "completed"
        elif any(done):
            status = "partial"
        return {"status": status, "command_receipts": receipts}, receipts
