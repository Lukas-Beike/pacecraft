"""The athlete's own mark of a diary day, one row per local day (schema v39, #4922).

The mark is ``complete`` or ``exclude``; a day without a row is left to the
energy model's completeness rule. All functions run on the caller's connection
and never commit.
"""

from __future__ import annotations

from datetime import date
from typing import Any


def get(db: Any, day: str) -> str | None:
    """The mark of the local day ``day`` (ISO), or None."""
    row = db.execute(
        "SELECT mark FROM diary_day_marks WHERE day = ?", (day,)
    ).fetchone()
    return None if row is None else str(row["mark"])


def in_range(db: Any, start: date, end: date) -> dict[date, str]:
    """The marks of the days from ``start`` to ``end``, both included."""
    rows = db.execute(
        "SELECT day, mark FROM diary_day_marks WHERE day BETWEEN ? AND ?",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    return {date.fromisoformat(row["day"]): str(row["mark"]) for row in rows}


def put(db: Any, day: str, mark: str, updated_at: str) -> None:
    """Insert or replace the mark of a day."""
    db.execute(
        "INSERT INTO diary_day_marks(day, mark, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(day) DO UPDATE SET mark = excluded.mark, "
        "updated_at = excluded.updated_at",
        (day, mark, updated_at),
    )


def delete(db: Any, day: str) -> bool:
    """Remove the mark of a day; whether there was one."""
    return db.execute("DELETE FROM diary_day_marks WHERE day = ?", (day,)).rowcount > 0
