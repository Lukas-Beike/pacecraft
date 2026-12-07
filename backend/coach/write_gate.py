"""The write gate of MCP writes: one authority model, the credential scope.

An MCP credential is either "Lesend" (read) or "Schreibend" (``full``, the only
writing level since #4519). The gate decides a call from that scope and the
deterministic guards below alone, and denies whatever it does not name:

- Lesend: every write is denied (``mcp_scope_denied``).
- Schreibend: a tool's MCP scope must offer it, and its impact is decided by
  ``MCP_FULL_ALLOWED`` (bulk changes, approvals, bounded syncs, a normal
  refresh), ``MCP_FULL_DELETES`` (the named removing pairs) and
  ``MCP_FULL_ILLNESS_ACTIONS``. A delete, archive or whole-plan change that no
  table names, a remote write of a tool that is not allowed one, a full
  resync and a Garmin push without entries are denied unconditionally;
  nothing is confirmed by a model or by an athlete's wording.

Per turn, 25 allowed writes (``WRITE_CAP``) and 7 counted records
(``BULK_THRESHOLD``) bound the calls; the budgets across turns, the rolling
24-hour caps, receipts and the whole-turn undo stay with the MCP write service.
Inputs are plain values; the module imports nothing from ``server.py`` or other
backend packages except the stdlib-only vocabulary and tool specs
(``backend/coach/tool_specs.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from backend.coach.tool_specs import (
    APPROVAL_TOOLS,
    BODY,
    BULK_FROM,
    CHECKIN,
    COMPETITION,
    DELETE_TOOLS,
    DISTINCT_RECORD_TOOLS,
    MCP_FULL,
    MCP_SCOPES,
    NO_RECORD_TOOLS,
    NUTRITION,
    PLAN_CHECKED_TOOLS,
    PLANNING,
    PROFILE,
    RECORD_LISTS,
    REMOTE_GARMIN,
    REMOTE_INTERVALS,
    TOOL_DOMAIN,
    UNDO,
    UNGATED_TOOLS,
    WHOLE_PLAN_TOOLS,
)

REMOTE_WAHOO = "remote_wahoo"
REMOTE_DOMAINS = frozenset({REMOTE_INTERVALS, REMOTE_GARMIN, REMOTE_WAHOO})

DOMAINS = frozenset(
    {PLANNING, PROFILE, COMPETITION, CHECKIN, NUTRITION, BODY, UNDO, *REMOTE_DOMAINS}
)

# Each remote domain denies with its own reason, so logs and receipts name the
# provider the call targeted.
REMOTE_INTERVALS_DENIAL = "remote_not_requested"
REMOTE_GARMIN_DENIAL = "remote_garmin_not_requested"

DELETE = "delete"
BULK = "bulk"
APPROVAL = "approval"
REMOTE = "remote"
REFRESH = "refresh"
# What a full MCP credential may confirm, by tool name (#4402): a tool not named
# here confirms no bulk change, approval or remote write, so a tool added later
# stays denied until it is reviewed. A delete or archive is confirmed only as
# MCP_FULL_DELETES names it (#4432); a remote tool's bounds are checked against
# stored state before it is queued.
MCP_FULL_ALLOWED: dict[str, frozenset[str]] = {
    **dict.fromkeys(
        ("start_intervals_plan_sync", "sync_competitions", "push_strength_to_garmin"),
        frozenset({REMOTE}),
    ),
    # A normal refresh; a full resync stays the athlete's own (#3960).
    "start_provider_refresh": frozenset({REFRESH}),
    **dict.fromkeys(
        (
            "stage_training_plan",
            "commit_training_plan",
            "replace_training_plan",
            "apply_training_patch",
            "apply_workout_library_plan",
            "update_training_plan",
        ),
        frozenset({BULK}),
    ),
    # Its illness pause sync to Intervals.icu is a remote sync (#4432).
    "apply_adaptive_replan": frozenset({APPROVAL, REMOTE}),
    # Two or more products at once: one capped bulk with an undo snapshot (#4595).
    "fill_nutrition_product_gaps": frozenset({BULK}),
}
# The actions of a multi-action tool a full credential may name (#4595): any
# other action, a new one included, is denied.
MCP_FULL_ACTIONS: dict[str, frozenset[str]] = {
    "manage_nutrition_products": frozenset({"favorite"}),
}
# The illness decisions a full credential may name with illness_action, per
# tool (#4432); the MCP write path derives each from the stored state.
MCP_FULL_ILLNESS_ACTIONS: dict[str, frozenset[str]] = {
    **dict.fromkeys(
        PLAN_CHECKED_TOOLS - {"apply_adaptive_replan"},
        frozenset({"override"}),
    ),
    "save_checkin": frozenset({"end", "shorten"}),
    "apply_adaptive_replan": frozenset({"end_pause", "approve_return"}),
}
# A full credential's plan sync names the units it sends: no all_pending sweep
# and no calendar repair (#4402).
MCP_SYNC_SCOPES = frozenset({"created", "selected"})
# A field a full credential may not leave null (#4596): null removes the stored
# calendar decision, and a series decision (series true) the occurrence
# decisions of its event; both stay in the app.
MCP_FULL_NO_CLEAR: dict[str, str] = {"classify_calendar_event": "impact"}
_PLAN_SCOPE = "training_plan:"
# The removing spellings a full credential may use, by tool (#4432): a delete
# change of a planned unit in a training patch, a library archive, a plan
# archived by its exact status, and the three delete tools. Every other spelling
# (a hard plan delete, a template delete, an alias, forget, cleanup, replace)
# stay denied for every scope, and a new tool or spelling is denied until it is
# named here.
MCP_FULL_DELETES: dict[str, frozenset[str]] = {
    "apply_training_patch": frozenset({"delete"}),
    "manage_training_templates": frozenset({"archive"}),
    "update_training_plan": frozenset({"archived"}),
    "delete_nutrition_entry": frozenset({"delete"}),
    "delete_nutrition_template": frozenset({"delete"}),
    "delete_competition": frozenset({"delete"}),
}

WRITE_CAP = 25
# More records than one week of daily sessions in a turn is a bulk change.
BULK_THRESHOLD = 7

_REMOVING_ACTIONS = frozenset({"archive", "delete"})
# Plan status spellings that archive: "archived" and the German alias that
# backend/planning/training_plans.py maps to it (TRAINING_PLAN_STATUS_ALIASES).
_ARCHIVED_STATUSES = frozenset({"archived", "archiviert"})


@dataclass
class TurnGateState:
    """Mutable per-turn state."""

    writes_count: int = 0
    records_count: int = 0
    # Records per tool, for a tool's own bulk threshold.
    tool_records: dict[str, int] = field(default_factory=dict)
    # The record ids a distinct-record tool already touched in the turn.
    tool_record_ids: dict[str, frozenset[str]] = field(default_factory=dict)


@dataclass(frozen=True)
class GateDecision:
    allowed: bool
    domain: str | None
    reason: str


def _remote_effect(arguments: Mapping[str, Any] | None) -> bool:
    if not isinstance(arguments, Mapping):
        return False
    request = arguments.get("_request")
    return arguments.get("sync_illness_to_intervals") is True or (
        isinstance(request, Mapping) and request.get("remote_write") is True
    )


def garmin_effects(arguments: Mapping[str, Any] | None) -> tuple[bool, bool]:
    """Whether the call removes and whether it uploads Garmin workouts."""
    entries = arguments.get("entries") if isinstance(arguments, Mapping) else None
    items = [entry for entry in entries or [] if isinstance(entry, Mapping)]
    removes = any(entry.get("remove") is True for entry in items)
    return removes, any(entry.get("remove") is not True for entry in items)


def _items(arguments: Mapping[str, Any], key: str) -> list[Any]:
    value = arguments.get(key)
    return value if isinstance(value, list) else []


def record_count(tool_name: str, arguments: Mapping[str, Any] | None) -> int:
    """Records a call touches, judged from its arguments before it runs."""
    if tool_name in NO_RECORD_TOOLS:
        return 0
    keys = RECORD_LISTS.get(tool_name)
    if keys is None or not isinstance(arguments, Mapping):
        return 1
    if tool_name in DISTINCT_RECORD_TOOLS:
        return _new_records(tool_name, arguments, frozenset())
    return max(1, sum(len(_items(arguments, key)) for key in keys))


def _record_keys(
    tool_name: str, arguments: Mapping[str, Any] | None
) -> tuple[frozenset[str], int]:
    """The record ids a call names, and how many items name no id."""
    items = (
        [
            item
            for key in RECORD_LISTS.get(tool_name, ())
            for item in _items(arguments, key)
        ]
        if isinstance(arguments, Mapping)
        else []
    )
    ids = [
        str(item["id"])
        for item in items
        if isinstance(item, Mapping) and item.get("id") not in (None, "")
    ]
    return frozenset(ids), len(items) - len(ids)


def record_ids(tool_name: str, arguments: Mapping[str, Any] | None) -> frozenset[str]:
    """The record ids a call names, as the receipt keeps them."""
    return _record_keys(tool_name, arguments)[0]


def _canonical(value: Any) -> str:
    """Spell action and status values as the record handlers read them."""
    return str(value or "").strip().casefold()


def _removes_records(tool_name: str, arguments: Mapping[str, Any] | None) -> bool:
    if tool_name in DELETE_TOOLS:
        return True
    if not isinstance(arguments, Mapping):
        return False
    # Replacing a day's entered weight or body fat removes the old value (#3640).
    # So does replacing a measured or entered threshold (#3956) or a day's
    # skinfold measurement (#3959).
    if tool_name in {"save_body_entry", "save_zones", "save_skinfolds"}:
        return arguments.get("replace") is True
    # Archiving, forgetting or cleaning up products removes them (#3958).
    if tool_name == "manage_nutrition_products":
        return _payload_action(arguments) in {"archive", "forget", "cleanup"}
    if tool_name in {"save_equipment", "update_training_plan"}:
        payload = arguments.get("payload")
        return isinstance(payload, Mapping) and (
            _canonical(payload.get("action")) == DELETE
            or _canonical(payload.get("status")) in _ARCHIVED_STATUSES
        )
    return any(
        isinstance(item, Mapping)
        and _canonical(item.get("action")) in _REMOVING_ACTIONS
        for key in RECORD_LISTS.get(tool_name, ())
        for item in _items(arguments, key)
    )


def _payload_action(arguments: Mapping[str, Any] | None) -> str:
    payload = arguments.get("payload") if isinstance(arguments, Mapping) else None
    return _canonical(payload.get("action")) if isinstance(payload, Mapping) else ""


def _new_records(
    tool_name: str, arguments: Mapping[str, Any] | None, seen_ids: frozenset[str]
) -> int:
    """Records a call adds; a distinct-record tool skips ids already touched.

    An item without an id is always a record of its own; a call naming only
    touched ids adds none, any other call at least one.
    """
    if tool_name not in DISTINCT_RECORD_TOOLS:
        return record_count(tool_name, arguments)
    ids, anonymous = _record_keys(tool_name, arguments)
    added = len(ids - seen_ids) + anonymous
    return added if added or ids else 1


def count_records(
    state: TurnGateState, tool_name: str, records: int, ids: frozenset[str]
) -> None:
    """Add a call's records to the turn: live, and again when a turn resumes."""
    state.records_count += records
    state.tool_records[tool_name] = state.tool_records.get(tool_name, 0) + records
    if tool_name in DISTINCT_RECORD_TOOLS:
        state.tool_record_ids[tool_name] = (
            state.tool_record_ids.get(tool_name, frozenset()) | ids
        )


