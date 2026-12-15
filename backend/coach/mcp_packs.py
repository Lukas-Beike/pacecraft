"""Task-keyed context packs for MCP clients (#4401, epic #4403 phase 2).

One read gives an MCP client the deterministic facts one coaching task needs,
computed by the app's own read services. Pacecraft keeps the meals pack
(#4866). A pack depends on no in-app Coach turn, no request classification and
no ``_request`` envelope; it is built from the same local reads the MCP read
tools serve, kept under the MCP result budget, and names the tools that read
more.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

from backend.coach.context import (
    bounded_coach_context_value,
    coach_context_json_size,
)
from backend.coach.read_tools import CoachReadToolService
from backend.errors import AppError

PACK_TOOL = "read_context_pack"
PACK_VERSION = 1
TASKS = ("meals", "weeks", "sources", "plan", "shopping")
PACK_CHARS = 58_000
# Coaching context sections per task, read through read_coach_context.
_CONTEXT = {
    "meals": ("durable_profile", "body", "nutrition_products"),
    "weeks": ("durable_profile", "body"),
    "sources": ("durable_profile",),
    "plan": ("durable_profile", "nutrition_products"),
    "shopping": ("durable_profile",),
}
_MORE = {
    "meals": (
        "read_nutrition with start and end for a range; read_nutrition with "
        "energy true for the energy window_basis; lookup_food and "
        "calculate_food_nutrition (Schreibend) for new foods"
    ),
    "weeks": (
        "read_nutrition with start and end for the days of a week (31 days at "
        "most); read_context_pack task meals for one day"
    ),
    "sources": (
        "read_nutrition with start and end for the meals of a range (31 days at "
        "most); read_context_pack task weeks for the weekly means"
    ),
    "plan": (
        "get_coaching_playbook kinds meal_planning and meal_planning_checks for "
        "the rules; "
        "check_meal_plan with date and items for the exact sums of a proposed "
        "day; read_nutrition with date for a day's entries and drafts"
    ),
    "shopping": (
        "read_context_pack task plan for the draft meals behind the list; "
        "read_nutrition with date for a day's drafts"
    ),
}
# The review of the last n closed days a task reads (#4914, #4924) and the key
# its facts carry.
type PeriodReview = Callable[[Any], dict[str, Any]]
_PERIOD_FACTS = {"weeks": "weekly", "sources": "sources"}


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
    return {
        "type": "object",
        "properties": {
            "task": {"type": "string", "enum": list(TASKS)},
            "date": {
                "type": "string",
                "pattern": "^\\d{4}-\\d{2}-\\d{2}$",
                "description": (
                    "meals: the day (none: today; tomorrow carries its expected "
                    "energy and carbohydrate range)."
                ),
            },
            "days": {
                "type": "integer",
                "enum": [28, 91, 182, 365],
                "description": (
                    "weeks, sources: the closed days before today (none: 365)."
                ),
            },
        },
        "required": ["task"],
        "additionalProperties": False,
    }


PACK_DESCRIPTION = (
    "Read the facts one task needs in one call, computed by Fuelcraft: meals "
    "(the day's diary, totals, energy, the last 7 days, the current body values "
    "and saved products), weeks (a block's calendar weeks up to 12 months: "
    "intake, own expenditure, balance, weight, body fat, energy availability, "
    "the period's deficit), sources (the top products of kcal, carbohydrate, "
    "protein, fibre and salt over up to 12 months) or plan (today to +7 days, "
    "+4 to +7 as a skeleton of dinners and pots: "
    "kcal target and "
    "carbohydrate, protein and fat ranges, the planned sessions with the "
    "carbohydrates before, during and after them, today's intake so far, each "
    "day's draft meals, the meals and foods eaten in the last 28 days by "
    "habit, the week's food groups against their floors, the saved "
    "meals, the favourites and what never to suggest, the cooked pots with "
    "what is left, the dinners and breakfasts "
    "before long sessions marked good and the saved week templates; "
    "check a proposal with check_meal_plan) or shopping (the shopping "
    "list of those draft meals: one row per product with its total amount and "
    "packages, rows without a product, the amount bought and open_amount "
    "still to buy, the package leftovers and what cooked pots cover). "
    "Read-only; "
    "start every task with it."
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
        weeks: PeriodReview | None = None,
        sources: PeriodReview | None = None,
        plan: Callable[[], dict[str, Any]] | None = None,
        shopping: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._read_tools = read_tools
        self._today = today
        self._reviews = {"weeks": weeks, "sources": sources}
        # The facts of today to today + 7: the meal plan (#4932) and the
        # shopping list of its drafts (#4933).
        self._ahead = {"plan": plan, "shopping": shopping}

    def build(self, arguments: dict[str, Any]) -> dict[str, Any]:
        task = arguments.get("task")
        review = self._reviews.get(task) if task in TASKS else None
        ahead = self._ahead.get(task) if task in TASKS else None
        missing = review is None and ahead is None
        if task not in TASKS or (task != "meals" and missing):
            raise AppError(400, "Unbekannte Aufgabe.", reason="unknown_pack")
        reads = self._read_tools()
        if review is not None:
            facts = {_PERIOD_FACTS[task]: review(arguments.get("days", 365))}
        elif ahead is not None:
            # Days, usual and saved meals are parts of their own, so the
            # budget cuts the longest first.
            facts = ahead()
        else:
            facts = self._meals(
                reads, self._day(arguments.get("date")) or self._today()
            )
        _, context = reads.context_sections(list(_CONTEXT[task]))
        return self._packed(task, facts, context)

    def _packed(
        self, task: str, facts: dict[str, Any], context: dict[str, Any]
    ) -> dict[str, Any]:
        """The pack every part fitted to the pack budget (truncated before
        omitted) and the cuts named in ``projection``. Fact keys and context
        sections are different names."""
        parts = {**facts, **context}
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

    def _day(self, value: Any) -> date | None:
        if value is None:
            return None
        try:
            return date.fromisoformat(str(value))
        except ValueError:
            raise AppError(
                400, "Das Datum muss JJJJ-MM-TT sein.", reason="invalid_pack_request"
            ) from None
