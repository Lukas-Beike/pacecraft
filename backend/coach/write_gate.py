"""The write gate of MCP writes: one authority model, the credential scope.

An MCP credential is either "Lesend" (read) or "Schreibend" (``full``, the only
writing level since #4519). The gate decides a call from that scope and the
deterministic guards below alone, and denies whatever it does not name:

- Lesend: every write is denied (``mcp_scope_denied``).
- Schreibend: a tool's MCP scope must offer it, and its impact is decided by
  ``MCP_FULL_ALLOWED`` (bulk changes, a normal refresh) and ``MCP_FULL_DELETES``
  (the named removing pairs). A delete or archive that no table names, any
  remote write and a full resync are denied unconditionally; nothing is
  confirmed by a model or by an athlete's wording. Pacecraft writes nothing
  remote through a tool (#4866).

No count of writes or records denies or reclassifies a call; receipts and the
whole-turn undo stay with the MCP write service. Inputs are plain values; the module imports nothing from ``server.py`` or other
backend packages except the stdlib-only vocabulary and tool specs
(``backend/coach/tool_specs.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from backend.coach.tool_specs import (
    BODY,
    BULK_FROM,
    DELETE_TOOLS,
    DISTINCT_RECORD_TOOLS,
    MCP_FULL,
    MCP_SCOPES,
    NO_RECORD_TOOLS,
    NUTRITION,
    PROFILE,
    RECORD_LISTS,
    TOOL_DOMAIN,
    UNDO,
    UNGATED_TOOLS,
)

DOMAINS = frozenset({PROFILE, NUTRITION, BODY, UNDO})

REMOTE_DENIAL = "remote_not_requested"

DELETE = "delete"
BULK = "bulk"
REFRESH = "refresh"
# What a full MCP credential may confirm, by tool name (#4402): a tool not named
# here confirms no bulk change, so a tool added later stays denied until it is
# reviewed. A delete or archive is confirmed only as MCP_FULL_DELETES names it
# (#4432).
MCP_FULL_ALLOWED: dict[str, frozenset[str]] = {
    # A normal refresh; a full resync stays the athlete's own (#3960).
    "start_provider_refresh": frozenset({REFRESH}),
    # Two or more products at once: one bulk with an undo snapshot (#4595).
    "fill_nutrition_product_gaps": frozenset({BULK}),
    # Drafts copied or planned from a week template: at most 30 per call, all
    # undoable (athlete, 2026-12-14, #5004).
    "copy_meals_as_drafts": frozenset({BULK}),
    "apply_week_template": frozenset({BULK}),
}
# The actions of a multi-action tool a full credential may name (#4595): any
# other action, a new one included, is denied.
MCP_FULL_ACTIONS: dict[str, frozenset[str]] = {
    "manage_nutrition_products": frozenset({"favorite"}),
}
# The removing spellings a full credential may use, by tool (#4432): the two
# nutrition delete tools. Every other spelling (forget, cleanup, archive,
# replace) stays denied for every scope, and a new tool or spelling is denied
# until it is named here.
MCP_FULL_DELETES: dict[str, frozenset[str]] = {
    "delete_nutrition_entry": frozenset({"delete"}),
    "delete_nutrition_template": frozenset({"delete"}),
}

_REMOVING_ACTIONS = frozenset({"archive", "delete"})


@dataclass
class TurnGateState:
    """Mutable per-turn state."""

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
    return isinstance(request, Mapping) and request.get("remote_write") is True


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
    # Replacing a day's entered weight or body fat removes the old value (#3640),
    # so does replacing a day's skinfold measurement (#3959) or a saved week
    # template (#5004).
    if tool_name in {"save_body_entry", "save_skinfolds", "save_week_template"}:
        return arguments.get("replace") is True
    # Archiving, forgetting or cleaning up products removes them (#3958).
    if tool_name == "manage_nutrition_products":
        return _payload_action(arguments) in {"archive", "forget", "cleanup"}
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
    tool_records_so_far: int = 0,
    seen_ids: frozenset[str] = frozenset(),
) -> frozenset[str]:
    """The high-impact kinds of one local call: ``delete`` and/or ``bulk``.

    ``tool_records_so_far`` counts the records this tool already touched in the
    turn, for a tool that counts as bulk from a number of records;
    ``seen_ids`` are those records, which a distinct-record tool counts once.
    """
    impact = set()
    if _removes_records(tool_name, arguments):
        impact.add(DELETE)
    records = _new_records(tool_name, arguments, seen_ids)
    bulk_from = BULK_FROM.get(tool_name)
    if (
        # A product clean-up removes many products at once (#3958).
        tool_name == "manage_nutrition_products"
        and _payload_action(arguments) == "cleanup"
    ) or (bulk_from and tool_records_so_far + records >= bulk_from):
        impact.add(BULK)
    return frozenset(impact)


def _mcp_full_denial(
    tool_name: str, impact: frozenset[str], arguments: Mapping[str, Any] | None
) -> str | None:
    """Decide a full MCP call's high-impact kinds by ``MCP_FULL_ALLOWED`` (#4402)."""
    allowed = MCP_FULL_ALLOWED.get(tool_name, frozenset())
    actions = MCP_FULL_ACTIONS.get(tool_name)
    if actions is not None and _payload_action(arguments) not in actions:
        return "impact_not_confirmed"
    if DELETE in impact and not _named_removal(tool_name, arguments):
        return "impact_not_confirmed"
    if BULK in impact and BULK not in allowed:
        return "impact_not_confirmed"
    return None


