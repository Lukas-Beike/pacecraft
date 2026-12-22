"""Mirror Garmin recovery values into Pacecraft's own Intervals.icu fields (#5132).

The athlete's coach reads Intervals.icu through its MCP connector; Garmin values
Intervals.icu does not hold reach it as private custom wellness fields that
Pacecraft creates once and writes after each Garmin refresh (athlete,
2026-12-22). Intervals.icu standard fields, other sources' fields and the
nutrition totals are never touched.

Reads (``providers/garmin_intervals_fields.py``): the Personal API only, never
the SDK in its place, and a small read-only SDK core through the body write's
session, only with an SDK login (no new login or credential). An SDK failure
leaves only its fields empty.

Fields: ``FIELDS`` names, codes and describes each one. A field is created once a value has been
seen (``IntervalsClient.create_garmin_field``: private, create-only). Before
creating, the athlete's custom items are read: a code already there that the
registry (``REGISTRY_KEY``: code -> item id and type) does not hold is a
collision, counted and never adopted. Before each write the registered items
are read again; one no longer private, of another code or type, copied or gone
is skipped (a mismatch).

Writes: a day's values in its registered fields only
(``IntervalsClient.put_garmin_wellness``); a missing value is left out, never
sent as 0 or null, and a text is a word of a fixed list or a time. The day's
link (``remote_links``, entity ``garmin_wellness_day``) holds the fingerprint of
what Intervals.icu holds, so an unchanged day sends nothing. A failed write
keeps the day's values pending (``PENDING_KEY``) for the five-minute
housekeeping tick. Each Garmin refresh mirrors the last ``WINDOW_DAYS`` days;
the first run backfills ``BACKFILL_DAYS``. Nothing runs without the Intervals.icu
API key and athlete id and the Garmin Personal API key.

Diagnostics (``COUNTS_KEY``) hold counts only: fields created, collisions and
mismatches, days written, how often each field was filled, failures by source
and error class. Never a value and never provider text.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import datetime, timedelta
from typing import Any, Final

from backend.canonical.vocabulary import ProviderId, RemoteEntityKind, RemoteLinkState
from backend.db.remote_links import RemoteLink, RemoteLinkRepository
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError, public_error_contract
from backend.providers.garmin_intervals_fields import FIELDS, read_garmin_values
from backend.providers.intervals import GARMIN_FIELD_ITEM_TYPE, own_garmin_field
from backend.sync.refresh import sync_job_error_class

INTERVALS: Final = ProviderId.INTERVALS.value
KIND: Final = RemoteEntityKind.GARMIN_WELLNESS_DAY
REGISTRY_KEY: Final = "garmin_intervals_fields"
COUNTS_KEY: Final = "garmin_intervals_mirror_counts"
PENDING_KEY: Final = "garmin_intervals_mirror_pending"
BACKFILL_KEY: Final = "garmin_intervals_mirror_backfill_done"
WINDOW_DAYS: Final = 3
BACKFILL_DAYS: Final = 14
RETRY_BATCH: Final = 5
_LOGGER = logging.getLogger("intervals_coach")
_RUN_LOCK = threading.Lock()
_ERROR_CLASS: Final = re.compile(r"[a-z][A-Za-z0-9_:]{0,59}")


def _error_class(error: BaseException) -> str:
    error_class = (
        public_error_contract(error)[1]
        if isinstance(error, AppError)
        else sync_job_error_class(error)
    )
    return error_class if _ERROR_CLASS.fullmatch(error_class) else "other"


def _fingerprint(fields: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


class GarminIntervalsMirror:
    """Mirror recent Garmin values into Pacecraft's own Intervals.icu fields."""

    def __init__(
        self,
        database_manager: Callable[[], Any],
        intervals: Callable[[], Any],
        intervals_configured: Callable[[], bool],
        personal: Callable[[], Any],
        sdk_session: Callable[[], AbstractContextManager[Any]],
        sdk_ready: Callable[[], bool],
        now: Callable[[], datetime],
    ) -> None:
        self._database = database_manager
        self._intervals = intervals
        self._intervals_configured = intervals_configured
        self._personal = personal
        self._sdk_session = sdk_session
        self._sdk_ready = sdk_ready
        self._now = now
        self._links = RemoteLinkRepository()
        self._key_values = KeyValueRepository(lambda: self._now().isoformat())

    # -- the refresh run ----------------------------------------------------

    def mirror(self) -> int:
        """After a Garmin refresh: mirror the last days; returns days written.
        Never raises, so the refresh's own outcome stands."""
        return self._guarded(self._mirror)

    def retry_pending(self) -> int:
        """The housekeeping tick: resend the days whose write failed."""
        return self._guarded(self._retry)

    def _guarded(self, run: Callable[[], int]) -> int:
        if not _RUN_LOCK.acquire(blocking=False):
            return 0
        try:
            if not self._intervals_configured():
                return 0
            return run()
        except Exception as error:  # noqa: BLE001 - a local fault; text never kept
            self._fail("run", error)
            return 0
        finally:
            _RUN_LOCK.release()

    def _mirror(self) -> int:
        personal = self._personal()
        if personal is None:
            return 0
        with self._database().reader() as db:
            backfilled = self._key_values.get(db, BACKFILL_KEY) is not None
        today = self._now().date()
        span = WINDOW_DAYS if backfilled else BACKFILL_DAYS
        days = [today - timedelta(days=offset) for offset in range(span)][::-1]
        session = self._sdk_session if self._sdk_ready() else None
        values = read_garmin_values(personal, session, days, today, self._fail)
        wanted = {code for day in values.values() for code in day}
        client = self._intervals()
        registered = self._fields(client, wanted)
        written = 0
        for day in days:
            key = day.isoformat()
            fields = {c: v for c, v in values[key].items() if c in registered}
            if fields and self._write(client, key, fields, registered):
                written += 1
        if not backfilled:
            with self._database().unit_of_work() as db:
                self._key_values.set(db, BACKFILL_KEY, today.isoformat())
        return written

    def _retry(self) -> int:
        with self._database().reader() as db:
            pending = self._json(db, PENDING_KEY)
        if not pending:
            return 0
        client = self._intervals()
        registered = self._fields(client, set())
        tried = 0
        for day in sorted(pending)[:RETRY_BATCH]:
            tried += 1
            fields = pending[day] if isinstance(pending[day], dict) else {}
            fields = {c: v for c, v in fields.items() if c in registered}
            if fields and not self._write(client, day, fields, registered):
                break  # the service is failing: the next tick tries again
            if not fields:
                self._settle(day, None, None)
        return tried

    # -- Intervals.icu fields -----------------------------------------------

    def _fields(self, client: Any, wanted: set[str]) -> frozenset[str]:
        """The registered fields still Pacecraft's own, after creating the
        wanted ones not yet registered. A code another item holds aborts."""
        items = client.list_custom_items()
        if not isinstance(items, list):
            raise AppError(502, "Invalid Intervals.icu custom items")
        with self._database().reader() as db:
            registry = self._json(db, REGISTRY_KEY)
        by_id = {item.get("id"): item for item in items if isinstance(item, dict)}
        taken = {
            item["content"].get("code")
            for item in by_id.values()
            if isinstance(item.get("content"), dict)
        }
        own = {
            code
            for code, entry in registry.items()
            if isinstance(entry, dict)
            and own_garmin_field(by_id.get(entry.get("id")), code)
        }
        self._note("mismatched_codes", set(registry) - own)
        collisions = set()
        for field in FIELDS:
            if field.code not in wanted or field.code in registry:
                continue
            if field.code in taken:
                collisions.add(field.code)
                continue
            try:
                created = client.create_garmin_field(
                    name=field.name,
                    description=field.description,
                    code=field.code,
                    value_type=field.value_type,
                )
            except Exception as error:  # noqa: BLE001 - provider boundary
                self._fail("create", error)
                continue
            registry[field.code] = {
                "id": created["id"],
                "type": GARMIN_FIELD_ITEM_TYPE,
            }
            with self._database().unit_of_work() as db:
                self._key_values.set(
                    db, REGISTRY_KEY, json.dumps(registry, sort_keys=True)
                )
                self._bump(db, "fields_created")
            own.add(field.code)
        self._note("collision_codes", collisions)
        return frozenset(own)

    # -- Intervals.icu writes -------------------------------------------------

    def _write(
        self, client: Any, day: str, fields: dict[str, Any], registered: frozenset[str]
    ) -> bool:
        fingerprint = _fingerprint(fields)
        with self._database().reader() as db:
            link = self._links.get(db, KIND, day, INTERVALS)
        if (
            link is not None
            and link.sync_state is RemoteLinkState.SYNCED
            and link.baseline_hash == fingerprint
        ):
            self._settle(day, None, None)
            return True
        try:
            client.put_garmin_wellness(day, fields, registered)
        except Exception as error:  # noqa: BLE001 - provider boundary, text never kept
            self._fail("write", error)
            self._settle(day, None, fields)
            return False
        self._settle(day, fingerprint, None, written=fields)
        return True

    def _settle(
        self,
        day: str,
        sent: str | None,
        pending: dict[str, Any] | None,
        *,
        written: dict[str, Any] | None = None,
    ) -> None:
        """Keep a day's outcome: its link, its pending values, the counts."""
        with self._database().unit_of_work() as db:
            queue = self._json(db, PENDING_KEY)
            if pending is not None:
                queue[day] = pending
            else:
                queue.pop(day, None)
            self._key_values.set(db, PENDING_KEY, json.dumps(queue, sort_keys=True))
            link = self._links.get(db, KIND, day, INTERVALS)
            if link is not None or sent is not None or pending is not None:
                self._links.upsert(db, self._link(day, link, sent, pending is not None))
            if written is not None:
                self._count_written(db, written)

    def _link(
        self, day: str, link: RemoteLink | None, sent: str | None, failed: bool
    ) -> RemoteLink:
        """The day's link: synced with what was sent, else as it was (pending
        after a failure)."""
        if sent is not None:
            return RemoteLink(
                KIND,
                day,
                INTERVALS,
                RemoteLinkState.SYNCED,
                remote_id=day,
                baseline_hash=sent,
                last_synced_at=self._now().isoformat(),
            )
        return RemoteLink(
            KIND,
            day,
            INTERVALS,
            RemoteLinkState.PENDING if failed else RemoteLinkState.SYNCED,
            remote_id=day,
            baseline_hash=link.baseline_hash if link else None,
            last_synced_at=link.last_synced_at if link else None,
        )

    def _count_written(self, db: Any, written: dict[str, Any]) -> None:
        """One day written, and each of its fields filled once more."""
        counts = self._json(db, COUNTS_KEY)
        counts["days_written"] = int(counts.get("days_written") or 0) + 1
        filled = counts.get("filled")
        filled = filled if isinstance(filled, dict) else {}
        for code in written:
            filled[code] = int(filled.get(code) or 0) + 1
        counts["filled"] = filled
        self._key_values.set(db, COUNTS_KEY, json.dumps(counts, sort_keys=True))

    # -- counts -------------------------------------------------------------

    def _json(self, db: Any, key: str) -> dict[str, Any]:
        try:
            value = json.loads(self._key_values.get(db, key) or "{}")
        except TypeError, ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def _bump(self, db: Any, name: str) -> None:
        counts = self._json(db, COUNTS_KEY)
        counts[name] = int(counts.get(name) or 0) + 1
        self._key_values.set(db, COUNTS_KEY, json.dumps(counts, sort_keys=True))

    def _note(self, name: str, codes: set[str]) -> None:
        """Keep the current set of codes for a problem (fixed field codes only)."""
        with self._database().unit_of_work() as db:
            counts = self._json(db, COUNTS_KEY)
            counts[name] = sorted(code for code in codes if isinstance(code, str))
            self._key_values.set(db, COUNTS_KEY, json.dumps(counts, sort_keys=True))

    def _fail(self, step: str, error: BaseException) -> None:
        name = f"{step}:{_error_class(error)}"
        _LOGGER.warning(
            "Garmin Intervals mirror step failed",
            extra={
                "event": "garmin_intervals_mirror_error",
                "context": {"error_class": name},
            },
        )
        with self._database().unit_of_work() as db:
            counts = self._json(db, COUNTS_KEY)
            failed = counts.get("failed")
            failed = failed if isinstance(failed, dict) else {}
            failed[name] = int(failed.get(name) or 0) + 1
            counts["failed"] = failed
            self._key_values.set(db, COUNTS_KEY, json.dumps(counts, sort_keys=True))


