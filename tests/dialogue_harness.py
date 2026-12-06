"""Shared setup for the planning and sync contracts that build synthetic units.

Disposable server state with a fixed athlete day and a workout builder; the tests
call the services directly (the in-app dialogue turn is gone, #4404).
"""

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
