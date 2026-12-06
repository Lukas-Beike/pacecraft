"""What needs the athlete's attention, without a model (#4585).

One read for the MCP ``briefing`` context pack and the app's "Offen" list: per
kind of open item its count, a few sample identifiers, the read tool that
reads more and the screen that owns it. Every kind is answered by a source
that already exists (feedback, the week's plan review, threshold offers and
staleness, the infection hint, sync state, push state, the product catalogue,
the energy view, equipment); a kind that no source answers says so
(``not_covered``) and a source that fails says ``unavailable``. Nothing is
estimated, written or sent.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Final

from backend.canonical.vocabulary import ProviderId
from backend.errors import AppError
from backend.performance.threshold_staleness import REASON_STALE

# One local read tool: its name and arguments, its result.
ReadTool = Callable[[str, dict[str, Any]], dict[str, Any]]
# Sessions without feedback count from this many days back, today included.
FEEDBACK_DAYS: Final = 7
# The units a Garmin push covers (the app sends the next 14 days).
PUSH_DAYS: Final = 14
SAMPLES: Final = 5
_PLAN_SCREEN: Final = "#plan/overview"
_SEASON_SCREEN: Final = "#plan/season"
# list_incomplete_nutrition_products answers at most this many products.
PRODUCT_LIMIT: Final = 50
_MOVED_FIELDS: Final = frozenset({"date", "starts_at_local"})
# A window without an estimate for want of weigh-ins (not of logged meals).
_WEIGHIN_GAPS: Final = frozenset({"weighins", "weight_span"})
# The only reason of ``skinfold_missing`` that is a measurement gap: a skinfold was
# recorded once and the newest is too old (athlete: none ever recorded is no gap).
_SKINFOLD_GAP: Final = "skinfold_too_old"
NOT_COVERED_ANALYSIS: Final = (
    "No source lists which sessions lack an analysis; read the session with "
    "get_activity_details."
)
KINDS: Final = (
    "sessions_without_feedback",
    "session_analysis",
    "missed_units",
    "moved_units",
    "threshold_offers",
    "stale_thresholds",
    "infection_hint",
    "sync_conflicts",
    "failed_jobs",
    "units_not_pushed",
    "incomplete_products",
    "energy_gaps",
    "maintenance_due",
)


@dataclass(frozen=True)
class BriefingSources:
    """The owners' reads the briefing asks; each takes no argument but the day."""

    unrated_sessions: Callable[[date], list[str]]
    week_plan: Callable[[], dict[str, Any]]
    threshold_offers: Callable[[], list[dict[str, Any]]]
    threshold_warnings: Callable[[], dict[str, Any] | None]
    infection_hint: Callable[[], dict[str, Any] | None]
    sync_jobs: Callable[[], list[dict[str, Any]]]
    planned_units: Callable[[], list[dict[str, Any]]]
    equipment: Callable[[], dict[str, Any]]
    # Told each result, for the diagnostics' counts per kind (#4678).
    recorded: Callable[[dict[str, Any]], None] | None = None


def _item(
    count: int,
    samples: Sequence[Any],
    read: str,
    screen: str,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "status": "ok",
        "count": count,
        "samples": list(samples)[:SAMPLES],
        "read": read,
        "screen": screen,
        **extra,
    }


