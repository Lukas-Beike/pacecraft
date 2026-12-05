"""The one-time origin of the planned run caps (athlete, 2026-12-04, #4523).

``CapOriginBackfill`` is a follow-up stage of the canonical backfill worker,
registered after the #4522 LT1 copy. Its one pass marks each active capped run
unit dated from today: ``lt1`` when its stored cap equals exactly the LT1 rule
on a day since the unit was created, else ``manual``
(``RunLthr.cap_origins``). Each mark is a remote-neutral edit through the
planning owner, stamped ``system:#4523`` in the change history; it keeps the
sync state and writes nothing remote; one planning revision bump follows any
mark. Past units stay untouched. The pass runs
in the worker's transaction, so a failure stores nothing; the state key then
says ``failed`` and the next pass tries again. Once ``complete`` it never runs
again. The state holds counts only.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import date
from typing import Any, Final

from backend import change_history
from backend.activities.hr_cap import (
    HR_CAP_KEY,
    ORIGIN_KEY,
    ORIGIN_LT1,
    ORIGIN_MANUAL,
    stored_cap,
)
from backend.athlete.first_threshold_store import BEGINNING, SPORTS, read_rows
from backend.db import planning_store
from backend.errors import AppError
from backend.planning.repository import parse_payload
from backend.planning.run_hr_cap import capped_focus
from backend.sync.canonical_backfill import BatchReport
from backend.sync.first_threshold_seed import STATE_KEY as SEED_STATE_KEY

STAGE: Final = "cap_origin_backfill"
STATE_KEY: Final = "cap_origin_backfill_state"
SOURCE: Final = "system:#4523"


class CapOriginBackfill:
    """Mark the origin of the planned run caps from today, once ever."""

    stage = STAGE

    def __init__(
        self,
        *,
        key_values: Any,
        cap_origins: Callable[[Any], list[tuple[str, dict[str, Any]]]],
        update_unit: Callable[..., Any],
        clock: Callable[[], str],
        bump_planning_revision: Callable[[Any], None] = lambda _db: None,
    ) -> None:
        self._key_values = key_values
        self._cap_origins = cap_origins
        self._update_unit = update_unit
        self._clock = clock
        # One bump after any mark, so an open plan view reloads (#4523).
        self._bump = bump_planning_revision

    def run_batch(self, db: Any) -> BatchReport:
        """Mark every eligible unit once, in the caller's transaction."""
        if self.state(db).get("status") == "complete":
            return BatchReport(items=0, done=True)
        counts = {"lt1": 0, "manual": 0, "skipped": 0}
        with change_history.collect_changes(SOURCE):
            for local_id, cap in self._cap_origins(db):
                try:
                    self._update_unit(
                        local_id,
                        {HR_CAP_KEY: cap},
                        skip_calendar_conflict=True,
                        bump_planning_revision=False,
                        db=db,
                        remote_neutral=True,
                    )
                except AppError:
                    # Refused before any write (calendar markers): stays manual.
                    counts["skipped"] += 1
                    continue
                counts["lt1" if cap[ORIGIN_KEY] == ORIGIN_LT1 else "manual"] += 1
        marked = counts["lt1"] + counts["manual"]
        if marked:
            self._bump(db)
        self._save(db, {"status": "complete", "counts": counts})
        return BatchReport(items=marked, done=True)

    def mark_failed(self, db: Any) -> None:
        self._save(db, {"status": "failed", "counts": {}})

    def state(self, db: Any) -> dict[str, Any]:
        """The stored state: ``status`` and the ``counts`` of the pass."""
        return _stored_state(self._key_values, db, STATE_KEY)

    def _save(self, db: Any, state: Mapping[str, Any]) -> None:
        self._key_values.set(
            db, STATE_KEY, json.dumps({**state, "at": self._clock()}, sort_keys=True)
        )


def _stored_state(key_values: Any, db: Any, key: str) -> dict[str, Any]:
    text = key_values.get(db, key)
    try:
        state = json.loads(text) if text else {}
    except ValueError:
        return {}
    return state if isinstance(state, dict) else {}


def _status(state: Mapping[str, Any]) -> str:
    status = state.get("status")
    return status if status in ("complete", "failed") else "not_started"


def summarize_first_threshold(key_values: Any, db: Any, today: date) -> dict[str, Any]:
    """The dated LT1 and the cap origins for the diagnostics (#4522, #4523):
    state words and counts only, never a bpm, date or name."""
    seed = _stored_state(key_values, db, SEED_STATE_KEY)
    backfill = _stored_state(key_values, db, STATE_KEY)
    counts = backfill.get("counts")
    counts = counts if isinstance(counts, dict) else {}
    rows = {sport.value: {"rows": 0, "clears": 0, "beginning": 0} for sport in SPORTS}
    for sport, value in read_rows(db):
        entry = rows.get(sport.value)
        if entry is not None:
            entry["rows" if value.bpm is not None else "clears"] += 1
            entry["beginning"] |= int(value.valid_from == BEGINNING)
    origins = {ORIGIN_LT1: 0, ORIGIN_MANUAL: 0, "none": 0}
    for row in planning_store.active_units_from(db, today):
        unit = parse_payload(row["payload"]) or {}
        cap = stored_cap(unit) if capped_focus(unit) else None
        if cap is not None:
            origins[str(cap.get(ORIGIN_KEY, "none"))] += 1
    return {
        "seed": {"status": _status(seed), "stored": int(bool(seed.get("stored")))},
        "rows": rows,
        "cap_origin_backfill": {
            "status": _status(backfill),
            **{
                name: int(counts.get(name) or 0)
                for name in ("lt1", "manual", "skipped")
            },
        },
        "future_capped_runs": origins,
    }
