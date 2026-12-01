"""The rows an MCP undo snapshot keeps (#4402, #4432): read and put back.

A full MCP credential's bulk or removing call reads these tables before and
after it runs. Each table names its key column and, for a record a provider
can hold, the remote-link kind and column its links ride along with, so a
later sync or push of the record reads as a change. Functions take the
caller's connection; transactions stay with the use case.
"""

from __future__ import annotations

from typing import Any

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
}
PLANNING_TABLES = (
    "planned_units",
    "workout_library",
    "training_plans",
    "coach_plan_artifacts",
)
COMPETITION_TABLES = ("competitions", "competition_sync_tombstones", "kv")
KNOWN_TABLES = frozenset(_TABLES)
SNAPSHOT_LINKS = "_links"

Rows = dict[str, dict[str, dict[str, Any]]]


def snapshot_rows(db: Any, tables: tuple[str, ...] = PLANNING_TABLES) -> Rows:
    """Every row of ``tables``, with its remote links."""
    rows: Rows = {}
    for table in tables:
        key, kind, link_column, where = _TABLES[table]
        links: dict[str, list[dict[str, Any]]] = {}
        if kind is not None:
            for link in db.execute(
                "SELECT * FROM remote_links WHERE entity_kind=? "
                "ORDER BY local_id, provider",
                (kind,),
            ):
                links.setdefault(str(link["local_id"]), []).append(dict(link))
        rows[table] = {}
        for row in db.execute(f"SELECT * FROM {table}{where}"):
            item = dict(row)
            if link_column is not None:
                item[SNAPSHOT_LINKS] = links.get(str(item[link_column]), [])
            rows[table][str(item[key])] = item
    return rows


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


def _marks(values: list[Any]) -> str:
    return ",".join("?" for _ in values)
