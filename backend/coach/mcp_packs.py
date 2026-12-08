"""Task-keyed context packs for MCP clients (#4401, epic #4403 phase 2).

One read gives an MCP client the deterministic facts one coaching task needs,
computed by the app's own read services: a session analysis, week planning,
meals, the morning check-in, a progress review, the adjustment of the
current week or a race. A pack depends on no in-app Coach turn, no
request classification and no ``_request`` envelope; it is built from the
same local reads the MCP read tools serve, kept under the MCP result budget,
and names the tools that read more.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from functools import partial
from typing import Any

from backend.coach.activity_read_tools import NAMED_ACTIVITY_ID
from backend.coach.context import (
    bounded_coach_context_value,
    coach_context_json_size,
)
from backend.coach.limits import COACH_TRAINING_CHANGE_LIMIT
from backend.coach.read_tools import CoachReadToolService
from backend.errors import AppError
from backend.performance.briefing import BriefingSources, briefing
from backend.planning.race_readiness import race_readiness

PACK_TOOL = "read_context_pack"
PACK_VERSION = 1
TASKS = (
    "session_analysis",
    "week_planning",
    "meals",
    "checkin",
    "progress_review",
    "adjust_week",
    "race",
    "briefing",
)
# The review's whole weeks; 28 is the playbook's default block.
REVIEW_DAYS = (28, 42, 56, 84)
# Entity types whose change-history rows are threshold or zone changes, and the
# profile fields that hold a threshold (the history names fields, not values).
_THRESHOLD_ENTITIES = frozenset({"first_threshold", "zone_configuration"})
_THRESHOLD_PROFILE_FIELDS = ("first_threshold", "preferred_source_thresholds")
# What the week report adds to the facts: the days done, the plan counts, the
# check-ins (illness) and feedback; zones and load curves stay with the tool.
_REPORT_KEYS = (
    "start",
    "end",
    "effective_end",
    "partial_period",
    "totals",
    "sports",
    "daily",
    "planning",
    "checkins",
    "activity_feedback",
    "key_sessions",
    "coverage_note",
)
_DAY_MARKERS = ("no_intensity", "short_only")
# A whole pack, facts and context, stays under the MCP result budget
# (mcp_surface.RESULT_CHARS, 60,000) so no part of it is paged out.
PACK_CHARS = 58_000
# What a template's units share and the pack names once per template.
_TEMPLATE_KEYS = ("description", "strength_structure")
# Days of the daily context around today per task: (days back, days ahead).
_DAILY_WINDOW = {"checkin": (7, 0), "week_planning": (14, 14), "adjust_week": (7, 0)}

# The activity detail's parts a session analysis uses; streams, raw detail
# data and equipment stay with get_activity_details.
_SESSION_KEYS = (
    "session",
    "metrics",
    "laps",
    "workout_steps",
    # The Garmin workout the session ran and its planned unit (#4797).
    "garmin_workout",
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
    # Whether the session's detail sets are all loaded (#4755).
    "details_complete",
    "details_missing",
    "details_next_try_at",
    "details_note",
)
_NUTRITION_DAY_KEYS = (
    "known_intake_totals",
    "known_macro_totals",
    "energy_expenditure",
    "hydration",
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
    # The planning brief gives the tests; it is read for them only.
    "progress_review": (
        "durable_profile",
        "current_performance",
        "training_plans",
        "planning_brief",
    ),
    "adjust_week": (
        "durable_profile",
        "target_competitions",
        "planning_brief",
        "local_planned_workouts",
        "daily_planning_context",
        "recovery",
        "local_feedback",
    ),
    # The race's own facts come from race_readiness.
    "race": ("durable_profile", "target_competitions", "recovery"),
    # What needs attention comes from briefing; the profile and races orient.
    "briefing": ("durable_profile", "target_competitions"),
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
    "progress_review": (
        "get_training_report with start, days or since_last_test (block_review) "
        "for another block, and sections progress, power_profiles, season or "
        "comparisons; list_change_history for every profile and zone edit; "
        "read_nutrition with energy true for the energy window_basis"
    ),
    "adjust_week": (
        "get_training_report (report or progress, days 7, start) for another "
        "week; read_training_state for revisions before a plan change; "
        "list_workout_library for templates; a unit without description or "
        "strength_structure takes it from facts.templates[template_id]; "
        "daily_planning_sources names where the day rows' values come from"
    ),
    "race": (
        "list_competitions for every competition and its id; get_training_report "
        "with sections season or power_profiles for the preparation weeks and "
        "the model fits; list_planned_workouts for the taper's units; "
        "read_coach_context with current_performance for every Garmin value"
    ),
    "briefing": (
        "each item's read names the tool that reads more; a count is as of today, "
        "samples are at most 5; session_analysis is not covered: read the "
        "session with get_activity_details"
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
                    "session); meals: the day (none: today; tomorrow carries its expected "
                    "energy, carbohydrate range and fuelling); checkin: today only; "
                    "week_planning: any day of the week (none: next Monday's "
                    "week), whose planned units it lists; its other context is as "
                    "of today; adjust_week: a day of the current week only; "
                    "progress_review, race, briefing: none."
                ),
            },
            "competition_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200,
                "description": (
                    "race: the competition (list_competitions; none: the next "
                    "A race, else the next event)."
                ),
            },
            "days": {
                "type": "integer",
                "enum": list(REVIEW_DAYS),
                "description": (
                    "progress_review: the whole weeks to review in days "
                    "(default 28), ending with the last whole week."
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
    "diary, totals, energy and saved products), checkin (recovery, sleep, "
    "today's plan, recent feedback), progress_review (block review, records, "
    "threshold and power meter changes, body trend, control runs, energy, tests) or "
    "adjust_week (this week planned and done per day, recovery, check-ins, "
    "illness, free days, leg strength) or race (a competition's race plan with "
    "pacing and fuelling, weather, season phase, longest session against the "
    "race, taper, last comparable result, predictions by source) or briefing "
    "(what needs attention: sessions without feedback, missed or moved units, "
    "threshold offers and stale thresholds, infection hint, sync conflicts and "
    "failed jobs, units not pushed, incomplete products, "
    "maintenance due, grouped by the tab that shows them; start here when the athlete just says hello). "
    "Read-only; start every task with it."
)


def _read(
    reads: CoachReadToolService, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """One local read tool's result; a read the service does not know fails."""
    result = reads.execute(name, arguments)
    if result is None:
        raise AppError(503, "Der Kontext ist nicht lesbar.", reason="pack_unavailable")
    return result


