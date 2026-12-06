"""How many Garmin calls the app makes, per transport and source (#4765).

Every read of the Personal API and of the unofficial SDK reports its transport and
method name to ``GarminCallCounts.record``, which adds one to a 15-minute bucket
in the key/value store (``garmin_calls_<UTC minute>``). Buckets older than a day
are dropped, so the counts survive an app restart and the diagnostics can say how
many requests the last hour and the last 24 hours held. Counts only: no
parameters, no answers.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Final

from backend.db.repositories import KeyValueRepository

PREFIX: Final = "garmin_calls_"
BUCKET_MINUTES: Final = 15
HOUR: Final = timedelta(hours=1)
DAY: Final = timedelta(hours=24)
_WORD: Final = re.compile(r"[a-z][a-z0-9_]{0,39}")
TRANSPORTS: Final = ("personal", "sdk")


def bucket_key(moment: datetime) -> str:
    """The key of the bucket ``moment`` falls in; keys sort by time."""
    floored = moment.replace(
        minute=moment.minute - moment.minute % BUCKET_MINUTES, second=0, microsecond=0
    )
    return PREFIX + floored.strftime("%Y%m%d%H%M")


class GarminCallCounts:
    """Add one to the current bucket for each Garmin call."""

    def __init__(
        self,
        database_manager: Any,
        key_values: KeyValueRepository,
        now: Callable[[], datetime],
    ) -> None:
        self._database_manager = database_manager
        self._key_values = key_values
        self._now = now
        self._lock = threading.Lock()

    def record(self, transport: str, name: str) -> None:
        """Count one call of method ``name`` over ``transport``."""
        if transport not in TRANSPORTS:
            return
        label = f"{transport}.{name if _WORD.fullmatch(name) else 'other'}"
        moment = self._now()
        key = bucket_key(moment)
        with self._lock, self._database_manager.unit_of_work() as db:
            raw = self._key_values.get(db, key)
            counts = _loads(raw)
            counts[label] = int(counts.get(label) or 0) + 1
            self._key_values.set(db, key, json.dumps(counts, separators=(",", ":")))
            if raw is None:
                # A new bucket: the ones older than a day (and a bucket) go.
                db.execute(
                    "DELETE FROM kv WHERE substr(key, 1, ?) = ? AND key < ?",
                    (len(PREFIX), PREFIX, bucket_key(moment - DAY - HOUR)),
                )


def _loads(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except TypeError, ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def summarize_calls(db: Any, now: datetime) -> dict[str, Any]:
    """Calls of the last hour and the last 24 hours by transport and method; counts only.

    The hour counts the buckets that started within it, so it is the last 45 to
    60 minutes.
    """
    first_day, first_hour = bucket_key(now - DAY), bucket_key(now - HOUR)
    rows = db.execute(
        "SELECT key, value FROM kv WHERE substr(key, 1, ?) = ? AND key >= ?",
        (len(PREFIX), PREFIX, first_day),
    ).fetchall()
    report: dict[str, Any] = {
        window: {transport: {"total": 0, "by_source": {}} for transport in TRANSPORTS}
        for window in ("last_hour", "last_24h")
    }
    for row in rows:
        windows = ["last_24h"] + (["last_hour"] if row["key"] >= first_hour else [])
        for label, count in _loads(row["value"]).items():
            transport, _, name = str(label).partition(".")
            if transport not in TRANSPORTS or not isinstance(count, int):
                continue
            for window in windows:
                part = report[window][transport]
                part["total"] += count
                part["by_source"][name] = part["by_source"].get(name, 0) + count
    return report