def briefing(read: ReadTool, sources: BriefingSources, today: date) -> dict[str, Any]:
    """The open items of every kind as of ``today``, and how many kinds are open."""
    try:
        units: list[dict[str, Any]] | None = sources.planned_units()
    except AppError:
        units = None
    builders: dict[str, Callable[[], dict[str, Any]]] = {
        "sessions_without_feedback": lambda: _unrated(sources, today),
        "session_analysis": lambda: {
            "status": "not_covered",
            "reason": NOT_COVERED_ANALYSIS,
        },
        "missed_units": lambda: _missed(sources),
        "moved_units": lambda: _moved(read, today),
        "threshold_offers": lambda: _offers(sources),
        "stale_thresholds": lambda: _stale(sources),
        "infection_hint": lambda: _hint(sources),
        "sync_conflicts": lambda: _conflicts(read, units),
        "failed_jobs": lambda: _failed_jobs(sources),
        "units_not_pushed": lambda: _not_pushed(units, today),
        "incomplete_products": lambda: _products(read),
        "energy_gaps": lambda: _energy_gaps(read, today),
        "maintenance_due": lambda: _maintenance(sources),
    }
    items = {kind: _answered(builders[kind]) for kind in KINDS}
    found = {
        "as_of": today.isoformat(),
        "open_kinds": [
            kind for kind, item in items.items() if (item.get("count") or 0) > 0
        ],
        "items": items,
    }
    if sources.recorded:
        sources.recorded(found)
    return found


