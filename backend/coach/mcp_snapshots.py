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
or when an entry no longer matches its sha256. A removal a sync has since
carried to the provider is the one change it accepts (#4438): a unit or
template it removed that differs only in what a sync writes, or a
competition whose tombstone the sync consumed, comes back unlinked and
pending, with only the remote copies that still exist, so the next sync
creates it there again. A unit whose Garmin link alone changed since, which the
removal or the automatic send after a Garmin refresh does (#4456), comes back
as it was with the Garmin copy Garmin holds now; the undo waits while a Garmin
refresh is queued or running.
Snapshots are kept 30 days and the newest 3 always; the confirmed local data
purge deletes the whole key/value table and with it every snapshot.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from backend.canonical.vocabulary import ProviderId
from backend.db import coach_store
from backend.db import snapshot_rows as rows_store
from backend.db.repositories import KeyValueRepository
from backend.db.snapshot_rows import Rows
from backend.errors import AppError
from backend.sync.jobs import PROVIDERS, has_active_job

SNAPSHOT_PREFIX = rows_store.SNAPSHOT_PREFIX
# The MCP write state; its "removed" feeds the evening digest (#4432).
MCP_STATE_KEY = "mcp_write_state"
_GARMIN = ProviderId.GARMIN.value
CALL_LIMIT = 2 * 1024 * 1024
TURN_LIMIT = 4 * 1024 * 1024
RETENTION_SECONDS = 30 * 86400
KEEP_NEWEST = 3
# What a sync writes on a unit or template it carries (#4438): its sync
# columns and remote links, and its remote ids and status in the payload.
_SYNC_COLUMNS = frozenset(
    {
        "external_id",
        "sync_dirty",
        "sync_state",
        "sync_error",
        "sync_conflict",
        "baseline_hash",
        "last_synced_at",
        "updated_at",
        rows_store.SNAPSHOT_LINKS,
    }
)
_REMOTE_PAYLOAD = (
    "remote_event_id",
    "remote_event_external_id",
    "remote_event_category",
    "external_id",
)
# The pending remote deletion of a competition a sync consumes (#4438).
_TOMBSTONE_TABLES = frozenset({"competition_sync_tombstones", "kv"})

# The tables a removing tool changes, read for the one row its argument names;
# every other call reads the planning tables.
_TOOL_TABLES = {
    "delete_competition": (
        rows_store.COMPETITION_TABLES,
        "competitions",
        "competition_id",
    ),
    "delete_nutrition_entry": (("nutrition_logs",), "nutrition_logs", "id"),
    "delete_nutrition_template": (
        ("nutrition_templates",),
        "nutrition_templates",
        "id",
    ),
}
# What an undo that finds a row changed since names, by the entry's tables.
_CHANGED = {
    "competitions": "Der Wettkampf wurde",
    "nutrition_logs": "Die Mahlzeit wurde",
    "nutrition_templates": "Die Mahlzeitvorlage wurde",
    "nutrition_products": "Ein Produkt wurde",
}
# The sync jobs that write a table's rows: an undo waits until none is queued
# or running, so it never races a sync's removal (#4432).
_SYNC_JOBS = {
    "planned_units": "plan_push",
    "workout_library": "plan_push",
    "competitions": "competition_push",
    "competition_sync_tombstones": "competition_push",
    "kv": "competition_push",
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
        return rows_store.snapshot_rows(db, rows_store.PLANNING_TABLES)
    tables, table, argument = _TOOL_TABLES[name]
    named = str(arguments.get(argument) or "").strip()
    return rows_store.snapshot_rows(db, tables, {table: named})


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
    archived never-synced templates (#3141) may delete it before the undo. A
    unit or template the call removed keeps the digest of its ``settled`` row,
    without what a sync writes, so a sync that carries the removal is told
    from any other change (#4438).
    """
    changed: dict[str, dict[str, Any]] = {}
    for table in sorted(before.keys() | after.keys()):
        old, new = before.get(table, {}), after.get(table, {})
        rows = {
            row_id: {
                "before": old.get(row_id),
                "after": _digest(new.get(row_id)),
                **({"purgeable": True} if _purgeable(table, new.get(row_id)) else {}),
                **_settles(table, old.get(row_id), new.get(row_id)),
                **_garmin_free(table, new.get(row_id)),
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
            # A race label kept for a pruned snapshot goes with it.
            rows_store.drop_unnamed_labels(db)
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
            # A deletion's tombstone and label are no record of the athlete.
            if any(
                isinstance(item, dict) and item.get("before") is None
                for name, table in (rows or {}).items()
                if name not in _TOMBSTONE_TABLES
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

    def removals_by_turn(self, db: Any, table: str, ids: list[str]) -> dict[str, int]:
        """How many of the rows ``ids`` of ``table`` that a sync deletes at its
        provider an MCP turn removed, per turn, newest first (#4438): a row
        its snapshot holds as removed, still as the call or a sync carrying
        it left it (a competition's by its tombstone). An undone turn removed
        nothing: the same row deleted again later is not its removal."""
        wanted = set(ids)
        turns: dict[str, int] = {}
        if not wanted:
            return turns
        current = rows_store.snapshot_rows(db, (table,))
        for key in coach_store.snapshot_keys_naming(
            db, SNAPSHOT_PREFIX, sorted(wanted)
        ):
            if not wanted:
                break
            for row_id, item in _removals(self._calls(db, key), table):
                if row_id in wanted and _since(current, table, row_id, item) != (
                    "changed"
                ):
                    wanted.discard(row_id)
                    turn = key[len(SNAPSHOT_PREFIX) :]
                    turns[turn] = turns.get(turn, 0) + 1
        return turns

    def restore(self, db: Any, reference: Any) -> int:
        """Put one call's rows back, inside the caller's transaction; the
        number of rows that come back unlinked and pending (#4438)."""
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
        stored = entry.get("rows") or {}
        tables = tuple(table for table in stored if table in rows_store.KNOWN_TABLES)
        _require_no_sync(db, tables)
        # A table with one changed row is read for that row alone, the products
        # of a gap fill for their rows.
        only = {
            table: tuple(stored[table])
            for table in tables
            if len(stored[table]) == 1 or table == "nutrition_products"
        }
        current = rows_store.snapshot_rows(db, tables, only)
        rows = [
            (table, row_id, item, _since(current, table, row_id, item))
            for table, items in stored.items()
            for row_id, item in items.items()
        ]
        if any(row[3] == "changed" for row in rows):
            subject = next(
                (_CHANGED[table] for table in tables if table in _CHANGED),
                "Der Plan wurde",
            )
            raise AppError(
                409,
                f"{subject} seit dieser MCP-Änderung geändert; sie kann nicht "
                "mehr gesammelt zurückgenommen werden.",
                reason="snapshot_conflict",
            )
        return _put_back(db, current, rows)


def _put_back(db: Any, current: Rows, rows: list[tuple[str, str, Any, str]]) -> int:
    """Restore each row as it was; one a sync carried unlinked and pending.
    The number of those that lost a remote id or link (#4438)."""
    # A consumed tombstone: the sync deleted the competition remotely, unless
    # it left the deletion alone while the event still exists ("skipped").
    sinces = {
        since for table, _row_id, _item, since in rows if table in _TOMBSTONE_TABLES
    }
    consumed = "carried" in sinces and "skipped" not in sinces
    unlinked = 0
    for table, row_id, item, since in rows:
        row = item["before"]
        if row is not None and since == "garmin_moved":
            # The unit comes back as it was with the Garmin copy Garmin holds
            # now; the next refresh sends it again or removes it (#4456).
            held = current.get(table, {}).get(row_id) or {}
            restored = {
                **_without_garmin(row),
                rows_store.SNAPSHOT_LINKS: [
                    *_without_garmin(row)[rows_store.SNAPSHOT_LINKS],
                    *_garmin_links(held),
                ],
            }
            rows_store.restore_snapshot_row(db, table, row_id, restored)
            unlinked += _garmin_links(held) != _garmin_links(row)
            continue
        carried = since == "carried" or (consumed and table == "competitions")
        if row is None or not carried:
            rows_store.restore_snapshot_row(db, table, row_id, row)
            continue
        now = current.get(table, {}).get(row_id)
        restored = _unlinked(table, row, now)
        rows_store.restore_snapshot_row(db, table, row_id, restored)
        rows_store.mirror_intervals_link(db, table, row)
        unlinked += _remote(table, restored) != _remote(table, row)
    return unlinked


def _purgeable(table: str, row: dict[str, Any] | None) -> bool:
    """A library template archived without an external id or remote links,
    which the 30-day purge of #3141 may delete (``archived_local_templates``)."""
    return (
        table == "workout_library"
        and row is not None
        and _removed(table, row)
        and not row.get("external_id")
        and not row.get(rows_store.SNAPSHOT_LINKS)
    )


def _require_no_sync(db: Any, tables: tuple[str, ...]) -> None:
    """Refuse an undo while a sync job that writes these tables is queued or
    running: its removal at the provider would race the restore (#4432)."""
    types = sorted({_SYNC_JOBS[table] for table in tables if table in _SYNC_JOBS})
    # A Garmin refresh removes and sends Garmin copies of units (#4456).
    garmin = "planned_units" in tables and has_active_job(db, _GARMIN, "refresh")
    if garmin or any(
        has_active_job(db, provider, kind) for kind in types for provider in PROVIDERS
    ):
        raise AppError(
            409,
            "Eine Synchronisierung läuft gerade oder wartet; die MCP-Änderung "
            "lässt sich erst danach zurücknehmen.",
            reason="snapshot_sync_running",
        )


def _since(current: Rows, table: str, row_id: str, item: Any) -> str:
    """How a row, with its remote links, compares with what the call left:
    "same" (a purged template the call archived counts so, #3141), "carried"
    when only a sync carrying the call's removal changed it (#4438),
    "skipped" for a competition deletion the sync left alone, else "changed"
    (an edit, a sync or a push since), which refuses the undo."""
    now = current.get(table, {}).get(row_id)
    if _digest(now) == item.get("after") or (
        now is None and item.get("purgeable") is True
    ):
        return "same"
    if table in _TOMBSTONE_TABLES:
        return _consumed(now, item)
    if now is not None and _digest(_settled(now)) == item.get("settled"):
        return "carried"
    if now is not None and _digest(_without_garmin(now)) == item.get("garmin_free"):
        return "garmin_moved"
    return "changed"


def _consumed(now: dict[str, Any] | None, item: Any) -> str:
    """How a competition's tombstone or label the call created fared: "carried"
    when a sync consumed it, "skipped" when the sync left the deletion alone
    while the event still exists (its label keeps the reason), else "changed"."""
    if item.get("before") is not None:
        return "changed"
    if now is None:
        return "carried"
    try:
        label = json.loads(str(now.get("value") or ""))
    except ValueError:
        return "changed"
    return "skipped" if isinstance(label, dict) and label.get("skipped") else "changed"


def _remote(table: str, row: dict[str, Any]) -> tuple[Any, ...]:
    """A row's remote ids and its links other than the Intervals.icu one,
    which follows its ids (mirror_intervals_link)."""
    payload = {} if table == "competitions" else _payload(row)
    links = sorted(
        (str(link.get("provider")), str(link.get("remote_id")))
        for link in row.get(rows_store.SNAPSHOT_LINKS) or []
        if link.get("provider") != rows_store.INTERVALS
    )
    return (
        row.get("intervals_event_id"),
        row.get("external_id"),
        *(payload.get(key) for key in _REMOTE_PAYLOAD),
        links,
    )


def _removals(calls: list[Any], table: str) -> list[tuple[str, Any]]:
    """The rows of ``table`` a turn's calls removed: a unit or template with
    its settled digest, a competition's tombstone the call created."""
    found = []
    for entry in calls:
        rows = entry.get("rows") if isinstance(entry, dict) else None
        items = rows.get(table) if isinstance(rows, dict) else None
        for row_id, item in (items or {}).items():
            if "settled" in item or (
                table in _TOMBSTONE_TABLES and item.get("before") is None
            ):
                found.append((row_id, item))
    return found


def _settled(row: dict[str, Any]) -> dict[str, Any]:
    """A unit or template without what a sync writes on it (#4438)."""
    payload = _payload(row)
    for key in ("sync_status", *_REMOTE_PAYLOAD):
        payload.pop(key, None)
    kept = {name: value for name, value in row.items() if name not in _SYNC_COLUMNS}
    return {**kept, "payload": payload}


def _settles(
    table: str, old: dict[str, Any] | None, new: dict[str, Any] | None
) -> dict[str, str]:
    """The settled digest of a unit or template the call removed (#4438)."""
    if table not in rows_store.PLAN_LINK_TABLES or new is None:
        return {}
    if _removed(table, old) or not _removed(table, new):
        return {}
    return {"settled": _digest(_settled(new))}


def _garmin_links(row: dict[str, Any]) -> list[Any]:
    return [
        link
        for link in row.get(rows_store.SNAPSHOT_LINKS) or []
        if link.get("provider") == _GARMIN
    ]


def _without_garmin(row: dict[str, Any]) -> dict[str, Any]:
    links = row.get(rows_store.SNAPSHOT_LINKS) or []
    return {
        **row,
        rows_store.SNAPSHOT_LINKS: [
            link for link in links if link.get("provider") != _GARMIN
        ],
    }


def _garmin_free(table: str, new: dict[str, Any] | None) -> dict[str, str]:
    """The digest, without its Garmin links, of a unit the call left: the
    removal and the automatic send after a Garmin refresh change only that
    link (#4456), which the undo then accepts as one rule."""
    if table != "planned_units" or new is None:
        return {}
    return {"garmin_free": _digest(_without_garmin(new))}


def _unlinked(
    table: str, row: dict[str, Any], now: dict[str, Any] | None
) -> dict[str, Any]:
    """A row as it was, with only the remote copies a sync left it and its
    sync pending, so the next sync creates it again (#4438)."""
    now = now or {}
    # The Intervals.icu link follows the row's slots (mirror_intervals_link).
    links = [
        link
        for link in now.get(rows_store.SNAPSHOT_LINKS) or []
        if link.get("provider") != rows_store.INTERVALS
    ]
    pending = {"sync_dirty": 1, "sync_state": "local", "last_synced_at": None}
    if table == "competitions":
        return {
            **row,
            **pending,
            "intervals_event_id": None,
            "external_id": None,
            "sync_conflict": "",
            rows_store.SNAPSHOT_LINKS: links,
        }
    payload, left = _payload(row), _payload(now)
    for key in _REMOTE_PAYLOAD:
        payload.pop(key, None)
        if key in left:
            payload[key] = left[key]
    payload["sync_status"] = "local"
    restored = {
        **row,
        **pending,
        "payload": json.dumps(payload, ensure_ascii=False),
        "external_id": now.get("external_id"),
        "sync_error": None,
        rows_store.SNAPSHOT_LINKS: links,
    }
    for name, value in (("sync_conflict", ""), ("baseline_hash", None)):
        if name in restored:
            restored[name] = value
    return restored


def turn_snapshots(steps: list[Any]) -> list[Any]:
    """The snapshot references a turn's receipt steps keep, in call order."""
    return [
        step["snapshot"]
        for step in steps
        if isinstance(step, dict) and isinstance(step.get("snapshot"), dict)
    ]