def resumed_records(
    state: TurnGateState, tool_name: str, stored: int, ids: frozenset[str]
) -> int:
    """Records an earlier call of a resumed turn adds, counted as it was live."""
    if tool_name not in DISTINCT_RECORD_TOOLS or not ids:
        return stored
    anonymous = max(0, stored - len(ids))
    return len(ids - state.tool_record_ids.get(tool_name, frozenset())) + anonymous


def call_impact(
    tool_name: str,
    arguments: Mapping[str, Any] | None,
    records_so_far: int = 0,
    tool_records_so_far: int = 0,
    seen_ids: frozenset[str] = frozenset(),
) -> frozenset[str]:
    """The high-impact kinds of one local call: ``delete`` and/or ``bulk``.

    ``tool_records_so_far`` counts the records this tool already touched in the
    turn, for a tool that counts as bulk from fewer records than the rest;
    ``seen_ids`` are those records, which a distinct-record tool counts once.
    """
    impact = set()
    if _removes_records(tool_name, arguments):
        impact.add(DELETE)
    records = _new_records(tool_name, arguments, seen_ids)
    # A tool may count as bulk from fewer records than the general threshold.
    bulk_from = BULK_FROM.get(tool_name)
    if (
        tool_name in WHOLE_PLAN_TOOLS
        # A product clean-up removes many products at once (#3958).
        or (
            tool_name == "manage_nutrition_products"
            and _payload_action(arguments) == "cleanup"
        )
        or (records and records_so_far + records > BULK_THRESHOLD)
        or (bulk_from and tool_records_so_far + records >= bulk_from)
    ):
        impact.add(BULK)
    return frozenset(impact)


