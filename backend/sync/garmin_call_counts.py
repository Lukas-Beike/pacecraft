"""How many Garmin calls the app makes, per transport and source (#4765).

Every read of the Personal API and of the unofficial SDK reports its transport and
method name to ``GarminCallCounts.record``, which adds one to a 15-minute bucket.
The buckets are written to the key/value store (``garmin_calls_<UTC minute>``) by a
timer a minute after the first uncounted call, so a call never waits for the
database and the writes do not keep the read caches from holding; a restart loses
at most the last minute. A read through the Personal API counts each HTTP request
under its method, an SDK method counts once per call, and the calls of the write
sessions (workout and body push) count under ``writes`` (#4787). Buckets
older than a day are dropped, so the diagnostics can say how many requests the last
hour and the last 24 hours held. Counts only: no parameters, no answers.
"""

from __future__ import annotations

import json
import re
import threading
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Final

from backend.db.repositories import KeyValueRepository

PREFIX: Final = "garmin_calls_"
BUCKET_MINUTES: Final = 15
FLUSH_SECONDS: Final = 60.0
HOUR: Final = timedelta(hours=1)
DAY: Final = timedelta(hours=24)
_WORD: Final = re.compile(r"[a-z][a-z0-9_]{0,39}")
TRANSPORTS: Final = ("personal", "sdk", "sdk_write")
# The report names the calls of the write sessions (workout and body push) ``writes``.
REPORT_KEYS: Final = {"personal": "personal", "sdk": "sdk", "sdk_write": "writes"}


def bucket_stamp(moment: datetime) -> str:
    """The UTC minute of the bucket ``moment`` falls in; stamps sort by time."""
    floored = moment.replace(
        minute=moment.minute - moment.minute % BUCKET_MINUTES, second=0, microsecond=0
    )
    return floored.strftime("%Y%m%d%H%M")


def bucket_key(moment: datetime) -> str:
    return f"{PREFIX}{bucket_stamp(moment)}"


class GarminCallCounts:
    """Add one to the current bucket for each Garmin call; flush each minute."""

    def __init__(
        self,
        database_manager: Callable[[], Any],
        key_values: KeyValueRepository,
        now: Callable[[], datetime],
    ) -> None:
        self._database_manager = database_manager
        self._key_values = key_values
        self._now = now
        self._lock = threading.Lock()
        self._pending: dict[str, Counter[str]] = {}
        self._timer: threading.Timer | None = None

    def record(self, transport: str, name: str) -> None:
        """Count one call of method ``name`` over ``transport``."""
        if transport not in TRANSPORTS:
            return
        label = f"{transport}.{name if _WORD.fullmatch(name) else 'other'}"
        with self._lock:
            self._pending.setdefault(bucket_stamp(self._now()), Counter())[label] += 1
            self._schedule_flush()

    def flush(self) -> None:
        """Write the counted calls now; a busy database keeps them for later."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._flush(self._now())
            self._schedule_flush()

    def _schedule_flush(self) -> None:
        """Write the pending counts a minute from now (the lock is held)."""
        if self._timer is None and self._pending:
            self._timer = threading.Timer(FLUSH_SECONDS, self._timed_flush)
            self._timer.daemon = True
            self._timer.start()

    def _timed_flush(self) -> None:
        with self._lock:
            self._timer = None
            self._flush(self._now())
            self._schedule_flush()

    def _flush(self, moment: datetime) -> None:
        if not self._pending:
            return
        try:
            with self._database_manager().unit_of_work(timeout=0) as db:
                for stamp, counts in self._pending.items():
                    key = f"{PREFIX}{stamp}"
                    stored = _loads(self._key_values.get(db, key))
                    for label, count in counts.items():
                        stored[label] = int(stored.get(label) or 0) + count
                    self._key_values.set(
                        db, key, json.dumps(stored, separators=(",", ":"))
                    )
                # The buckets older than a day (and a bucket) go.
                db.execute(
                    "DELETE FROM kv WHERE substr(key, 1, ?) = ? AND key < ?",
                    (len(PREFIX), PREFIX, bucket_key(moment - DAY - HOUR)),
                )
        except Exception:  # noqa: BLE001 - a busy or closed database keeps the counts.
            return
        self._pending.clear()


def _loads(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except TypeError, ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def summarize_calls(db: Any, now: datetime) -> dict[str, Any]:
    """Calls of the last hour and the last 24 hours by transport and method; counts only.

    The hour counts the buckets that started within it, so it is the last 45 to
    60 minutes; the last minute of calls may not be written yet.
    """
    first_day, first_hour = bucket_key(now - DAY), bucket_key(now - HOUR)
    rows = db.execute(
        "SELECT key, value FROM kv WHERE substr(key, 1, ?) = ? AND key >= ?",
        (len(PREFIX), PREFIX, first_day),
    ).fetchall()
    report: dict[str, Any] = {
        window: {key: {"total": 0, "by_source": {}} for key in REPORT_KEYS.values()}
        for window in ("last_hour", "last_24h")
    }
    for row in rows:
        windows = ["last_24h"] + (["last_hour"] if row["key"] >= first_hour else [])
        for label, count in _loads(row["value"]).items():
            transport, _, name = str(label).partition(".")
            if transport not in TRANSPORTS or not isinstance(count, int):
                continue
            for window in windows:
                part = report[window][REPORT_KEYS[transport]]
                part["total"] += count
                part["by_source"][name] = part["by_source"].get(name, 0) + count
    return report
