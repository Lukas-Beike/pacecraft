"""The cook of a saved pot, one row per saved meal (schema v41, #5000).

A row holds the local day the pot was cooked and the cooked weight weighed
then; a new cook replaces it. All functions run on the caller's connection and
never commit.
"""

from __future__ import annotations

from typing import Any, Final

_COLUMNS: Final = ("template_id", "cooked_on", "cooked_weight_g", "updated_at")


def get(db: Any, template_id: str) -> dict[str, Any] | None:
    row = db.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM pot_cooks WHERE template_id = ?",
        (template_id,),
    ).fetchone()
    return None if row is None else {name: row[name] for name in _COLUMNS}


def read_all(db: Any) -> list[dict[str, Any]]:
    """Every stored cook, the newest day first."""
    rows = db.execute(
        f"SELECT {', '.join(_COLUMNS)} FROM pot_cooks "
        "ORDER BY cooked_on DESC, template_id"
    ).fetchall()
    return [{name: row[name] for name in _COLUMNS} for row in rows]


def put(db: Any, cook: dict[str, Any]) -> dict[str, Any]:
    """Insert or replace the cook of its saved meal; returns it as stored."""
    db.execute(
        f"INSERT INTO pot_cooks({', '.join(_COLUMNS)}) "
        f"VALUES ({', '.join('?' for _ in _COLUMNS)}) "
        "ON CONFLICT(template_id) DO UPDATE SET "
        + ", ".join(f"{name} = excluded.{name}" for name in _COLUMNS[1:]),
        tuple(cook[name] for name in _COLUMNS),
    )
    stored = get(db, cook["template_id"])
    if stored is None:  # pragma: no cover - the row was just written
        raise RuntimeError("pot cook not stored")
    return stored


def delete(db: Any, template_id: str) -> bool:
    """Remove the cook of a saved meal (only an undo of its first save does)."""
    cursor = db.execute("DELETE FROM pot_cooks WHERE template_id = ?", (template_id,))
    return cursor.rowcount > 0