def read_briefing(
    reads: CoachReadToolService, sources: BriefingSources, today: date
) -> dict[str, Any]:
    """The briefing over the Coach's local read tools: the pack and the Offen list."""
    return briefing(partial(_read, reads), sources, today)


def _planned_units(
    reads: CoachReadToolService, first: str, last: str
) -> list[dict[str, Any]]:
    """The future local planned units from ``first`` to ``last``."""
    planned = _read(
        reads, "list_planned_workouts", {"limit": COACH_TRAINING_CHANGE_LIMIT}
    )
    return [
        unit
        for unit in planned.get("local") or []
        if isinstance(unit, dict) and first <= str(unit.get("date") or "") <= last
    ]


def _report(reads: CoachReadToolService, section: str, **arguments: Any) -> Any:
    """One section of get_training_report, which reads progress and block_review
    alone; ``None`` when the report does not carry it."""
    return _read(
        reads, "get_training_report", {"sections": [section], **arguments}
    ).get(section)


def _lifted(context: dict[str, Any], key: str) -> Any:
    """``key`` of the planning brief, moved out of the context into the facts so
    a cut of the brief never takes it; None when the brief has none."""
    brief = context.get("planning_brief")
    return brief.pop(key, None) if isinstance(brief, dict) else None


def _records_since(records: Any, start: str) -> Any:
    """The all-time records whose day is in the review: the bests and the
    longest, farthest and highest efforts that were set from ``start`` on."""
    window: Any = records.get("all_time") if isinstance(records, dict) else None
    if not isinstance(window, dict) or window.get("status") in {"pending", "failed"}:
        return records  # not built yet: unknown, never "no record"
    running: Any = window.get("running") or {}
    entries = [
        *(window.get("power") or []),
        *(running.get("speed") or []),
        *(running.get("distance") or []),
        *(window.get("activity_records") or []),
    ]
    return {
        "since": start,
        "set_in_period": [
            entry
            for entry in entries
            if isinstance(entry, dict)
            and entry.get("status") == "ok"
            and str(entry.get("date") or "") >= start
        ],
        "stale": window.get("stale"),
    }