def _answered(source: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """The item, or ``unavailable`` when its source cannot be read."""
    try:
        return source()
    except AppError:
        return {"status": "unavailable"}


def _unrated(sources: BriefingSources, today: date) -> dict[str, Any]:
    ids = [
        session
        for offset in range(FEEDBACK_DAYS)
        for session in sources.unrated_sessions(today - timedelta(days=offset))
    ]
    return _item(
        len(ids),
        ids,
        "get_activity_details with activity_id; save feedback in the app",
        _PLAN_SCREEN,
        days=FEEDBACK_DAYS,
    )


def _missed(sources: BriefingSources) -> dict[str, Any]:
    missed = sources.week_plan().get("missed_units") or []
    return _item(
        len(missed),
        missed,
        "get_training_report with sections report and days 7",
        _PLAN_SCREEN,
    )


def _moved(read: ReadTool, today: date) -> dict[str, Any]:
    """Planned units whose day or start was changed since this week's Monday."""
    monday = (today - timedelta(days=today.weekday())).isoformat()
    moved: dict[str, dict[str, Any]] = {}
    for change in read("list_change_history", {"limit": 500}).get("changes") or []:
        fields = (change.get("diff") or {}).get("fields") or {}
        day = str(change.get("created_at") or "")[:10]
        if (
            change.get("entity_type") == "planned_unit"
            and change.get("action") == "update"
            and day >= monday
            and _MOVED_FIELDS & set(fields)
        ):
            moved.setdefault(
                str(change.get("entity_id")),
                {"unit_id": change.get("entity_id"), "changed_on": day},
            )
    return _item(
        len(moved),
        list(moved.values()),
        "list_change_history",
        _PLAN_SCREEN,
        since=monday,
    )


def _offers(sources: BriefingSources) -> dict[str, Any]:
    offers = sources.threshold_offers()
    return _item(
        len(offers),
        [
            {key: offer.get(key) for key in ("key", "sport", "source", "newest")}
            for offer in offers
        ],
        "read_coach_context with current_performance (threshold_offers)",
        "#more/profile",
    )


def _stale(sources: BriefingSources) -> dict[str, Any]:
    warnings = sources.threshold_warnings() or {}
    stale = [
        {key: item.get(key) for key in ("metric", "sport", "dated_on", "age_days")}
        for item in warnings.get("items") or []
        if item.get("reason") == REASON_STALE
    ]
    return _item(
        len(stale),
        stale,
        "read_coach_context with current_performance (thresholds)",
        "#more/profile",
    )


def _hint(sources: BriefingSources) -> dict[str, Any]:
    hint = sources.infection_hint()
    return _item(
        1 if hint else 0,
        [{"as_of": hint.get("as_of"), "status": hint.get("status")}] if hint else [],
        "read_coach_context with daily_planning_context (infection_hint)",
        _PLAN_SCREEN,
    )


def _conflicts(read: ReadTool, units: list[dict[str, Any]] | None) -> dict[str, Any]:
    competitions = [
        {"kind": "competition", "id": row.get("id"), "name": row.get("name")}
        for row in read("list_competitions", {}).get("competitions") or []
        if row.get("sync_state") == "conflict"
    ]
    # Without the units the known competition conflicts are a lower bound, never zero.
    if units is None:
        if not competitions:
            return {"status": "unavailable"}
        return _item(
            len(competitions),
            competitions,
            "list_competitions, list_planned_workouts",
            _SEASON_SCREEN,
            at_least=True,
            units="unavailable",
        )
    local = [
        {"kind": "planned_unit", "id": unit.get("id"), "date": unit.get("date")}
        for unit in units
        if unit.get("sync_status") == "conflict"
    ]
    return _item(
        len(competitions) + len(local),
        [*competitions, *local],
        "list_competitions, list_planned_workouts",
        # A competition's conflict is resolved under Wettkämpfe, a unit's in the calendar.
        _PLAN_SCREEN if local or not competitions else _SEASON_SCREEN,
    )


def _failed_jobs(sources: BriefingSources) -> dict[str, Any]:
    """The newest job of each provider and type, when it failed."""
    newest: dict[tuple[Any, Any], dict[str, Any]] = {}
    for job in sources.sync_jobs():
        newest.setdefault((job.get("provider"), job.get("type")), job)
    failed = [
        {key: job.get(key) for key in ("id", "provider", "type", "finished_at")}
        for job in newest.values()
        if job.get("status") == "failed"
    ]
    # The sync state of each provider is shown under Anbindungen, not Betrieb.
    return _item(len(failed), failed, "get_sync_job", "#more/connections")


def _not_pushed(units: list[dict[str, Any]] | None, today: date) -> dict[str, Any]:
    """Units of the next 14 days Garmin still waits for."""
    if units is None:
        return {"status": "unavailable"}
    last = (today + timedelta(days=PUSH_DAYS - 1)).isoformat()
    target = ProviderId.GARMIN.value
    waiting = [
        {
            "id": unit.get("id"),
            "date": unit.get("date"),
            "blocked": (unit.get("push_blocked") or {}).get(target),
        }
        for unit in units
        if today.isoformat() <= str(unit.get("date") or "")[:10] <= last
        and (unit.get("push_pending") or {}).get(target)
    ]
    return _item(
        len(waiting),
        waiting,
        "list_planned_workouts",
        _PLAN_SCREEN,
        days=PUSH_DAYS,
    )


def _products(read: ReadTool) -> dict[str, Any]:
    found = read("list_incomplete_nutrition_products", {}).get("products") or []
    return _item(
        len(found),
        [
            {key: row.get(key) for key in ("id", "name", "missing_fields")}
            for row in found
        ],
        "list_incomplete_nutrition_products",
        "#nutrition/products",
        at_least=len(found) >= PRODUCT_LIMIT,
    )


def _energy_gaps(read: ReadTool, today: date) -> dict[str, Any]:
    """Weigh-in gaps of the energy view's windows, and a recorded skinfold gone stale."""
    energy = read(
        "read_nutrition",
        {"energy": True, "date": (today - timedelta(days=1)).isoformat()},
    ).get("energy")
    if not isinstance(energy, dict):
        return {"status": "unavailable"}
    gaps: list[dict[str, Any]] = [
        {"gap": "weigh_ins", "window_end": window.get("end"), "reason": reason}
        for window in energy.get("window_basis") or []
        if (reason := window.get("insufficient")) in _WEIGHIN_GAPS
    ]
    if energy.get("skinfold_missing") == _SKINFOLD_GAP:
        gaps.append({"gap": "skinfold", "reason": _SKINFOLD_GAP})
    return _item(
        len(gaps),
        gaps,
        "read_nutrition with energy true",
        "#nutrition/body",
        windows=len(energy.get("window_basis") or []),
    )


def _maintenance(sources: BriefingSources) -> dict[str, Any]:
    due = [
        {"id": item.get("id"), "name": item.get("name")}
        for item in sources.equipment().get("items") or []
        if item.get("status") == "active"
        and (item.get("usage") or {}).get("maintenance_due") is True
    ]
    return _item(len(due), due, "read_training_records", "#more/equipment")
