"""Lookup prior structured Coach tool-call results without mutating receipts."""

from __future__ import annotations

from typing import Any

from backend.errors import AppError


class CoachStructuredToolReplayService:
    """Resolve call-ID/effect replays against a turn's stored receipts."""

    def __init__(self, read_only_tools: frozenset[str]) -> None:
        self._read_only_tools = read_only_tools

    def lookup(
        self,
        metadata: dict[str, Any],
        command_receipts: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        call_id = metadata["call_id"]
        name = metadata["name"]
        effect_key = metadata["effect_key"]
        cached = next(
            (entry for entry in command_receipts if entry.get("call_id") == call_id),
            None,
        )
        if cached and cached.get("effect_key") != effect_key:
            raise AppError(
                409,
                "Der wiederholte Werkzeugaufruf wurde verändert.",
                reason="tool_call_conflict",
            )
        if cached is None and name not in self._read_only_tools:
            cached = next(
                (
                    entry
                    for entry in command_receipts
                    if entry.get("effect_key") == effect_key
                    and entry.get("result", {}).get("ok")
                ),
                None,
            )
        return cached