def _threshold_changes(changes: Any, start: str) -> list[dict[str, Any]]:
    """The change-history rows since ``start`` that changed a threshold or zone;
    the history names the fields, not their values."""
    rows = []
    for change in changes if isinstance(changes, list) else ():
        day = str(change.get("created_at") or "")[:10]
        fields = sorted((change.get("diff") or {}).get("fields") or {})
        if day < start or not (
            change.get("entity_type") in _THRESHOLD_ENTITIES
            or (
                change.get("entity_type") == "profile"
                and any(f.startswith(_THRESHOLD_PROFILE_FIELDS) for f in fields)
            )
        ):
            continue
        rows.append(
            {
                "date": day,
                "entity_type": change.get("entity_type"),
                "entity_id": change.get("entity_id"),
                "action": change.get("action"),
                "source": change.get("source"),
                "fields": fields,
            }
        )
    return rows


def _free_days(
    rows: Any, done: set[str], first: date, last: date
) -> list[dict[str, Any]]:
    """The days from ``first`` to ``last`` with no planned unit, no completed
    session and no no-training marker, with their other markers. A day without
    a row has nothing recorded."""
    by_day = {
        str(row.get("date")): row
        for row in (rows if isinstance(rows, list) else ())
        if isinstance(row, dict)
    }
    free = []
    for offset in range((last - first).days + 1):
        day = (first + timedelta(days=offset)).isoformat()
        row = by_day.get(day, {})
        if row.get("planned") or row.get("no_training") or day in done:
            continue
        free.append({"date": day, "markers": [m for m in _DAY_MARKERS if row.get(m)]})
    return free


