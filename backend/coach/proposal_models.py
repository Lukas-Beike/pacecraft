"""Coach proposal values and safe database projections."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from backend.coach.tool_specs import CONDITIONAL_REMOTE_WRITE_TOOLS, REMOTE_WRITE_TOOLS

COACH_ACTION_TYPES = {
    "undo_change",
    "remote_coach_write",
    "local_coach_write",
}


REMOTE_COACH_WRITE_TOOLS = REMOTE_WRITE_TOOLS | CONDITIONAL_REMOTE_WRITE_TOOLS


LOCAL_COACH_WRITE_TOOLS = frozenset(
    {"save_nutrition_template", "save_nutrition_product"}
)


def _preview_nutrient(value: Any) -> str:
    return str(value) if value is not None else "unbekannt"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def coach_action_hash(payload: Any) -> str:
    """Return the canonical SHA-256 identity used for Coach action payloads."""
    serialized = json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
