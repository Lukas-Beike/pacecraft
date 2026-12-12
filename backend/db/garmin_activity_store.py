"""The thin Garmin activity feed the energy model prices (athlete F1/F4, #4866).

One ``garmin_activities`` row per activity of the Garmin activity list, written
from the mapped ``ActivityRecord`` (``garmin_activity_mapping``): its RPE is
Garmin's ``directWorkoutRpe`` (10..100) divided by 10, so ``workout_rpe`` is on
the 1..10 scale; ``high_zone_s`` is the time in Garmin's heart-rate zones 4 and
5 (``hrTimeInZone_4`` + ``hrTimeInZone_5``). All functions run on the caller's
connection and never commit.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, date, tzinfo
from typing import Any, Final

from backend.canonical.local_time import wall_time
from backend.canonical.records import ActivityRecord
from backend.canonical.vocabulary import ProviderId

# The data columns; ``garmin_activity_id`` is the key and ``fetched_at`` only
# moves with a changed row.
_COLUMNS: Final = (
    "started_at",
    "started_at_local",
    "local_date",
    "sport",
    "environment",
    "moving_duration_s",
    "elapsed_duration_s",
    "distance_m",
    "elevation_gain_m",
    "avg_hr",
    "avg_power",
    "avg_cadence",
    "steps",
    "step_length_m",
    "energy_kcal",
    "water_estimated_ml",
    "workout_rpe",
    "high_zone_s",
)
_HIGH_ZONES: Final = frozenset({"Z4", "Z5"})


def _high_zone_s(record: ActivityRecord) -> float | None:
    zones = record.hr_zone_times_s
    if zones is None:
        return None
    return sum(seconds for zone, seconds in zones if zone in _HIGH_ZONES)


def activity_row(record: ActivityRecord, zone: tzinfo) -> dict[str, Any]:
    """The row of one mapped Garmin activity; ``zone`` dates it without an offset."""
    local = wall_time(record.started_at, zone, record.local_offset_minutes)
    return {
        "garmin_activity_id": record.activity_id,
        "started_at": record.started_at.astimezone(UTC).isoformat(),
        "started_at_local": local.isoformat(timespec="seconds"),
        "local_date": local.date().isoformat(),
        "sport": record.sport.value,
        "environment": record.environment.value,
        "moving_duration_s": record.moving_duration_s,
        "elapsed_duration_s": record.elapsed_duration_s,
        "distance_m": record.distance_m,
        "elevation_gain_m": record.elevation_gain_m,
        "avg_hr": record.avg_hr,
        "avg_power": record.avg_power,
        "avg_cadence": record.avg_cadence,
        "steps": record.steps,
        "step_length_m": record.step_length_m,
        "energy_kcal": record.energy_kcal,
        "water_estimated_ml": record.water_estimated_ml,
        "workout_rpe": record.rpe,
        "high_zone_s": _high_zone_s(record),
    }


def upsert(db: Any, row: dict[str, Any], *, fetched_at: str) -> bool:
    """Insert or update one row; False when every stored value was the same."""
    names = ("garmin_activity_id", *_COLUMNS, "fetched_at")
    changed = ", ".join(
        f"{name} = excluded.{name}" for name in (*_COLUMNS, "fetched_at")
    )
    stored = ", ".join(_COLUMNS)
    incoming = ", ".join(f"excluded.{name}" for name in _COLUMNS)
    cursor = db.execute(
        f"INSERT INTO garmin_activities({', '.join(names)}) "
        f"VALUES ({', '.join('?' for _ in names)}) "
        f"ON CONFLICT(garmin_activity_id) DO UPDATE SET {changed} "
        f"WHERE ({stored}) IS NOT ({incoming})",
        (*(row[name] for name in names[:-1]), fetched_at),
    )
    return cursor.rowcount > 0


def delete_missing(db: Any, start: date, end: date, keep: Collection[str]) -> int:
    """Delete the rows of the local days ``start`` to ``end`` that a complete
    read of that window no longer returned; return how many went."""
    rows = db.execute(
        "SELECT garmin_activity_id FROM garmin_activities "
        "WHERE local_date BETWEEN ? AND ?",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    gone = [
        row["garmin_activity_id"]
        for row in rows
        if row["garmin_activity_id"] not in keep
    ]
    for activity_id in gone:
        db.execute(
            "DELETE FROM garmin_activities WHERE garmin_activity_id = ?",
            (activity_id,),
        )
    return len(gone)


def has_activity(db: Any, activity_id: str) -> bool:
    """True when the activity list holds ``activity_id`` (a diary link, #4912)."""
    return (
        db.execute(
            "SELECT 1 FROM garmin_activities WHERE garmin_activity_id = ?",
            (activity_id,),
        ).fetchone()
        is not None
    )


def local_date(db: Any, activity_id: str) -> str | None:
    """The local day of one activity of the list, or None (#4925)."""
    row = db.execute(
        "SELECT local_date FROM garmin_activities WHERE garmin_activity_id = ?",
        (activity_id,),
    ).fetchone()
    return None if row is None else str(row["local_date"])


def read_ids(db: Any, start: date) -> list[str]:
    """The ids of the activities from the local day ``start`` on."""
    rows = db.execute(
        "SELECT garmin_activity_id FROM garmin_activities WHERE local_date >= ?",
        (start.isoformat(),),
    ).fetchall()
    return [row["garmin_activity_id"] for row in rows]


def read_sessions(db: Any, start: date, end: date) -> list[dict[str, Any]]:
    """The activities of the local days ``start`` to ``end`` as the energy
    model's session summaries: only the values Garmin reported, ``id`` the
    Garmin activity id, also named in ``record_ids``."""
    rows = db.execute(
        f"SELECT garmin_activity_id, {', '.join(_COLUMNS)} "
        "FROM garmin_activities WHERE local_date BETWEEN ? AND ? "
        "ORDER BY started_at, garmin_activity_id",
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    sessions = []
    for row in rows:
        activity_id = row["garmin_activity_id"]
        summary = {
            name: row[name]
            for name in _COLUMNS
            if name != "local_date" and row[name] is not None
        }
        sessions.append(
            {
                "id": activity_id,
                "record_ids": {ProviderId.GARMIN.value: activity_id},
                **summary,
            }
        )
    return sessions