class McpContextPacks:
    """Build the context pack of one task from the local read tools."""

    def __init__(
        self,
        read_tools: Callable[[], CoachReadToolService],
        today: Callable[[], date],
        race_plan: Callable[[str], dict[str, Any] | None] | None = None,
        race_results: Callable[[list[dict[str, Any]]], list[dict[str, Any]]]
        | None = None,
        briefing_sources: BriefingSources | None = None,
    ) -> None:
        self._read_tools = read_tools
        self._today = today
        self._race_plan = race_plan
        self._race_results = race_results
        self._briefing_sources = briefing_sources

    def build(self, arguments: dict[str, Any]) -> dict[str, Any]:
        task = arguments.get("task")
        if task not in TASKS:
            raise AppError(400, "Unbekannte Aufgabe.", reason="unknown_pack")
        reads = self._read_tools()
        day = self._day(arguments.get("date"))
        context: dict[str, Any] | None = None
        if task in {"progress_review", "adjust_week"}:
            # Their facts lift a part out of the planning brief, so it is read first.
            _, context = reads.context_sections(list(_CONTEXT[task]))
            facts = (
                self._progress_review(reads, arguments.get("days"), context)
                if task == "progress_review"
                else self._adjust_week(reads, day, context)
            )
        elif task == "session_analysis":
            facts = self._session(reads, arguments)
            if "session" not in facts:
                # Ambiguous or not found: the candidates to ask about.
                return {"ok": True, "pack": task, "pack_version": PACK_VERSION, **facts}
        elif task == "meals":
            facts = self._meals(reads, day or self._today())
        elif task == "week_planning":
            facts = {"week": self._week(reads, day)}
        elif task in {"race", "briefing"}:
            facts = self._owned_facts(reads, task, arguments)
        else:
            # A check-in is about today; its recovery and plan are today's.
            if day not in (None, self._today()):
                raise AppError(
                    400,
                    "Der Check-in-Kontext gilt nur für heute.",
                    reason="invalid_pack_request",
                )
            facts = {"day": self._today().isoformat()}
        if context is None:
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

    def _energy(self, reads: CoachReadToolService, day: date) -> dict[str, Any]:
        """The energy view of ``day``, or for tomorrow its expected part (#4591);
        its window_basis (12 windows) stays with read_nutrition."""
        today = self._today()
        asked = day if day == today + timedelta(days=1) else min(day, today)
        energy = _read(
            reads, "read_nutrition", {"energy": True, "date": asked.isoformat()}
        )
        if isinstance(energy.get("energy"), dict):
            energy = {
                **energy,
                "energy": {
                    k: v for k, v in energy["energy"].items() if k != "window_basis"
                },
            }
        return energy

    def _meals(self, reads: CoachReadToolService, day: date) -> dict[str, Any]:
        return {
            "diary": _without_products(
                _read(reads, "read_nutrition", {"date": day.isoformat()})
            ),
            "energy": self._energy(reads, day),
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
        return {
            "start": first,
            "end": last,
            "planned_units": _planned_units(reads, first, last),
            # Planned versus done, intensity and key sessions of the last
            # 4 whole weeks, the base the next week builds on.
            "recent_block": _read(
                reads, "get_training_report", {"sections": ["block_review"]}
            ).get("block_review"),
        }

    def race_readiness(self, competition_id: Any) -> dict[str, Any]:
        """The readiness facts the race pack and the readiness card share."""
        return self._race(self._read_tools(), competition_id)

    def _race(self, reads: CoachReadToolService, competition_id: Any) -> dict[str, Any]:
        """The readiness facts of one competition (planning.race_readiness)."""
        if self._race_plan is None or self._race_results is None:
            raise AppError(
                503, "Der Wettkampfkontext ist nicht lesbar.", reason="pack_unavailable"
            )
        if competition_id is not None and not isinstance(competition_id, str):
            raise AppError(
                400, "Die Wettkampf-ID ist ungültig.", reason="invalid_pack_request"
            )
        return race_readiness(
            partial(_read, reads),
            self._race_plan,
            self._race_results,
            self._today(),
            competition_id,
        )

    def _owned_facts(
        self, reads: CoachReadToolService, task: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """The facts of a task whose own owner assembles them."""
        if task == "race":
            return self._race(reads, arguments.get("competition_id"))
        return self._briefing(reads)

    def _briefing(self, reads: CoachReadToolService) -> dict[str, Any]:
        """The open items of every kind, one part each (performance.briefing)."""
        if self._briefing_sources is None:
            raise AppError(
                503, "Die Übersicht ist nicht lesbar.", reason="pack_unavailable"
            )
        found = read_briefing(reads, self._briefing_sources, self._today())
        return {
            "open_kinds": found["open_kinds"],
            "tabs": found["tabs"],
            **found["items"],
        }

    def _progress_review(
        self, reads: CoachReadToolService, days: Any, context: dict[str, Any]
    ) -> dict[str, Any]:
        """The block review and what moved in its period: records, threshold
        and power meter changes, the body, the energy and the tests."""
        days = 28 if days is None else days
        if days not in REVIEW_DAYS:
            raise AppError(
                400, "Der Zeitraum ist ungültig.", reason="invalid_pack_request"
            )
        today = self._today()
        review = _report(reads, "block_review", days=days)
        start = str(
            (review.get("start") if isinstance(review, dict) else None)
            or (today - timedelta(days=today.weekday() + days)).isoformat()
        )
        profiles = _report(reads, "power_profiles")
        meters = (
            profiles.get("power_meter_changes") if isinstance(profiles, dict) else None
        )
        changes = _read(reads, "list_change_history", {"limit": 500}).get("changes")
        return {
            "period": {"start": start, "days": days},
            "block_review": review,
            # Dates of the records that fall in the period; all-time otherwise.
            "records_set": _records_since(_report(reads, "records"), start),
            "threshold_changes": _threshold_changes(changes, start),
            "power_meter_changes": [
                change
                for change in meters
                if isinstance(change, dict) and str(change.get("date")) >= start
            ]
            if isinstance(meters, list)
            else None,
            "body": _report(reads, "body_history"),
            "control_runs": _report(reads, "control_runs"),
            # The latest 28-day window: its deficit, availability and loss rate.
            "energy": self._energy(reads, today - timedelta(days=1)),
            "tests": _lifted(context, "last_tests"),
        }

    def _adjust_week(
        self,
        reads: CoachReadToolService,
        day: date | None,
        context: dict[str, Any],
    ) -> dict[str, Any]:
        """The current week: planned units and what was done per day, the
        plan's compliance, check-ins and illness, free days and leg strength."""
        today = self._today()
        monday = today - timedelta(days=today.weekday())
        if day is not None and day - timedelta(days=day.weekday()) != monday:
            raise AppError(
                400,
                "Der Wochenkontext gilt nur für die laufende Woche.",
                reason="invalid_pack_request",
            )
        sunday = monday + timedelta(days=6)
        report = _report(reads, "report", days=7)
        report = (
            {key: report[key] for key in _REPORT_KEYS if key in report}
            if isinstance(report, dict)
            else report
        )
        done = {
            str(row.get("date"))
            for row in (report or {}).get("daily") or []
            if isinstance(row, dict) and row.get("activities")
        }
        return {
            "week": {
                "start": monday.isoformat(),
                "end": sunday.isoformat(),
                "free_days": _free_days(
                    context.get("daily_planning_context"), done, today, sunday
                ),
                "planned_units": _planned_units(
                    reads, monday.isoformat(), sunday.isoformat()
                ),
            },
            # Done per day, the plan's counts, check-ins with illness.
            "week_report": report,
            # Planned versus completed per sport.
            "plan_progress": _report(reads, "progress", days=7),
            "leg_strength": _lifted(context, "strength"),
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
