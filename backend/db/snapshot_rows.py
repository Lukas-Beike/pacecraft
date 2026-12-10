"""The rows an MCP undo snapshot keeps (#4402, #4432): read and put back.

A full MCP credential's bulk or removing call reads these tables before and
after it runs: the diary, the saved meals and the products. Functions take the
caller's connection; transactions stay with the use case.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# table: key column
_TABLES = {
    "nutrition_logs": "id",
    "nutrition_templates": "id",
    # Own products and stored database foods, one table (#4595).
    "nutrition_products": "id",
}
KNOWN_TABLES = frozenset(_TABLES)
# The key/value prefix of an MCP turn's undo snapshot (#4432).
SNAPSHOT_PREFIX = "mcp_snapshot:"

Rows = dict[str, dict[str, dict[str, Any]]]


def snapshot_rows(
    db: Any,
    tables: tuple[str, ...] = (),
    only: Mapping[str, str | tuple[str, ...]] | None = None,
) -> Rows:
    """Every row of ``tables``; a table in ``only`` just its row of that key, as
    a named delete reads it (#4432), or its rows of those keys, as a product gap
    fill does (#4595)."""
    rows: Rows = {}
    for table in tables:
        key = _TABLES[table]
        where = ""
        params: tuple[Any, ...] = ()
        if only is not None and table in only:
            named = only[table]
            params = (named,) if isinstance(named, str) else tuple(named)
            where = f" WHERE {key} IN ({_marks(list(params))})"
        rows[table] = {
            str(row[key]): dict(row)
            for row in db.execute(f"SELECT * FROM {table}{where}", params)
        }
    return rows


def restore_snapshot_row(
    db: Any, table: str, row_id: str, row: dict[str, Any] | None
) -> None:
    """Put one snapshot row back; None removes the row."""
    if table not in _TABLES:
        raise ValueError("snapshot_table")
    db.execute(f"DELETE FROM {table} WHERE {_TABLES[table]}=?", (row_id,))
    if row is None:
        return
    names = list(row)
    columns = {item["name"] for item in db.execute(f"PRAGMA table_info({table})")}
    if not set(names) <= columns:
        raise ValueError("snapshot_columns")
    db.execute(
        f"INSERT INTO {table}({', '.join(names)}) VALUES ({_marks(names)})",
        [row[name] for name in names],
    )


def _marks(values: list[Any]) -> str:
    return ",".join("?" for _ in values)
