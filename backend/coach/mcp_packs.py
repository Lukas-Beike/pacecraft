"""Task-keyed context packs for MCP clients (#4401, epic #4403 phase 2).

One read gives an MCP client the deterministic facts one coaching task needs,
computed by the app's own read services: a session analysis, week planning,
meals, or the morning check-in. A pack depends on no in-app Coach turn, no
request classification and no ``_request`` envelope; it is built from the
same local reads the MCP read tools serve, kept under the MCP result budget,
and names the tools that read more.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from backend.coach.activity_read_tools import NAMED_ACTIVITY_ID
from backend.coach.limits import COACH_TRAINING_CHANGE_LIMIT
from backend.coach.read_tools import CoachReadToolService
from backend.errors import AppError

PACK_TOOL = "read_context_pack"
PACK_VERSION = 1
TASKS = ("session_analysis", "week_planning", "meals", "checkin")

# The activity detail's parts a session analysis uses; streams, raw detail
# data and equipment stay with get_activity_details.
_SESSION_KEYS = (
    "session",
    "metrics",
    "laps",
    "workout_steps",
    "zones",
    "analysis",
    "session_report",
    "comparable_sessions",
    "planned_targets",
    "planned_units",
    "focus",
    "weather",
    "fuelling_advice",
    "recovery_before",
    "pace_at_heart_rate",
    "session_rpe_load",
    "activity_feedback",
    "strength_sets",
    "strength_before",
    "activity_validation",
    "data_scope",
    "session_bundle",
)
_NUTRITION_DAY_KEYS = (
    "known_intake_totals",
    "known_macro_totals",
    "energy_expenditure",
    "sessions",
)
# Coaching context sections per task, read through read_coach_context.
_CONTEXT = {
    "session_analysis": ("durable_profile", "recovery"),
    "week_planning": (
        "durable_profile",
        "target_competitions",
        "training_plans",
        "planning",
        "planning_brief",
        "local_planned_workouts",
        "calendar",
        "external_calendar",
        "current_performance",
        "recovery",
        "daily_planning_context",
    ),
    "meals": ("durable_profile", "nutrition_products"),
    "checkin": (
        "durable_profile",
        "recovery",
        "daily_planning_context",
        "local_planned_workouts",
        "local_feedback",
        "activity_feedback",
        "activities",
        "weather",
    ),
}
_MORE = {
    "session_analysis": (
        "get_activity_details with section=streams (and page) for per-sample data; "
        "read_nutrition for the whole diary of the day"
    ),
    "week_planning": (
        "get_training_report (block_review or progress) for the trend of the last "
        "weeks; list_workout_library for templates"
    ),
    "meals": (
        "read_nutrition with start and end for a range; lookup_food and "
        "calculate_food_nutrition (Schreibend) for new foods"
    ),
    "checkin": "read_training_state for revisions before a plan change",
}


def pack_schema() -> dict[str, Any]:
    """The MCP input schema of ``read_context_pack``."""
    day = {"type": "string", "pattern": "^\\d{4}-\\d{2}-\\d{2}$"}
    return {
        "type": "object",
        "properties": {
            "task": {"type": "string", "enum": list(TASKS)},
            "date": {
                **day,
                "description": (
                    "session_analysis: the session's local day (none: the newest "
                    "session); meals: the day (none: today); checkin: today only; "
                    "week_planning: any day of the week (none: next Monday's "
                    "week), whose planned units it lists; its other context is as "
                    "of today."
                ),
            },
            "activity_id": {"type": "string", "minLength": 1, "maxLength": 200},
            "sport": {"type": "string", "maxLength": 40},
            "start_time": {"type": "string", "pattern": "^\\d{2}:\\d{2}$"},
        },
        "required": ["task"],
        "additionalProperties": False,
    }


PACK_DESCRIPTION = (
    "Read the facts one coaching task needs in one call, computed by Pacecraft: "
    "session_analysis (the session's analysis, zones, laps, report checks, "
    "comparable sessions, planned targets, weather, fuelling and intake, "
    "recovery before), week_planning (planning brief, planned units, "
    "competitions, load and form, recovery, availability), meals (the day's "
    "diary, totals, energy and saved products) or checkin (recovery, sleep, "
    "today's plan, recent feedback). Read-only; start every task with it."
)


def _read(
    reads: CoachReadToolService, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """One local read tool's result; a read the service does not know fails."""
    result = reads.execute(name, arguments)
    if result is None:
        raise AppError(503, "Der Kontext ist nicht lesbar.", reason="pack_unavailable")
    return result


