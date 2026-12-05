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
from backend.coach.context import (
    bounded_coach_context_value,
    coach_context_json_size,
)
from backend.coach.limits import COACH_TRAINING_CHANGE_LIMIT
from backend.coach.read_tools import CoachReadToolService
from backend.errors import AppError

PACK_TOOL = "read_context_pack"
PACK_VERSION = 1
TASKS = ("session_analysis", "week_planning", "meals", "checkin")
# A whole pack, facts and context, stays under the MCP result budget
# (mcp_surface.RESULT_CHARS, 60,000) so no part of it is paged out.
PACK_CHARS = 58_000
# What a template's units share and the pack names once per template.
_TEMPLATE_KEYS = ("description", "strength_structure")
# Days of the daily context around today per task: (days back, days ahead).
_DAILY_WINDOW = {"checkin": (7, 0), "week_planning": (14, 14)}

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
        "weeks; list_workout_library for templates; a unit without description "
        "or strength_structure takes it from facts.templates[template_id]; "
        "daily_planning_sources names where the day rows' values come from"
    ),
    "meals": (
        "read_nutrition with start and end for a range; read_nutrition with "
        "energy true for the energy window_basis; lookup_food and "
        "calculate_food_nutrition (Schreibend) for new foods"
    ),
    "checkin": (
        "read_training_state for revisions before a plan change; a unit without "
        "description or strength_structure takes it from facts.templates"
        "[template_id]; daily_planning_sources names where the day rows' values "
        "come from"
    ),
}


def _shared_template_parts(*unit_lists: Any) -> dict[str, dict[str, Any]]:
    """Per template_id, the description and strength structure every listed
    unit of it carries identically (at least two listings of it)."""
    by_template: dict[str, list[dict[str, Any]]] = {}
    for units in unit_lists:
        for unit in units if isinstance(units, list) else ():
            if isinstance(unit, dict) and unit.get("template_id"):
                by_template.setdefault(str(unit["template_id"]), []).append(unit)
    shared: dict[str, dict[str, Any]] = {}
    for template_id, units in by_template.items():
        parts = {
            key: units[0][key]
            for key in _TEMPLATE_KEYS
            if len(units) > 1
            and all(key in unit and unit[key] == units[0][key] for unit in units)
        }
        if parts:
            shared[template_id] = parts
    return shared


def _without_template_parts(units: Any, shared: dict[str, dict[str, Any]]) -> Any:
    if not isinstance(units, list):
        return units
    return [
        {k: v for k, v in unit.items() if k not in shared[str(unit["template_id"])]}
        if isinstance(unit, dict) and str(unit.get("template_id")) in shared
        else unit
        for unit in units
    ]


def _daily_rows(rows: Any, first: str, last: str) -> tuple[Any, dict[str, Any]]:
    """The day rows from ``first`` to ``last``, and the source of each metric
    that is the same in every row (recovery sources, health source) once."""
    if not isinstance(rows, list):
        return rows, {}
    days = [
        row
        for row in rows
        if isinstance(row, dict) and first <= str(row.get("date") or "") <= last
    ]
    seen: dict[str, set[str]] = {}
    health: set[str] = set()
    for row in days:
        recovery = row.get("recovery")
        if isinstance(recovery, dict) and isinstance(recovery.get("sources"), dict):
            for metric, source in recovery["sources"].items():
                seen.setdefault(metric, set()).add(str(source))
        if isinstance(row.get("health"), dict) and "source" in row["health"]:
            health.add(str(row["health"]["source"]))
    sources = {
        metric: next(iter(found)) for metric, found in seen.items() if len(found) == 1
    }
    shared: dict[str, Any] = {}
    if sources:
        shared["recovery"] = sources
    if len(health) == 1:
        shared["health"] = next(iter(health))
    return [_without_sources(row, sources, "health" in shared) for row in days], shared


def _without_sources(
    row: dict[str, Any], sources: dict[str, str], health: bool
) -> dict[str, Any]:
    result = dict(row)
    recovery = row.get("recovery")
    if isinstance(recovery, dict) and isinstance(recovery.get("sources"), dict):
        left = {k: v for k, v in recovery["sources"].items() if k not in sources}
        result["recovery"] = {
            **{k: v for k, v in recovery.items() if k != "sources"},
            **({"sources": left} if left else {}),
        }
    if health and isinstance(row.get("health"), dict):
        result["health"] = {k: v for k, v in row["health"].items() if k != "source"}
    return result


