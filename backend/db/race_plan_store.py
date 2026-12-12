"""The stored race fuelling plans, one row per race day (schema v37, #4913).

``items`` is stored as JSON text and read back as a list. All functions run on
the caller's connection and never commit.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any, Final

_COLUMNS: Final = (
    "race_date",
    "race_name",
    "start_time",
    "duration_s",
    "target_carbs_g_per_h",
    "items",
    "updated_at",
)


def _plan(row: Any) -> dict[str, Any]:
    plan = {name: row[name] for name in _COLUMNS}
    plan["items"] = json.loads(plan["items"])
    return plan


def get(db: Any, race_date: str) -> dict[str, Any] | None:
    row = db.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM race_fuelling_plans WHERE race_date = ?",
        (race_date,),
    ).fetchone()
    return None if row is None else _plan(row)


def first_from(db: Any, day: str) -> dict[str, Any] | None:
    """The plan of the first race day on or after ``day``."""
    row = db.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM race_fuelling_plans "
        "WHERE race_date >= ? ORDER BY race_date LIMIT 1",
        (day,),
    ).fetchone()
    return None if row is None else _plan(row)


def race_days(db: Any, start: date, end: date) -> list[date]:
    """The race days of the stored plans from ``start`` to ``end``."""
    rows = db.execute(
        "SELECT race_date FROM race_fuelling_plans WHERE race_date BETWEEN ? AND ?",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    return [date.fromisoformat(row["race_date"]) for row in rows]


def put(db: Any, plan: dict[str, Any]) -> dict[str, Any]:
    """Insert or replace the plan of its race day; returns it as stored."""
    values = {**plan, "items": json.dumps(plan["items"], ensure_ascii=False)}
    db.execute(
        f"INSERT INTO race_fuelling_plans({', '.join(_COLUMNS)}) "
        f"VALUES ({', '.join('?' for _ in _COLUMNS)}) "
        "ON CONFLICT(race_date) DO UPDATE SET "
        + ", ".join(f"{name} = excluded.{name}" for name in _COLUMNS[1:]),
        tuple(values[name] for name in _COLUMNS),
    )
    stored = get(db, plan["race_date"])
    if stored is None:  # pragma: no cover - the row was just written
        raise RuntimeError("race plan not stored")
    return stored


def delete(db: Any, race_date: str) -> bool:
    """Remove the plan of a race day (only an undo of its creation does)."""
    cursor = db.execute(
        "DELETE FROM race_fuelling_plans WHERE race_date = ?", (race_date,)
    )
    return cursor.rowcount > 0