def _named_plans(arguments: Mapping[str, Any] | None) -> list[str]:
    request = arguments.get("_request") if isinstance(arguments, Mapping) else None
    scope = request.get("scope") if isinstance(request, Mapping) else None
    return [
        token
        for token in (scope if isinstance(scope, list) else [])
        # A token names a plan only with a non-empty id (Gitar on #4419).
        if isinstance(token, str)
        and token.startswith(_PLAN_SCOPE)
        and token.removeprefix(_PLAN_SCOPE).strip()
    ]


def _mcp_full_denial(
    tool_name: str, impact: frozenset[str], arguments: Mapping[str, Any] | None
) -> str | None:
    """Decide a full MCP call's high-impact kinds by ``MCP_FULL_ALLOWED`` (#4402).

    A replace names exactly one plan: the one superseded plan it may archive;
    a plan sync names its units.
    """
    allowed = MCP_FULL_ALLOWED.get(tool_name, frozenset())
    actions = MCP_FULL_ACTIONS.get(tool_name)
    if actions is not None and _payload_action(arguments) not in actions:
        return "impact_not_confirmed"
    if DELETE in impact and not _named_removal(tool_name, arguments):
        return "impact_not_confirmed"
    if BULK in impact and BULK not in allowed:
        return "impact_not_confirmed"
    if tool_name in APPROVAL_TOOLS and APPROVAL not in allowed:
        return "approval_not_confirmed"
    if tool_name == "replace_training_plan" and len(_named_plans(arguments)) != 1:
        return "impact_not_confirmed"
    if tool_name == "start_intervals_plan_sync" and not _names_its_units(arguments):
        return "mcp_sync_scope"
    return "impact_not_confirmed" if _clears_decisions(tool_name, arguments) else None


