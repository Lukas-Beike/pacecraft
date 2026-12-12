"""Bind the pure write gate to one MCP turn and its tool calls."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from backend.coach.tool_specs import TOOL_DOMAIN, UNGATED_TOOLS
from backend.coach.write_gate import (
    GateDecision,
    TurnGateState,
    call_impact,
    check_write,
    count_records,
    resumed_records,
)

_NOT_PERFORMED = (
    "Nothing was saved or sent. Do not repeat this write call and do not claim it "
    "happened."
)

# An MCP client cannot ask the athlete in a chat: it names the app (#4397).
MCP_GUIDANCE = "Nicht über MCP möglich; in der Fuelcraft-App erledigen."


def _succeeded(result: Any) -> bool:
    """Whether a call is no recorded failure; a waiting card or a receipt kept
    without its result still counts, so the bulk count never shrinks by doubt."""
    return not (isinstance(result, Mapping) and result.get("ok") is False)


def _entry_records(entry: Mapping[str, Any]) -> int:
    """Records one earlier call counted; receipts without a count use history rows."""
    count = entry.get("record_count")
    if type(count) is int and count >= 0:
        return count
    changes = entry.get("changes")
    return len(changes) if isinstance(changes, list) else 0


class CoachTurnWriteGate:
    """Decide every non-read tool call of one MCP turn; owns the per-turn
    counters. Without ``full`` (a Lesend credential) every write is denied."""

    def __init__(
        self,
        *,
        command_receipts: list[dict[str, Any]],
        read_only_tools: frozenset[str],
        logger: logging.Logger,
        full: bool = False,
    ) -> None:
        self._full = full is True
        # A resumed turn already counted records of a tool's own bulk threshold;
        # only a call that did not fail counts toward it (#2335).
        self._state = TurnGateState()
        # The bulk counters before the last allowed call, until it settles.
        self._before_call: tuple[dict[str, int], dict[str, frozenset[str]]] | None
        self._before_call = None
        for entry in command_receipts:
            if entry.get("tool") not in TOOL_DOMAIN or not _succeeded(
                entry.get("result")
            ):
                continue
            tool = str(entry["tool"])
            ids = frozenset(str(item) for item in entry.get("record_ids") or ())
            count_records(
                self._state,
                tool,
                resumed_records(self._state, tool, _entry_records(entry), ids),
                ids,
            )
        self._read_only_tools = read_only_tools
        self._logger = logger

    def impact(
        self, tool_name: str, arguments: Mapping[str, Any] | None
    ) -> frozenset[str]:
        """The high-impact kinds the next call would have in this turn."""
        state = self._state
        return call_impact(
            tool_name,
            arguments,
            state.tool_records.get(tool_name, 0),
            state.tool_record_ids.get(tool_name, frozenset()),
        )

    def denial(
        self, tool_name: str, arguments: Mapping[str, Any] | None
    ) -> dict[str, Any] | None:
        """Return the structured not-performed result, or None when allowed."""
        if tool_name in self._read_only_tools:
            return None
        state = self._state
        before = (dict(state.tool_records), dict(state.tool_record_ids))
        decision = check_write(
            tool_name, full=self._full, state=self._state, arguments=arguments
        )
        if decision.allowed:
            self._before_call = before
            return None
        self._log(tool_name, decision)
        return {
            "ok": False,
            "status": "not_performed",
            "reason": "write_not_authorized",
            "gate_reason": decision.reason,
            "message": f"{_NOT_PERFORMED} {MCP_GUIDANCE}",
        }

    def settle(self, result: Any) -> None:
        """Refund the bulk records of the last allowed call when it failed.

        A failed write saved nothing, so its corrected retry stays within the
        original authority (#2335).
        """
        if self._before_call is not None and not _succeeded(result):
            state = self._state
            state.tool_records, state.tool_record_ids = self._before_call
        self._before_call = None

    def _log(self, tool_name: str, decision: GateDecision) -> None:
        self._logger.warning(
            "Coach write denied",
            extra={
                "event": "coach_write_denied",
                "context": {
                    "tool": tool_name
                    if tool_name in TOOL_DOMAIN or tool_name in UNGATED_TOOLS
                    else "unknown",
                    "domain": decision.domain,
                    "reason": decision.reason,
                },
            },
        )


class CoachWriteGateService:
    """Open one write gate per MCP turn."""

    def __init__(self, read_only_tools: frozenset[str], logger: logging.Logger) -> None:
        self._read_only_tools = read_only_tools
        self._logger = logger

    def open_mcp_turn(
        self, command_receipts: list[dict[str, Any]], *, full: bool = False
    ) -> CoachTurnWriteGate:
        """The gate of an MCP turn (#4389), decided by the credential's scope:
        a Lesend credential writes nothing, a Schreibend one what
        ``MCP_FULL_ALLOWED`` and the other tables of the write gate name (#4402)."""
        return CoachTurnWriteGate(
            command_receipts=command_receipts,
            read_only_tools=self._read_only_tools,
            logger=self._logger,
            full=full is True,
        )
