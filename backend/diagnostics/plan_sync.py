"""Diagnostic projection of plan-push jobs of every provider and unsynced plan units."""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from backend.canonical.vocabulary import ProviderId, RemoteEntityKind, Sport
from backend.db import planning_store
from backend.db.repositories import KeyValueRepository
from backend.planning.exercise_mappings import remembered_exercises
from backend.planning.garmin_orphans import find_orphans
from backend.planning.push_state import garmin_fingerprint, skips_intervals
from backend.planning.repository import parse_payload
from backend.planning.sport import planned_sport_environment
from backend.sync.garmin_strength_push import (
    APP_WORKOUT_CLEANUP_KEY,
    AUTO_OFF_KEY,
    AUTO_SEND_KEY,
)
from backend.sync.jobs import list_jobs, status_counts, stuck_counts

_OUTCOMES = frozenset({"ok", "failed", "skipped"})

_JOB_LIMIT = 10
_UNIT_LIMIT = 50


def summarize_plan_sync(
    db: Any, since: str | None = None, stuck_before: str | None = None
) -> dict[str, Any]:
    """Report plan_push outcomes by status and error class, never provider error text.

    The unsynced units are the local planned calendar units Intervals.icu takes,
    its indoor and virtual rides (#2419); the last plan sync of each provider is
    in ``sync.providers``. With ``since`` (a ``utc_timestamp``), ``push_counts``
    holds every provider's job and item statuses and error classes of the
    pushes since then, settled items included (#2878): the recent jobs above
    are only the newest ten of all providers. ``stuck_before`` adds each
    provider's open jobs that should have finished by then as ``stuck_jobs``
    (#2953).
    """

    jobs = list_jobs(db, _JOB_LIMIT, "plan_push")
    unsynced = [
        row
        for row in planning_store.unsynced_planned_units(db)
        if not _skipped_by_intervals(row["payload"])
    ]
    return {
        "recent_jobs": [
            {
                "id": job["id"],
                "provider": job["provider"],
                "status": job["status"],
                "requested_by": job["requested_by"],
                "entries": len(job["payload"].get("entries") or []),
                "repair": bool(job["payload"].get("repair")),
                "attempts": job["attempts"],
                "error_class": job["error_class"],
                "created_at": job["created_at"],
                "finished_at": job["finished_at"],
                "items": [
                    {
                        "status": item["status"],
                        "error_class": item["error_class"],
                    }
                    for item in job["items"]
                    if item["status"] not in {"completed", "skipped"}
                ],
            }
            for job in jobs
        ],
        "unsynced_total": len(unsynced),
        "unsynced_units": [
            {
                "local_id": unit["local_id"],
                "date": unit["date"],
                "sync_state": unit["sync_state"],
                "has_error": bool(unit["sync_error"]),
            }
            for unit in unsynced[:_UNIT_LIMIT]
        ],
        **(
            {}
            if since is None
            else {"push_counts": status_counts(db, "plan_push", since)}
        ),
        **(
            {}
            if stuck_before is None
            else {"stuck_jobs": stuck_counts(db, "plan_push", stuck_before)}
        ),
    }


def _skipped_by_intervals(raw_payload: Any) -> bool:
    try:
        payload = json.loads(raw_payload or "{}")
    except TypeError, ValueError:
        return False
    return isinstance(payload, dict) and skips_intervals(payload)


def summarize_garmin_removal(db: Any) -> dict[str, Any]:
    """Counts only: the one-time removal's state, removals and the last run.

    ``past_links_pending`` counts the linked workouts the last run left, by
    the athlete-local day the removal uses: past days and, since #4456, units
    gone or moved past the Garmin horizon.
    """
    try:
        state = json.loads(
            KeyValueRepository(str).get(db, APP_WORKOUT_CLEANUP_KEY) or "{}"
        )
    except TypeError, ValueError:
        state = {}
    state = state if isinstance(state, dict) else {}
    last_run = state.get("last_run_at")
    checked = state.get("checked")
    outcome = state.get("last_outcome")
    return {
        "one_time_done": state.get("done") is True,
        "checked": len(checked) if isinstance(checked, list) else 0,
        "removed": _count(state.get("removed")),
        "last_run_at": last_run if isinstance(last_run, str) else None,
        "last_outcome": outcome if outcome in _OUTCOMES else None,
        "past_links_pending": _count(state.get("pending")),
    }


def summarize_garmin_auto_send(db: Any, today: date) -> dict[str, Any]:
    """Counts only: the automatic Garmin send after a refresh (#4456).

    The last run's time, outcome and sends by kind (created, updated, taken
    from a lost upload, left off after a delete in Garmin Connect, failed,
    stopped by an outage before it was tried), the units it left by reason,
    the sends of ``today`` (none when the last run was another day), the units
    waiting after failing on several days and those removed on purpose.
    """
    values = KeyValueRepository(str)
    try:
        state = json.loads(values.get(db, AUTO_SEND_KEY) or "{}")
        left_off = json.loads(values.get(db, AUTO_OFF_KEY) or "[]")
    except TypeError, ValueError:
        state, left_off = {}, []
    state = _mapping(state)
    last = _mapping(state.get("last"))
    skipped = _mapping(last.get("skipped"))
    outcome = state.get("last_outcome")
    last_run = state.get("last_run_at")
    return {
        "last_run_at": last_run if isinstance(last_run, str) else None,
        "last_outcome": outcome if outcome in _OUTCOMES else None,
        "sent_today": _count(state.get("sent"))
        if state.get("day") == today.isoformat()
        else 0,
        "left_off_units": len(left_off) if isinstance(left_off, list) else 0,
        "backoff_units": len(_mapping(state.get("backoff"))),
        **{
            key: _count(last.get(key))
            for key in (
                "created",
                "updated",
                "reconciled",
                "left_off",
                "failed",
                "stopped",
            )
        },
        "skipped": {
            key: _count(skipped.get(key))
            for key in (
                "blocked",
                "left_off",
                "illness",
                "completed",
                "failed_today",
                "backoff",
                "budget",
            )
        },
    }