def _clears_decisions(tool_name: str, arguments: Mapping[str, Any] | None) -> bool:
    """Whether a full call would remove stored decisions (#4596): its field is
    null, or a series decision deletes the occurrence decisions of its event."""
    field = MCP_FULL_NO_CLEAR.get(tool_name)
    if field is None:
        return False
    values = arguments or {}
    return values.get(field) is None or values.get("series") is True


def _named_removal(tool_name: str, arguments: Mapping[str, Any] | None) -> bool:
    """Whether every removing spelling of a full call is a pair
    ``MCP_FULL_DELETES`` names (#4432)."""
    named = MCP_FULL_DELETES.get(tool_name, frozenset())
    if tool_name in DELETE_TOOLS:
        return DELETE in named
    values = arguments if isinstance(arguments, Mapping) else {}
    if tool_name == "update_training_plan":
        payload = values.get("payload")
        payload = payload if isinstance(payload, Mapping) else {}
        return _canonical(payload.get("action")) in {"", "update"} and (
            _canonical(payload.get("status")) in named
        )
    removing = [
        _canonical(item.get("action"))
        for key in RECORD_LISTS.get(tool_name, ())
        for item in _items(values, key)
        if isinstance(item, Mapping)
        and _canonical(item.get("action")) in _REMOVING_ACTIONS
    ]
    return bool(removing) and all(action in named for action in removing)


def _names_its_units(arguments: Mapping[str, Any] | None) -> bool:
    """Whether a plan sync is created or selected, never a repair (#4402)."""
    values = arguments if isinstance(arguments, Mapping) else {}
    request = values.get("_request")
    scope = request.get("sync_scope") if isinstance(request, Mapping) else None
    return scope in MCP_SYNC_SCOPES and values.get("repair") in (None, False)


def _check_provider_job(
    tool_name: str, arguments: Mapping[str, Any] | None
) -> GateDecision:
    """Ungated tools, except a full resync, which no MCP credential may start:
    it stays the athlete's own in the app (#3960)."""
    args = arguments if isinstance(arguments, Mapping) else {}
    if tool_name == "start_provider_refresh" and args.get("full_resync") is True:
        return GateDecision(False, None, "full_resync_not_requested")
    return GateDecision(True, None, "ok")


