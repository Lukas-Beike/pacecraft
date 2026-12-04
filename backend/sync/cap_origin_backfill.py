"""The one-time origin of the planned run caps (athlete, 2026-12-04, #4523).

``CapOriginBackfill`` is a follow-up stage of the canonical backfill worker,
registered after the #4522 LT1 copy. Its one pass marks each active capped run
unit dated from today: ``lt1`` when its stored cap equals exactly the LT1 rule
on a day since the unit was created, else ``manual``
(``RunLthr.cap_origins``). Each mark is a remote-neutral edit through the
planning owner, stamped ``system:#4523`` in the change history; it keeps the
sync state and writes nothing remote. Past units stay untouched. The pass runs
in the worker's transaction, so a failure stores nothing; the state key then
says ``failed`` and the next pass tries again. Once ``complete`` it never runs
again. The state holds counts only.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any, Final

from backend import change_history
from backend.activities.hr_cap import HR_CAP_KEY, ORIGIN_KEY, ORIGIN_LT1
from backend.errors import AppError
from backend.sync.canonical_backfill import BatchReport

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
    ) -> None:
        self._key_values = key_values
        self._cap_origins = cap_origins
        self._update_unit = update_unit
        self._clock = clock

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
        self._save(db, {"status": "complete", "counts": counts})
        return BatchReport(items=counts["lt1"] + counts["manual"], done=True)

    def mark_failed(self, db: Any) -> None:
        self._save(db, {"status": "failed", "counts": {}})

    def state(self, db: Any) -> dict[str, Any]:
        """The stored state: ``status`` and the ``counts`` of the pass."""
        text = self._key_values.get(db, STATE_KEY)
        try:
            state = json.loads(text) if text else {}
        except ValueError:
            return {}
        return state if isinstance(state, dict) else {}

    def _save(self, db: Any, state: Mapping[str, Any]) -> None:
        self._key_values.set(
            db, STATE_KEY, json.dumps({**state, "at": self._clock()}, sort_keys=True)
        )
