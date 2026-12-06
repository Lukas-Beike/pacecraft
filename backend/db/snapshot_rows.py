"""The rows an MCP undo snapshot keeps (#4402, #4432): read and put back.

A full MCP credential's bulk or removing call reads these tables before and
after it runs. Each table names its key column and, for a record a provider
can hold, the remote-link kind and column its links ride along with, so a
later sync or push of the record reads as a change. Functions take the
caller's connection; transactions stay with the use case.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from backend.canonical.vocabulary import ProviderId, RemoteEntityKind
from backend.db.remote_links import RemoteLinkRepository

# table: (key column, remote-link kind, link column, filter)
_TABLES: dict[str, tuple[str, str | None, str | None, str]] = {
    "planned_units": ("id", "planned_unit", "local_id", ""),
    "workout_library": ("id", "library_workout", "local_id", ""),
    "training_plans": ("id", None, None, ""),
    "coach_plan_artifacts": ("id", None, None, ""),
    # A deleted competition leaves a tombstone and its label (#4432).
    "competitions": ("id", "competition", "id", ""),
    "competition_sync_tombstones": ("id", None, None, ""),
    "kv": ("key", None, None, " WHERE substr(key, 1, 22) = 'competition_tombstone:'"),
    "nutrition_logs": ("id", None, None, ""),
    "nutrition_templates": ("id", None, None, ""),
    # Own products and stored database foods, one table (#4595).
    "nutrition_products": ("id", None, None, ""),
}
PLANNING_TABLES = (
    "planned_units",
    "workout_library",
    "training_plans",
    "coach_plan_artifacts",
)
COMPETITION_TABLES = ("competitions", "competition_sync_tombstones", "kv")
# The planning records a plan sync carries to a provider (#4438).
PLAN_LINK_TABLES = frozenset({"planned_units", "workout_library"})
INTERVALS = ProviderId.INTERVALS.value
_REMOTE_LINKS = RemoteLinkRepository()
KNOWN_TABLES = frozenset(_TABLES)
SNAPSHOT_LINKS = "_links"
# The key/value prefix of an MCP turn's undo snapshot (#4432).
SNAPSHOT_PREFIX = "mcp_snapshot:"
_LABEL_PREFIX = "competition_tombstone:"

Rows = dict[str, dict[str, dict[str, Any]]]


def snapshot_rows(
    db: Any,
    tables: tuple[str, ...] = PLANNING_TABLES,
    only: Mapping[str, str | tuple[str, ...]] | None = None,
) -> Rows:
    """Every row of ``tables``, with its remote links; a table in ``only`` just
    its row of that key, as a named delete reads it (#4432), or its rows of
    those keys, as a product gap fill does (#4595)."""
    rows: Rows = {}
    for table in tables:
        key, kind, link_column, where = _TABLES[table]
        params: tuple[str, ...] = ()
        if only is not None and table in only:
            named = only[table]
            params = (named,) if isinstance(named, str) else tuple(named)
            where = f" WHERE {key} IN ({_marks(list(params))})"
        # A competition's links are keyed by its id: read only that row's.
        links = _links(db, kind, params if link_column == key else ())
        rows[table] = {}
        for row in db.execute(f"SELECT * FROM {table}{where}", params):
            item = dict(row)
            if link_column is not None:
                item[SNAPSHOT_LINKS] = links.get(str(item[link_column]), [])
            rows[table][str(item[key])] = item
    return rows


def _links(
    db: Any, kind: str | None, local_ids: tuple[str, ...]
) -> dict[str, list[dict[str, Any]]]:
    """The remote links of ``kind`` by local id, of one local id when named."""
    links: dict[str, list[dict[str, Any]]] = {}
    if kind is None:
        return links
    by_id = " AND local_id=?" if local_ids else ""
    for link in db.execute(
        f"SELECT * FROM remote_links WHERE entity_kind=?{by_id} "
        "ORDER BY local_id, provider",
        (kind, *local_ids),
    ):
        links.setdefault(str(link["local_id"]), []).append(dict(link))
    return links


def restore_snapshot_row(
    db: Any, table: str, row_id: str, row: dict[str, Any] | None
) -> None:
    """Put one snapshot row and its remote links back; None removes the row."""
    if table not in _TABLES:
        raise ValueError("snapshot_table")
    key, kind, link_column, _where = _TABLES[table]
    db.execute(f"DELETE FROM {table} WHERE {key}=?", (row_id,))
    if row is None:
        return
    names = [name for name in row if name != SNAPSHOT_LINKS]
    columns = {item["name"] for item in db.execute(f"PRAGMA table_info({table})")}
    if not set(names) <= columns:
        raise ValueError("snapshot_columns")
    db.execute(
        f"INSERT INTO {table}({', '.join(names)}) VALUES ({_marks(names)})",
        [row[name] for name in names],
    )
    if kind is None or link_column is None:
        return
    db.execute(
        "DELETE FROM remote_links WHERE entity_kind=? AND local_id=?",
        (kind, row[link_column]),
    )
    link_columns = {
        item["name"] for item in db.execute("PRAGMA table_info(remote_links)")
    }
    for link in row.get(SNAPSHOT_LINKS) or []:
        fields = list(link)
        if not set(fields) <= link_columns:
            raise ValueError("snapshot_columns")
        db.execute(
            f"INSERT INTO remote_links({', '.join(fields)}) VALUES ({_marks(fields)})",
            [link[field] for field in fields],
        )


def snapshot_names(db: Any, row_id: str) -> bool:
    """Whether a kept MCP undo snapshot names the row ``row_id`` (#4438)."""
    return (
        db.execute(
            "SELECT 1 FROM kv WHERE substr(key, 1, ?) = ? AND instr(value, ?) > 0 "
            "LIMIT 1",
            (len(SNAPSHOT_PREFIX), SNAPSHOT_PREFIX, json.dumps(str(row_id))),
        ).fetchone()
        is not None
    )


def drop_unnamed_labels(db: Any) -> None:
    """Delete the labels kept for skipped competition deletions that no kept
    MCP undo snapshot names any more (#4438)."""
    rows = db.execute(
        "SELECT substr(key, ?) AS label_id FROM kv "
        "WHERE substr(key, 1, ?) = ? AND instr(value, ?) > 0",
        (
            len(_LABEL_PREFIX) + 1,
            len(_LABEL_PREFIX),
            _LABEL_PREFIX,
            json.dumps("skipped"),
        ),
    ).fetchall()
    for row in rows:
        label_id = str(row["label_id"])
        if not snapshot_names(db, label_id):
            db.execute("DELETE FROM kv WHERE key = ?", (_LABEL_PREFIX + label_id,))


def mirror_intervals_link(db: Any, table: str, row: dict[str, Any]) -> None:
    """Derive a restored record's Intervals.icu link from its slots again, as
    every write of its remote ids does (#4438)."""
    _key, kind, link_column, _where = _TABLES[table]
    if kind is not None and link_column is not None:
        _REMOTE_LINKS.refresh_from_slots(
            db, RemoteEntityKind(kind), str(row[link_column])
        )


def _marks(values: list[Any]) -> str:
    return ",".join("?" for _ in values)
