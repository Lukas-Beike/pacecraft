"""Undo snapshots of the bulk and removing calls of a full MCP credential.

A product gap fill (#4595) or a named delete of a meal or a saved meal (#4432)
reads its tables (``snapshot_rows``) before and after it runs, inside its own
transaction, and keeps each row it changed: the row as it was (None for one it
created) and the sha256 of the row it left.
The entries of one MCP turn live under ``mcp_snapshot:<turn id>``; the call's
receipt step keeps only the key, the entry's index and its sha256. A failed
store raises inside the call's transaction: the store follows the call's
writes in that one transaction, so a refused store leaves nothing written, as
a store before the call would.

The whole-turn undo restores the entries newest first, all-or-nothing, and
only from them, never also from the call's change history: it refuses when a
row differs from what the call left (an edit since) or when an entry no longer
matches its sha256.
Snapshots are kept 30 days and the newest 3 always; the confirmed local data
purge deletes the whole key/value table and with it every snapshot.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Any

from backend.db import snapshot_rows as rows_store
from backend.db.repositories import KeyValueRepository
from backend.db.snapshot_rows import Rows
from backend.errors import AppError

SNAPSHOT_PREFIX = rows_store.SNAPSHOT_PREFIX
# The MCP write state; its "removed" feeds the evening digest (#4432).
MCP_STATE_KEY = "mcp_write_state"
RETENTION_SECONDS = 30 * 86400
KEEP_NEWEST = 3

# The tables a removing tool changes, read for the one row its argument names.
_TOOL_TABLES = {
    "delete_nutrition_entry": ("nutrition_logs", "id"),
    "delete_nutrition_template": ("nutrition_templates", "id"),
}
# What an undo that finds a row changed since names, by the entry's table.
_CHANGED = {
    "nutrition_logs": "Die Mahlzeit wurde",
    "nutrition_templates": "Die Mahlzeitvorlage wurde",
    "nutrition_products": "Ein Produkt wurde",
}
# What a removed row of a table is, by kind, for the receipt and the push.
_REMOVED_KINDS = {"nutrition_logs": "meal", "nutrition_templates": "meal_template"}


def capture(db: Any, name: str, arguments: dict[str, Any]) -> Rows:
    """The rows a full call of ``name`` may change, read in its transaction:
    a named delete's own row by id, not its whole table; a product gap fill's
    products by their ids (#4595)."""
    if name == "fill_nutrition_product_gaps":
        items = arguments.get("products")
        ids = (
            {str(item.get("id") or "") for item in items if isinstance(item, dict)}
            if isinstance(items, list)
            else set()
        )
        return rows_store.snapshot_rows(
            db, ("nutrition_products",), {"nutrition_products": tuple(sorted(ids))}
        )
    if name not in _TOOL_TABLES:
        return {}
    table, argument = _TOOL_TABLES[name]
    named = str(arguments.get(argument) or "").strip()
    return rows_store.snapshot_rows(db, (table,), {table: named})


def removed_counts(before: Rows, after: Rows) -> dict[str, int]:
    """How many records of each kind a call removed, from the rows before and
    after it in its transaction (#4432)."""
    counts: dict[str, int] = {}
    for table, kind in _REMOVED_KINDS.items():
        for row_id in before.get(table, {}):
            if row_id not in after.get(table, {}):
                counts[kind] = counts.get(kind, 0) + 1
    return counts


def _text(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )


def _digest(value: Any) -> str:
    return hashlib.sha256(_text(value).encode("utf-8")).hexdigest()


def changed_rows(before: Rows, after: Rows) -> dict[str, dict[str, Any]]:
    """The rows a call changed: each as it was, and the digest of what it left."""
    changed: dict[str, dict[str, Any]] = {}
    for table in sorted(before.keys() | after.keys()):
        old, new = before.get(table, {}), after.get(table, {})
        rows = {
            row_id: {"before": old.get(row_id), "after": _digest(new.get(row_id))}
            for row_id in sorted(old.keys() | new.keys())
            if old.get(row_id) != new.get(row_id)
        }
        if rows:
            changed[table] = rows
    return changed


def _left_as_after(current: Any, item: Mapping[str, Any]) -> bool:
    """Whether a row is still as the call left it. A column a later schema added
    (v42 saturated fat, #5045) is not in a row snapshotted before it: the row
    still counts as left while every such column is empty."""
    if _digest(current) == item.get("after"):
        return True
    before = item.get("before")
    if not isinstance(current, dict) or not isinstance(before, dict):
        return False
    added = current.keys() - before.keys()
    return (
        bool(added)
        and all(current[key] is None for key in added)
        and (
            _digest({k: v for k, v in current.items() if k not in added})
            == item.get("after")
        )
    )


class McpSnapshotStore:
    """Keep and restore the undo snapshots of MCP bulk calls."""

    def __init__(
        self,
        key_values: KeyValueRepository,
        meal_days_changed: Callable[[Any, set[str]], object] | None = None,
    ) -> None:
        self._key_values = key_values
        # Told the diary days a restore changed, inside its transaction: the
        # Intervals.icu nutrition totals follow an undone meal delete (#4867).
        self._meal_days_changed = meal_days_changed

    def _calls(self, db: Any, key: str) -> list[Any]:
        try:
            stored = json.loads(self._key_values.get(db, key) or "{}")
        except ValueError:
            stored = {}
        calls = stored.get("calls") if isinstance(stored, dict) else None
        return calls if isinstance(calls, list) else []

    def store(
        self, db: Any, turn_id: str, rows: dict[str, Any], cutoff: str
    ) -> dict[str, Any]:
        """Add one call's entry to its turn's snapshot; its receipt reference."""
        key = SNAPSHOT_PREFIX + turn_id
        calls = self._calls(db, key)
        entry = {"rows": rows}
        text = _text({"calls": [*calls, entry]})
        try:
            self._key_values.set(db, key, text)
            self._key_values.delete_prefix_before(
                db, SNAPSHOT_PREFIX, cutoff, KEEP_NEWEST
            )
        except Exception as exc:  # no snapshot, no write
            raise AppError(
                500,
                "Die Sicherung für das Rückgängigmachen ist fehlgeschlagen; nichts "
                "wurde geändert.",
                reason="snapshot_failed",
            ) from exc
        return {"key": key, "call": len(calls), "sha256": _digest(entry)}

    def creates(self, db: Any, references: list[Any]) -> bool:
        """Whether restoring these calls would remove a row they created (#4597)."""
        for reference in references:
            ref = reference if isinstance(reference, dict) else {}
            calls = self._calls(db, str(ref.get("key") or ""))
            index = ref.get("call")
            entry = (
                calls[index] if type(index) is int and 0 <= index < len(calls) else {}
            )
            rows = entry.get("rows") if isinstance(entry, dict) else None
            if any(
                isinstance(item, dict) and item.get("before") is None
                for table in (rows or {}).values()
                for item in table.values()
            ):
                return True
        return False

    def forget_removed(self, db: Any, turn_id: str) -> None:
        """An undone turn's removals leave the day's evening digest (#4432)."""
        try:
            state = json.loads(self._key_values.get(db, MCP_STATE_KEY) or "{}")
        except ValueError:
            return
        removed = state.get("removed") if isinstance(state, dict) else None
        turns = removed.get("turns") if isinstance(removed, dict) else None
        if isinstance(turns, dict) and turns.pop(turn_id, None) is not None:
            self._key_values.set(db, MCP_STATE_KEY, json.dumps(state))

    def restore(self, db: Any, reference: Any) -> None:
        """Put one call's rows back, inside the caller's transaction."""
        ref = reference if isinstance(reference, dict) else {}
        key, index = str(ref.get("key") or ""), ref.get("call")
        calls = self._calls(db, key) if key.startswith(SNAPSHOT_PREFIX) else []
        entry = calls[index] if type(index) is int and 0 <= index < len(calls) else None
        stored = (entry.get("rows") or {}) if isinstance(entry, dict) else {}
        # An entry naming a table this release no longer has cannot be put back.
        if (
            not isinstance(entry, dict)
            or _digest(entry) != ref.get("sha256")
            or set(stored) - rows_store.KNOWN_TABLES
        ):
            raise AppError(
                409,
                "Die Sicherung dieser MCP-Änderung fehlt; sie kann nicht "
                "zurückgenommen werden.",
                reason="snapshot_missing",
            )
        tables = tuple(stored)
        # Every table is read for the rows its entry names alone.
        current = rows_store.snapshot_rows(
            db, tables, {table: tuple(stored[table]) for table in tables}
        )
        rows = [
            (table, row_id, item)
            for table in tables
            for row_id, item in stored[table].items()
        ]
        if any(
            not _left_as_after(current.get(table, {}).get(row_id), item)
            for table, row_id, item in rows
        ):
            subject = next((_CHANGED[table] for table in tables), "Die Daten wurden")
            raise AppError(
                409,
                f"{subject} seit dieser MCP-Änderung geändert; sie kann nicht "
                "mehr gesammelt zurückgenommen werden.",
                reason="snapshot_conflict",
            )
        for table, row_id, item in rows:
            rows_store.restore_snapshot_row(db, table, row_id, item["before"])
        if self._meal_days_changed is not None:
            days = {
                str(row["meal_date"])
                for table, row_id, item in rows
                if table == "nutrition_logs"
                for row in (current.get(table, {}).get(row_id), item["before"])
                if row
            }
            if days:
                self._meal_days_changed(db, days)


def turn_snapshots(steps: list[Any]) -> list[Any]:
    """The snapshot references a turn's receipt steps keep, in call order."""
    return [
        step["snapshot"]
        for step in steps
        if isinstance(step, dict) and isinstance(step.get("snapshot"), dict)
    ]
