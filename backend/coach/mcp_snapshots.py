"""Undo snapshots of the bulk and removing calls of a full MCP credential.

A bulk planning call (#4402) or a named delete or archive (#4432) reads its
tables (``snapshot_rows``: the planning rows, or the competition with its
tombstone and label, or the meal or meal template) before and after it runs,
inside its own transaction, and keeps each row it changed: the row as it was
(None for one it created) and the sha256 of the row it left; a record's remote
links ride along and are restored with it.
The entries of one MCP turn live under ``mcp_snapshot:<turn id>``; the call's
receipt step keeps only the key, the entry's index and its sha256. An entry
over 2 MiB, a turn over 4 MiB or a failed store raises inside the call's
transaction: the store follows the call's writes in that one transaction, so
a refused store leaves nothing written, as a store before the call would.

The whole-turn undo restores the entries newest first, all-or-nothing, and
only from them, never also from the call's change history: it refuses when a
row differs from what the call left (an edit since, or a sync or push since)
or when an entry no longer matches its sha256.
Snapshots are kept 30 days and the newest 3 always; the confirmed local data
purge deletes the whole key/value table and with it every snapshot.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from backend.db import snapshot_rows as rows_store
from backend.db.repositories import KeyValueRepository
from backend.db.snapshot_rows import Rows
from backend.errors import AppError

SNAPSHOT_PREFIX = "mcp_snapshot:"
CALL_LIMIT = 2 * 1024 * 1024
TURN_LIMIT = 4 * 1024 * 1024
RETENTION_SECONDS = 30 * 86400
KEEP_NEWEST = 3

# The tables a removing tool changes; every other call the planning tables.
_TOOL_TABLES = {
    "delete_competition": rows_store.COMPETITION_TABLES,
    "delete_nutrition_entry": ("nutrition_logs",),
    "delete_nutrition_template": ("nutrition_templates",),
}
# What a removed row of a table is, by kind, for the receipt and the push.
_REMOVED_KINDS = {
    "planned_units": "plan_unit",
    "workout_library": "library",
    "training_plans": "plan",
    "competitions": "competition",
    "nutrition_logs": "meal",
    "nutrition_templates": "meal_template",
}


def snapshot_tables(name: str) -> tuple[str, ...]:
    return _TOOL_TABLES.get(name, rows_store.PLANNING_TABLES)


def capture(db: Any, name: str) -> Rows:
    """The rows a full call of ``name`` may change, read in its transaction."""
    return rows_store.snapshot_rows(db, snapshot_tables(name))


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(row.get("payload") or "{}")
    except TypeError, ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _removed(table: str, row: dict[str, Any] | None) -> bool:
    """Whether a row is gone, deleted or archived as its table marks it."""
    if row is None:
        return True
    if table == "planned_units":
        payload = _payload(row)
        return bool(
            row.get("tombstone")
            or payload.get("local_deleted")
            or payload.get("archived")
        )
    if table == "workout_library":
        return bool(_payload(row).get("archived"))
    return table == "training_plans" and row.get("status") == "archived"


def removed_counts(before: Rows, after: Rows) -> dict[str, int]:
    """How many records of each kind a call removed or archived, from the
    rows before and after it in its transaction (#4432)."""
    counts: dict[str, int] = {}
    for table, kind in _REMOVED_KINDS.items():
        for row_id, old in before.get(table, {}).items():
            if not _removed(table, old) and _removed(
                table, after.get(table, {}).get(row_id)
            ):
                counts[kind] = counts.get(kind, 0) + 1
    return counts


def _text(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )


def _digest(value: Any) -> str:
    return hashlib.sha256(_text(value).encode("utf-8")).hexdigest()


def changed_rows(before: Rows, after: Rows) -> dict[str, dict[str, Any]]:
    """The rows a call changed: each as it was, and the digest of what it left.

    A library template the call archived is marked ``purgeable``: the purge of
    archived never-synced templates (#3141) may delete it before the undo.
    """
    changed: dict[str, dict[str, Any]] = {}
    for table in sorted(before.keys() | after.keys()):
        old, new = before.get(table, {}), after.get(table, {})
        rows = {
            row_id: {
                "before": old.get(row_id),
                "after": _digest(new.get(row_id)),
                **({"purgeable": True} if _purgeable(table, new.get(row_id)) else {}),
            }
            for row_id in sorted(old.keys() | new.keys())
            if old.get(row_id) != new.get(row_id)
        }
        if rows:
            changed[table] = rows
    return changed


class McpSnapshotStore:
    """Keep and restore the undo snapshots of MCP bulk calls."""

    def __init__(self, key_values: KeyValueRepository) -> None:
        self._key_values = key_values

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
        if len(_text(entry).encode("utf-8")) > CALL_LIMIT or (
            len(text.encode("utf-8")) > TURN_LIMIT
        ):
            raise AppError(
                409,
                "Diese Änderung ist zu groß für eine Sicherung über MCP; in der "
                "Pacecraft-App erledigen.",
                reason="snapshot_too_large",
            )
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

    def restore(self, db: Any, reference: Any) -> None:
        """Put one call's rows back, inside the caller's transaction."""
        ref = reference if isinstance(reference, dict) else {}
        key, index = str(ref.get("key") or ""), ref.get("call")
        calls = self._calls(db, key) if key.startswith(SNAPSHOT_PREFIX) else []
        entry = calls[index] if type(index) is int and 0 <= index < len(calls) else None
        if not isinstance(entry, dict) or _digest(entry) != ref.get("sha256"):
            raise AppError(
                409,
                "Die Sicherung dieser MCP-Änderung fehlt; sie kann nicht "
                "zurückgenommen werden.",
                reason="snapshot_missing",
            )
        tables = tuple(
            table
            for table in entry.get("rows") or {}
            if table in rows_store.KNOWN_TABLES
        )
        current = rows_store.snapshot_rows(db, tables)
        rows = [
            (table, row_id, item)
            for table, items in (entry.get("rows") or {}).items()
            for row_id, item in items.items()
        ]
        if any(_changed_since(current, *row) for row in rows):
            raise AppError(
                409,
                "Der Plan wurde seit dieser MCP-Änderung geändert; sie kann nicht "
                "mehr gesammelt zurückgenommen werden.",
                reason="snapshot_conflict",
            )
        for table, row_id, item in rows:
            rows_store.restore_snapshot_row(db, table, row_id, item["before"])


def _purgeable(table: str, row: dict[str, Any] | None) -> bool:
    """A library template archived without remote links, which the 30-day
    purge of #3141 may delete."""
    return (
        table == "workout_library"
        and row is not None
        and _removed(table, row)
        and not row.get(rows_store.SNAPSHOT_LINKS)
    )


def _changed_since(current: Rows, table: str, row_id: str, item: Any) -> bool:
    """Whether a row, with its remote links, differs from what the call left
    (an edit, a sync or a push since); the restore puts the links back too.
    A purged template the call archived is restored from the snapshot (#3141)."""
    now = current.get(table, {}).get(row_id)
    if now is None and item.get("purgeable") is True:
        return False
    return _digest(now) != item.get("after")


def turn_snapshots(steps: list[Any]) -> list[Any]:
    """The snapshot references a turn's receipt steps keep, in call order."""
    return [
        step["snapshot"]
        for step in steps
        if isinstance(step, dict) and isinstance(step.get("snapshot"), dict)
    ]