def _check_garmin_write(
    tool_name: str, state: TurnGateState, arguments: Mapping[str, Any] | None
) -> GateDecision:
    """Allow a Garmin push only for a tool ``MCP_FULL_ALLOWED`` names a remote
    write, with at least one upload or removal entry; its bounds are checked
    against stored state before it is queued."""
    if REMOTE not in MCP_FULL_ALLOWED.get(tool_name, frozenset()) or not any(
        garmin_effects(arguments)
    ):
        return GateDecision(False, REMOTE_GARMIN, REMOTE_GARMIN_DENIAL)
    state.writes_count += 1
    state.records_count += record_count(tool_name, arguments)
    return GateDecision(True, REMOTE_GARMIN, "ok")


def _records_and_impact(
    tool_name: str,
    arguments: Mapping[str, Any] | None,
    state: TurnGateState,
    domain: str,
) -> tuple[int, frozenset[str]]:
    """The records a call adds and its high-impact kinds; a full credential's
    own undo has neither (#4597)."""
    if domain == UNDO:
        return 0, frozenset()
    seen = state.tool_record_ids.get(tool_name, frozenset())
    records = _new_records(tool_name, arguments, seen)
    if domain == REMOTE_INTERVALS:
        return records, frozenset()
    return records, call_impact(
        tool_name,
        arguments,
        state.records_count,
        state.tool_records.get(tool_name, 0),
        seen,
    )


def _check(
    tool_name: str, state: TurnGateState, arguments: Mapping[str, Any] | None
) -> GateDecision:
    """A Schreibend call by its tool's domain, impact and tables."""
    if tool_name in UNGATED_TOOLS:
        return _check_provider_job(tool_name, arguments)
    domain = TOOL_DOMAIN.get(tool_name)
    if domain is None:
        return GateDecision(False, None, "unknown_tool")
    # An own undo is bounded by its domain's daily budget, not the turn's cap (#4597).
    if state.writes_count >= WRITE_CAP and domain != UNDO:
        return GateDecision(False, domain, "cap_exceeded")
    if domain == REMOTE_GARMIN:
        return _check_garmin_write(tool_name, state, arguments)
    # A remote write needs a tool MCP_FULL_ALLOWED names one; a flag on another
    # tool (``remote_write`` or the illness sync) never grants it (#4402).
    remote = domain == REMOTE_INTERVALS or _remote_effect(arguments)
    if remote and REMOTE not in MCP_FULL_ALLOWED.get(tool_name, frozenset()):
        return GateDecision(False, domain, REMOTE_INTERVALS_DENIAL)
    records, impact = _records_and_impact(tool_name, arguments, state, domain)
    denied = _mcp_full_denial(tool_name, impact, arguments)
    if denied:
        return GateDecision(False, domain, denied)
    state.writes_count += 1
    count_records(state, tool_name, records, record_ids(tool_name, arguments))
    return GateDecision(True, domain, "ok")


def check_write(
    tool_name: str,
    *,
    full: bool = False,
    state: TurnGateState | None = None,
    arguments: Mapping[str, Any] | None = None,
) -> GateDecision:
    """Allow a write tool call of an MCP credential by its scope.

    Only ``full is True`` is the Schreibend scope; any other value, a truthy
    one included, is the closed one and denies every write. An
    allowed call counts toward the per-turn cap and the bulk record count. A
    full call is denied last when the tool's MCP scope does not offer it,
    whatever allowed it before, so every earlier denial keeps its reason.
    """
    if full is not True:
        return GateDecision(False, TOOL_DOMAIN.get(tool_name), "mcp_scope_denied")
    state = state if state is not None else TurnGateState()
    counts = (
        state.writes_count,
        state.records_count,
        dict(state.tool_records),
        dict(state.tool_record_ids),
    )
    decision = _check(tool_name, state, arguments)
    if decision.allowed and MCP_SCOPES.get(tool_name) != MCP_FULL:
        (
            state.writes_count,
            state.records_count,
            state.tool_records,
            state.tool_record_ids,
        ) = counts
        return GateDecision(False, decision.domain, "mcp_scope_denied")
    return decision
