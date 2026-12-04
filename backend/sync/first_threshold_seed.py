"""The one-time copy of the profile's run LT1 into the dated store (athlete, 2026-12-04, #4522).

``FirstThresholdSeed`` is a follow-up stage of the canonical backfill worker,
registered beside the #4135 store. Its one pass stores the profile's run LT1
(bpm and origin, the legacy percent read as bpm) as a local LT1 valid from the
beginning, stamped ``system:#4522`` in the change history, so every session
keeps the share it had. The pass runs in the worker's transaction, so a failure
stores nothing; the state key then says ``failed`` and the next pass tries
again. Once ``complete`` it never runs again, whatever it found; from then on
the profile's LT1 fields are legacy and read only.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any, Final

from backend import change_history
from backend.athlete.first_threshold_store import FirstThresholdStore
from backend.sync.canonical_backfill import BatchReport

STAGE: Final = "first_threshold_seed"
STATE_KEY: Final = "first_threshold_seed_state"
SEED_SOURCE: Final = "system:#4522"


class FirstThresholdSeed:
    """Copy the profile's run LT1 into the dated store, once ever."""

    stage = STAGE

    def __init__(
        self,
        *,
        key_values: Any,
        store: Callable[[], FirstThresholdStore],
        legacy: Callable[[Any], tuple[float | None, str]],
        clock: Callable[[], str],
    ) -> None:
        self._key_values = key_values
        self._store = store
        self._legacy = legacy
        self._clock = clock

    def run_batch(self, db: Any) -> BatchReport:
        """Store the profile's run LT1 once, in the caller's transaction."""
        if self.state(db).get("status") == "complete":
            return BatchReport(items=0, done=True)
        bpm, origin = self._legacy(db)
        if bpm:
            with change_history.collect_changes(SEED_SOURCE):
                self._store().seed_in_transaction(db, bpm, origin)
        self._save(db, {"status": "complete", "stored": bool(bpm)})
        return BatchReport(items=int(bool(bpm)), done=True)

    def mark_failed(self, db: Any) -> None:
        self._save(db, {"status": "failed", "stored": False})

    def state(self, db: Any) -> dict[str, Any]:
        """The stored state: ``status`` and whether a value was ``stored``."""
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