def _without_products(value: Any) -> Any:
    """A meal's product records reduced to id and name; the product list has
    the rest."""
    if isinstance(value, list):
        return [_without_products(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        key: {"id": item.get("id"), "name": item.get("name")}
        if key == "product" and isinstance(item, dict)
        else _without_products(item)
        for key, item in value.items()
    }


def _fitted(
    parts: dict[str, Any], limit: int
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Each part within an equal share of ``limit`` that the smaller parts leave
    unused; a part over its share is truncated, and left out only when not even
    a start of it fits. Returns the parts kept, the omitted and truncated names."""

    def size(name: str, value: Any) -> int:
        return coach_context_json_size(value) + len(name) + 4

    kept: dict[str, Any] = {}
    omitted: list[str] = []
    truncated: list[str] = []
    left = limit
    order = sorted(parts, key=lambda name: size(name, parts[name]))
    for index, name in enumerate(order):
        value = parts[name]
        share = left // (len(order) - index)
        if size(name, value) > share:
            value = bounded_coach_context_value(value, share - len(name) - 4)
            if value in (None, [], {}, ""):
                omitted.append(name)
                continue
            truncated.append(name)
        kept[name] = value
        left -= size(name, value)
    return {name: kept[name] for name in parts if name in kept}, omitted, truncated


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
        _, context = reads.context_sections(list(_CONTEXT[task]))
        return self._packed(task, facts, context)

    def _packed(
        self, task: str, facts: dict[str, Any], context: dict[str, Any]
    ) -> dict[str, Any]:
        """The pack with what it repeats left out, every part fitted to the pack
        budget (truncated before omitted) and the cuts named in ``projection``.
        Fact keys and context sections are different names."""
        parts = {**facts, **context}
        week = parts.get("week")
        units = parts.get("local_planned_workouts")
        shared = _shared_template_parts(
            week.get("planned_units") if week else None, units
        )
        if shared:
            parts["templates"] = shared
            if units is not None:
                parts["local_planned_workouts"] = _without_template_parts(units, shared)
            if week:
                parts["week"] = {
                    **week,
                    "planned_units": _without_template_parts(
                        week.get("planned_units"), shared
                    ),
                }
        if "daily_planning_context" in parts:
            today = self._today()
            back, ahead = _DAILY_WINDOW[task]
            first, last = today - timedelta(days=back), today + timedelta(days=ahead)
            if week:
                first = min(first, date.fromisoformat(week["start"]))
                last = max(last, date.fromisoformat(week["end"]))
            parts["daily_planning_context"], sources = _daily_rows(
                parts["daily_planning_context"], first.isoformat(), last.isoformat()
            )
            if sources:
                parts["daily_planning_sources"] = sources
        limit = PACK_CHARS
        for _ in range(3):
            kept, omitted, truncated = _fitted(parts, limit)
            pack = {
                "ok": True,
                "pack": task,
                "pack_version": PACK_VERSION,
                "as_of": self._today().isoformat(),
                "facts": {
                    **{k: v for k, v in kept.items() if k not in context},
                    "context": {k: v for k, v in kept.items() if k in context},
                },
                "projection": {
                    "complete": not (omitted or truncated),
                    "omitted_sections": sorted(omitted),
                    "truncated_sections": sorted(truncated),
                },
                "more": _MORE[task],
            }
            over = coach_context_json_size(pack) - PACK_CHARS
            if over <= 0:
                break
            limit -= over + 200
        return pack

    def _meals(self, reads: CoachReadToolService, day: date) -> dict[str, Any]:
        energy = _read(
            reads,
            "read_nutrition",
            {"energy": True, "date": min(day, self._today()).isoformat()},
        )
        if isinstance(energy.get("energy"), dict):
            energy = {
                **energy,
                "energy": {
                    k: v for k, v in energy["energy"].items() if k != "window_basis"
                },
            }
        return {
            "diary": _without_products(
                _read(reads, "read_nutrition", {"date": day.isoformat()})
            ),
            # Its window_basis (12 windows) stays with read_nutrition.
            "energy": energy,
            # The week before, for the trend of intake against the targets.
            "last_7_days": _without_products(
                _read(
                    reads,
                    "read_nutrition",
                    {
                        "start": (day - timedelta(days=6)).isoformat(),
                        "end": day.isoformat(),
                    },
                ).get("summaries")
            ),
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