def summarize_garmin_own_workouts(db: Any, today: date) -> dict[str, Any]:
    """Counts only: the Garmin workouts this app sent and still links (#4456).

    One link per unit, so a unit never counts twice; ``past`` are the links the
    removal after a refresh still has to take, ``without_day`` those of units
    deleted for good, which carry no day, and ``orphans`` every link whose unit
    can no longer be sent (``planning.garmin_orphans``). ``future_days`` splits
    the links from ``today`` on by how far ahead their day lies.
    """
    days = {"days_0_6": 0, "days_7_13": 0, "days_14_27": 0, "days_28_plus": 0}
    counts = {"total": 0, "past": 0, "future": 0, "without_day": 0}
    for row in planning_store.garmin_link_rows(
        db, ProviderId.GARMIN.value, RemoteEntityKind.PLANNED_UNIT.value
    ):
        counts["total"] += 1
        payload = parse_payload(row["payload"]) if row["unit_id"] else None
        try:
            ahead = (
                date.fromisoformat(str((payload or {}).get("date") or "")[:10]) - today
            ).days
        except ValueError:
            counts["without_day"] += 1
            continue
        if ahead < 0:
            counts["past"] += 1
            continue
        counts["future"] += 1
        band = next(
            (key for key, last in (("days_0_6", 6), ("days_7_13", 13),
             ("days_14_27", 27)) if ahead <= last),
            "days_28_plus",
        )  # fmt: skip
        days[band] += 1
    return {
        **counts,
        "orphans": find_orphans(db, today, limit=0)[1],
        "future_days": days,
    }


def summarize_garmin_strength_push(db: Any, today: str) -> dict[str, Any]:
    """Counts only: how the strength units from ``today`` on were sent (#2850).

    The app sends a strength unit to Garmin as one step per exercise with its
    sets, reps and load (warm-up sets with their own); a unit sent only to
    Intervals.icu reaches the watch through it as a single step without
    exercises (#1802). Past days are left out: their Garmin copies are removed.
    A Garmin unit changed since its push counts as ``changed_since_push``,
    since its stored structure is not what Garmin holds; units imported from
    Intervals.icu were never sent by the app and are left out.
    """
    garmin, intervals = ProviderId.GARMIN.value, ProviderId.INTERVALS.value
    sent = {
        "units": 0,
        "changed_since_push": 0,
        "without_structure": 0,
        "one_exercise": 0,
        "several_exercises": 0,
        "with_kg": 0,
    }
    only = {"units": 0, "without_structure": 0}
    remembered = remembered_exercises(db)
    rows = planning_store.linked_unit_rows(
        db, RemoteEntityKind.PLANNED_UNIT.value, garmin
    )
    for row in rows:
        unit = _strength_unit(row["payload"], today)
        if unit is None:
            continue
        exercises = [
            item
            for item in unit.get("strength_structure") or []
            if isinstance(item, dict)
        ]
        providers = set(str(row["providers"] or "").split(","))
        if garmin in providers:
            sent["units"] += 1
            if garmin_fingerprint(unit, remembered) != row["baseline"]:
                sent["changed_since_push"] += 1
                continue
            sent[_shape(exercises)] += 1
            sent["with_kg"] += any(_kg(item) for item in exercises)
        elif intervals in providers:
            only["units"] += 1
            only["without_structure"] += not exercises
    return {garmin: sent, intervals: only}


def _strength_unit(payload: Any, today: str) -> dict[str, Any] | None:
    """An active, app-made strength unit dated ``today`` or later, else None."""
    try:
        unit = json.loads(payload)
    except TypeError, ValueError:
        return None
    if (
        not isinstance(unit, dict)
        or unit.get("archived")
        or unit.get("local_deleted")
        or unit.get("source") == ProviderId.INTERVALS.value
        or str(unit.get("date") or "")[:10] < today
    ):
        return None
    return unit if planned_sport_environment(unit)[0] is Sport.STRENGTH else None


def _kg(item: dict[str, Any]) -> bool:
    """Whether the exercise or its warm-up sends a weight."""
    warmup = item.get("warmup")
    loads = [item.get("kg"), warmup.get("kg") if isinstance(warmup, dict) else None]
    return any(isinstance(kg, int | float) and kg > 0 for kg in loads)


def _shape(exercises: list[dict[str, Any]]) -> str:
    if not exercises:
        return "without_structure"
    return "one_exercise" if len(exercises) == 1 else "several_exercises"


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0
