"""Visible receipts for the local records a Coach turn changed."""

from __future__ import annotations

from typing import Any

from backend.canonical.change_detail import detail_line
from backend.coach.outcomes import coach_effect_label
from backend.coach.tool_specs import DELETE_TOOLS, TOOL_DOMAIN

# "unchanged": a call that read or found nothing to write (#3956, #3957).
_WAITING_STATUSES = frozenset({"approval_required", "cancelled", "unchanged"})
# As in ``outcomes.coach_effect_label``: a card run reports "applied".
_APPLIED_UNDO = frozenset({"applied", "undone"})
# Tools whose every durable effect is a change-history record that undo restores.
# Others may also write untracked state, so their turns are listed without a
# turn undo.
_FULLY_TRACKED_TOOLS = frozenset(
    {
        "update_profile",
        "save_nutrition_entry",
        "update_nutrition_entry",
        "delete_nutrition_entry",
        "log_nutrition_template",
        "save_nutrition_template",
        "delete_nutrition_template",
        "save_nutrition_product",
        "fill_nutrition_product_gaps",
        # Their Garmin and Wahoo writes follow the local value (#3640).
        "save_body_entry",
        # The race fuelling plan of one race day (#4913).
        "save_race_fuelling_plan",
        # The gut tolerance of one session (#4925).
        "save_session_tolerance",
        # The athlete's mark of one diary day (#4922).
        "set_diary_day_mark",
        # The cook of a saved pot (#5000).
        "save_pot_cook",
        # The drafts a copy or a template plans (#5004). A template save is
        # not in the change history, so its turn has no whole-turn undo.
        "copy_meals_as_drafts",
        "apply_week_template",
    }
)


def _is_change(tool: Any, result: Any) -> bool:
    if tool not in TOOL_DOMAIN or not isinstance(result, dict):
        return False
    if tool == "undo_training_change":
        # Only an applied undo restores a record; otherwise it proposes one. The
        # tool passes on the undo service's "undone" (#2134, E-501).
        return result.get("status") in _APPLIED_UNDO
    return result.get("ok") is True and result.get("status") not in _WAITING_STATUSES


_FIELD_NAMES = {
    "kcal": "Energie",
    "carbs_g": "Kohlenhydrate",
    "protein_g": "Eiweiß",
    "fat_g": "Fett",
    "sugar_g": "Zucker",
    "fiber_g": "Ballaststoffe",
    "salt_g": "Salz",
    "saturated_fat_g": "Gesättigte Fettsäuren",
}
_ORIGIN_NAMES = {
    "open_food_facts": "Open Food Facts",
    "yazio": "Yazio",
    "bls": "BLS",
    "web": "Web",
    "manual": "eigene Angabe",
}


def _number(value: float) -> str:
    """A filled value as written (rounded to three decimals), German spelling."""
    return f"{value:.3f}".rstrip("0").rstrip(".").replace(".", ",")


def _gap_fill_lines(tool: Any, entry: dict[str, Any]) -> list[str]:
    """One receipt line per filled product: each field with value and origin."""
    if tool != "fill_nutrition_product_gaps":
        return []
    return [
        f"{change.get('name') or change.get('id')}: "
        + ", ".join(
            f"{_FIELD_NAMES.get(item['field'], item['field'])} {_number(item['value'])}"
            f" ({_ORIGIN_NAMES.get(item['origin'], item['origin'])})"
            for item in change.get("written", [])
        )
        for change in (entry.get("result") or {}).get("changes", [])
        if change.get("written")
    ]


def _append_new(target: list[Any], items: list[Any]) -> None:
    """Add each item once, keeping the order of first appearance."""
    for item in items:
        if item not in target:
            target.append(item)


_MAX_DETAILS = 12
_REFUSED_DELETE = "Löschen nicht ausgeführt – bitte bestätigen"


def _detail_lines(entry: dict[str, Any]) -> list[str]:
    """One line per tracked change of a write, as far as its record names it."""
    lines = []
    for change in entry.get("changes") or []:
        if isinstance(change, dict) and (
            line := detail_line(
                str(change.get("entity_type")),
                str(change.get("action")),
                change.get("detail"),
            )
        ):
            lines.append(line)
    return lines


def _undo_note(blockers: list[tuple[Any, str]]) -> str:
    """Why the turn has no undo: the writes whose effects change history misses."""
    if not blockers:
        return ""
    return f"Nicht rückgängig zu machen: {' · '.join(dict.fromkeys(label for _, label in blockers))}"


def change_summary(command_receipts: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Summarize a turn's applied writes for the chat, or ``None`` without any.

    The turn is undoable only when every applied write is fully tracked by
    change history; otherwise undo would silently keep part of the turn.
    """
    labels: list[str] = []
    details: list[str] = []
    blockers: list[tuple[Any, str]] = []
    # A removal that waits for the athlete's confirmation (AGENTS.md): not done, not failed.
    refused = False
    for entry in command_receipts:
        tool = entry.get("tool")
        if not _is_change(tool, entry.get("result")):
            result = entry.get("result")
            refused |= (
                tool in DELETE_TOOLS
                and not entry.get("resolved")
                and isinstance(result, dict)
                and result.get("status") == "approval_required"
            )
            continue
        label = coach_effect_label(entry)
        # A full MCP credential's bulk call is undone from its snapshot (#4402).
        tracked = tool in _FULLY_TRACKED_TOOLS and entry.get("changes")
        if not (tracked or isinstance(entry.get("snapshot"), dict)):
            blockers.append((tool, label))
        _append_new(details, _detail_lines(entry))
        _append_new(labels, [label, *_gap_fill_lines(tool, entry)])
    if not labels and not refused:
        return None
    note = _undo_note([item for item in blockers if item[0] != "undo_training_change"])
    extras = {
        "not_done": [_REFUSED_DELETE] if refused else [],
        "details": details[:_MAX_DETAILS],
        "undo_note": note,
    }
    return {
        "labels": labels,
        "undoable": bool(labels) and not blockers,
        "undone_at": None,
        **{key: value for key, value in extras.items() if value},
    }


def has_untracked_changes(command_receipts: list[dict[str, Any]]) -> bool:
    """Whether a step of a stored turn holds changes the whole-turn undo cannot
    restore: it names a tool that is no longer fully tracked (a retired tool of
    an earlier release) and has no MCP snapshot. Such a turn is not undone in
    part: the undo fails closed."""
    return any(
        isinstance(entry, dict)
        and entry.get("tool") not in _FULLY_TRACKED_TOOLS
        and not isinstance(entry.get("snapshot"), dict)
        and bool(entry.get("changes"))
        and isinstance(entry.get("changes"), list)
        for entry in command_receipts
    )


def turn_changes(command_receipts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Undo references of a turn's tracked changes, in the order recorded; a
    call with an MCP snapshot is undone from it alone, never twice (#4432)."""
    return [
        change
        for entry in command_receipts
        if isinstance(entry, dict)
        and entry.get("tool") in _FULLY_TRACKED_TOOLS
        and not isinstance(entry.get("snapshot"), dict)
        and isinstance(entry.get("changes"), list)
        for change in entry["changes"]
    ]