class McpContextPacks:
    """Build the context pack of one task from the local read tools."""

    def __init__(
        self,
        read_tools: Callable[[], CoachReadToolService],
        today: Callable[[], date],
    ) -> None:
        self._read_tools = read_tools
        self._today = today

    def build(self, arguments: dict[str, Any]) -> dict[str, Any]:
        task = arguments.get("task")
        if task not in TASKS:
            raise AppError(400, "Unbekannte Aufgabe.", reason="unknown_pack")
        reads = self._read_tools()
        day = self._day(arguments.get("date"))
        if task == "session_analysis":
            facts = self._session(reads, arguments)
            if "session" not in facts:
                # Ambiguous or not found: the candidates to ask about.
                return {"ok": True, "pack": task, "pack_version": PACK_VERSION, **facts}
        elif task == "meals":
            facts = self._meals(reads, day or self._today())
        elif task == "week_planning":
            facts = {"week": self._week(reads, day)}
        else:
            # A check-in is about today; its recovery and plan are today's.
            if day not in (None, self._today()):
                raise AppError(
                    400,
                    "Der Check-in-Kontext gilt nur für heute.",
                    reason="invalid_pack_request",
                )
            facts = {"day": self._today().isoformat()}
        facts["context"] = _read(
            reads, "read_coach_context", {"sections": list(_CONTEXT[task])}
        )["context"]
        return {
            "ok": True,
            "pack": task,
            "pack_version": PACK_VERSION,
            "as_of": self._today().isoformat(),
            "facts": facts,
            "more": _MORE[task],
        }

    def _meals(self, reads: CoachReadToolService, day: date) -> dict[str, Any]:
        return {
            "diary": _read(reads, "read_nutrition", {"date": day.isoformat()}),
            "energy": _read(
                reads,
                "read_nutrition",
                {"energy": True, "date": min(day, self._today()).isoformat()},
            ),
            # The week before, for the trend of intake against the targets.
            "last_7_days": _read(
                reads,
                "read_nutrition",
                {
                    "start": (day - timedelta(days=6)).isoformat(),
                    "end": day.isoformat(),
                },
            ).get("summaries"),
        }

    def _week(self, reads: CoachReadToolService, day: date | None) -> dict[str, Any]:
        """The week of ``day`` (none: next week) with exactly its planned units;
        the pack's other context is the current state (as_of)."""
        today = self._today()
        start = day or today + timedelta(days=7 - today.weekday())
        start -= timedelta(days=start.weekday())
        first, last = start.isoformat(), (start + timedelta(days=6)).isoformat()
        planned = _read(
            reads, "list_planned_workouts", {"limit": COACH_TRAINING_CHANGE_LIMIT}
        )
        return {
            "start": first,
            "end": last,
            "planned_units": [
                unit
                for unit in planned.get("local") or []
                if isinstance(unit, dict)
                and first <= str(unit.get("date") or "") <= last
            ],
            # Planned versus done, intensity and key sessions of the last
            # 4 whole weeks, the base the next week builds on.
            "recent_block": _read(
                reads, "get_training_report", {"sections": ["block_review"]}
            ).get("block_review"),
        }

    def _day(self, value: Any) -> date | None:
        if value is None:
            return None
        try:
            return date.fromisoformat(str(value))
        except ValueError:
            raise AppError(
                400, "Das Datum muss JJJJ-MM-TT sein.", reason="invalid_pack_request"
            ) from None

    def _session(
        self, reads: CoachReadToolService, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        detail = _read(
            reads,
            "get_activity_details",
            {
                "activity_id": arguments.get("activity_id"),
                "date": arguments.get("date"),
                "sport": arguments.get("sport"),
                "start_time": arguments.get("start_time"),
                NAMED_ACTIVITY_ID: None,
            },
        )
        if "session" not in detail:
            return {key: value for key, value in detail.items() if key != "ok"}
        facts = {key: detail[key] for key in _SESSION_KEYS if key in detail}
        started = str(facts["session"].get("started_at_local") or "")[:10]
        facts["nutrition"] = self._session_intake(
            reads, self._day(started or None), facts["session"].get("activity_id")
        )
        return facts

    def _session_intake(
        self, reads: CoachReadToolService, day: date | None, session_id: Any
    ) -> dict[str, Any]:
        if day is None:
            return {}
        diary = _read(reads, "read_nutrition", {"date": day.isoformat()})
        intake = [
            item
            for item in diary.get("session_intake") or []
            if isinstance(item, dict) and item.get("session_id") == session_id
        ]
        return {
            "date": day.isoformat(),
            "session_intake": intake,
            **{key: diary[key] for key in _NUTRITION_DAY_KEYS if key in diary},
        }
