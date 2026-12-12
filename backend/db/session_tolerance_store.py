"""The gut tolerance of fuelled sessions, one row per Garmin activity (schema v38, #4925).

``symptoms`` is stored as JSON text and read back as a list. All functions run
on the caller's connection and never commit.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from typing import Any, Final

_COLUMNS: Final = ("garmin_activity_id", "mark", "symptoms", "updated_at")


def _tolerance(row: Any) -> dict[str, Any]:
    tolerance = {name: row[name] for name in _COLUMNS}
    tolerance["symptoms"] = json.loads(tolerance["symptoms"])
    return tolerance


def get(db: Any, activity_id: str) -> dict[str, Any] | None:
    row = db.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM session_tolerance "
        "WHERE garmin_activity_id = ?",
        (activity_id,),
    ).fetchone()
    return None if row is None else _tolerance(row)


def by_ids(db: Any, activity_ids: Collection[str]) -> dict[str, dict[str, Any]]:
    """The stored tolerance of each of ``activity_ids`` that has one."""
    ids = list(activity_ids)
    found: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), 500):
        chunk = ids[start : start + 500]
        rows = db.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM session_tolerance "
            f"WHERE garmin_activity_id IN ({', '.join('?' for _ in chunk)})",
            chunk,
        ).fetchall()
        found.update((row["garmin_activity_id"], _tolerance(row)) for row in rows)
    return found


def put(db: Any, tolerance: dict[str, Any]) -> dict[str, Any]:
    """Insert or replace the tolerance of its activity; returns it as stored."""
    values = {
        **tolerance,
        "symptoms": json.dumps(tolerance["symptoms"], ensure_ascii=False),
    }
    db.execute(
        f"INSERT INTO session_tolerance({', '.join(_COLUMNS)}) "
        f"VALUES ({', '.join('?' for _ in _COLUMNS)}) "
        "ON CONFLICT(garmin_activity_id) DO UPDATE SET "
        + ", ".join(f"{name} = excluded.{name}" for name in _COLUMNS[1:]),
        tuple(values[name] for name in _COLUMNS),
    )
    stored = get(db, tolerance["garmin_activity_id"])
    if stored is None:  # pragma: no cover - the row was just written
        raise RuntimeError("session tolerance not stored")
    return stored


def delete(db: Any, activity_id: str) -> bool:
    """Remove the tolerance of an activity (only an undo of its creation does)."""
    cursor = db.execute(
        "DELETE FROM session_tolerance WHERE garmin_activity_id = ?", (activity_id,)
    )
    return cursor.rowcount > 0