def summarize_garmin_mirror(db: Any) -> dict[str, Any]:
    """Counts only (#5132): fields registered, created, colliding and mismatched;
    days written, synced and pending; fills per field; failures by step and
    error class. No value, no date and no Intervals.icu or Garmin text."""
    key_values = KeyValueRepository(lambda: "")

    def stored(key: str) -> dict[str, Any]:
        try:
            value = json.loads(key_values.get(db, key) or "{}")
        except TypeError, ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    counts = stored(COUNTS_KEY)
    codes = {field.code for field in FIELDS}

    def numbers(name: str, allowed: Callable[[str], bool]) -> dict[str, int]:
        value = counts.get(name)
        pairs = value.items() if isinstance(value, dict) else []
        return {
            str(key): count
            for key, count in pairs
            if allowed(str(key)) and isinstance(count, int)
        }

    def known_code(key: str) -> bool:
        return key in codes

    def error_class(key: str) -> bool:
        return _ERROR_CLASS.fullmatch(key) is not None

    links = RemoteLinkRepository().list_for_provider(db, INTERVALS, KIND)
    pending = sum(1 for link in links if link.sync_state is RemoteLinkState.PENDING)
    return {
        "fields_registered": len(stored(REGISTRY_KEY)),
        "fields_created": int(counts.get("fields_created") or 0),
        "field_collisions": len(counts.get("collision_codes") or []),
        "field_mismatches": len(counts.get("mismatched_codes") or []),
        "days_written": int(counts.get("days_written") or 0),
        "synced_days": len(links) - pending,
        "pending_days": pending,
        "filled": numbers("filled", known_code),
        "failed": numbers("failed", error_class),
        "backfill_done": key_values.get(db, BACKFILL_KEY) is not None,
    }