def _named_removal(tool_name: str, arguments: Mapping[str, Any] | None) -> bool:
    """Whether every removing spelling of a full call is a pair
    ``MCP_FULL_DELETES`` names (#4432)."""
    named = MCP_FULL_DELETES.get(tool_name, frozenset())
    if tool_name in DELETE_TOOLS:
        return DELETE in named
    values = arguments if isinstance(arguments, Mapping) else {}
    removing = [
        _canonical(item.get("action"))
        for key in RECORD_LISTS.get(tool_name, ())
        for item in _items(values, key)
        if isinstance(item, Mapping)
        and _canonical(item.get("action")) in _REMOVING_ACTIONS
    ]
    return bool(removing) and all(action in named for action in removing)


def _check_provider_job(
    tool_name: str, arguments: Mapping[str, Any] | None
) -> GateDecision:
    """Ungated tools, except a full resync, which no MCP credential may start:
    it stays the athlete's own in the app (#3960)."""
    args = arguments if isinstance(arguments, Mapping) else {}
    if tool_name == "start_provider_refresh" and args.get("full_resync") is True:
        return GateDecision(False, None, "full_resync_not_requested")
    return GateDecision(True, None, "ok")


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
    return records, call_impact(
        tool_name, arguments, state.tool_records.get(tool_name, 0), seen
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
    # No tool writes remote (#4866): a remote_write flag never grants one.
    if _remote_effect(arguments):
        return GateDecision(False, domain, REMOTE_DENIAL)
    records, impact = _records_and_impact(tool_name, arguments, state, domain)
    denied = _mcp_full_denial(tool_name, impact, arguments)
    if denied:
        return GateDecision(False, domain, denied)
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
    allowed call counts toward its tool's own bulk record count. A
    full call is denied last when the tool's MCP scope does not offer it,
    whatever allowed it before, so every earlier denial keeps its reason.
    """
    if full is not True:
        return GateDecision(False, TOOL_DOMAIN.get(tool_name), "mcp_scope_denied")
    state = state if state is not None else TurnGateState()
    counts = (dict(state.tool_records), dict(state.tool_record_ids))
    decision = _check(tool_name, state, arguments)
    if decision.allowed and MCP_SCOPES.get(tool_name) != MCP_FULL:
        state.tool_records, state.tool_record_ids = counts
        return GateDecision(False, decision.domain, "mcp_scope_denied")
    return decision
