"""Assemble Coach tool schemas, dialogue tools, and capabilities."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.coach.capabilities import build_capability_catalog
from backend.coach.tool_schemas import build_structured_tool_schemas
from backend.coach.tool_specs import READ_ONLY_TOOLS


def build_tool_contracts(
    *,
    default_profile: dict[str, Any],
    dialogue_tools: Callable[..., list[dict[str, Any]]],
):
    coach_structured_tools = build_structured_tool_schemas(
        default_profile=default_profile
    )
    coach_canonical_tool_names = tuple(tool["name"] for tool in coach_structured_tools)
    structured_read_only_tools = set(READ_ONLY_TOOLS)
    coach_dialogue_tools = dialogue_tools(
        coach_structured_tools, structured_read_only_tools
    )
    capabilities = build_capability_catalog(
        coach_structured_tools, coach_dialogue_tools
    )
    return (
        coach_canonical_tool_names,
        coach_structured_tools,
        structured_read_only_tools,
        coach_dialogue_tools,
        capabilities,
    )
