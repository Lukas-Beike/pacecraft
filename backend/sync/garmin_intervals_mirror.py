"""Mirror Garmin recovery values into Pacecraft's own Intervals.icu fields (#5132).

The athlete's coach reads Intervals.icu through its MCP connector; Garmin values
Intervals.icu does not hold reach it as private custom wellness fields that
Pacecraft creates once and writes after each Garmin refresh (athlete,
2026-12-22). Intervals.icu standard fields, other sources' fields and the
nutrition totals are never touched.

Reads (``providers/garmin_intervals_fields.py``): the Personal API only, never
the SDK in its place, and a small read-only SDK core that only resumes stored
SDK tokens (never an e-mail and password login), at most once a local day from
``SDK_FROM_HOUR`` (after the morning readiness), never while Garmin's rate-limit
pause or this source's capability pause holds; its values are kept for
``BACKFILL_DAYS`` with the days it read (``SDK_KEY``), and a backfill later in
the day reads the days it lacks (#5142); before that hour a backfill stays
open. While Garmin's account-wide rate-limit pause holds nothing is
read. A rate limit or a rejected login stops the reads at once; an SDK failure
or a Personal API rate limit leaves only those fields empty and counts toward
the capability pause (``CAPABILITY_SOURCE`` for the SDK core,
``PERSONAL_CAPABILITY_SOURCE`` for the Personal API reads, each cleared by its
own success).

Fields: ``FIELDS`` names, codes and describes each one. A field is created once a value has been
seen (``IntervalsClient.create_garmin_field``: private, create-only). Before
creating, the athlete's custom items are read: a code already there that the
registry (``REGISTRY_KEY``: code -> item id and type) does not hold is a
collision, counted and never written; the one exception (#5136) adopts the
only item of the code when it is Pacecraft's own lost create: its own private,
uncopied wellness field of this athlete with the exact description
(``_adoptable``). Before each write the registered items
are read again; one no longer private, of another code or type or copied is
skipped (a mismatch); one deleted whose code no item holds leaves the registry
and is created again.

Writes: a day's values in its registered fields only
(``IntervalsClient.put_garmin_wellness``); a missing value is left out, never
sent as 0 or null, and a text is a word of a fixed list or a time. The day's
link (``remote_links``, entity ``garmin_wellness_day``) holds the fingerprint of
what Intervals.icu holds, so an unchanged day sends nothing. A failed write
keeps the day's values pending (``PENDING_KEY``) for the five-minute
housekeeping tick, newest first; a day Intervals.icu rejects for good (a
client error) or older than ``RETRY_DAYS`` is dropped. Each Garmin refresh
mirrors the last ``WINDOW_DAYS`` days; the first run backfills
``BACKFILL_DAYS``, repeated until a run read every Personal API family (a
missing family, HTTP 404, counts as read) and created every field it wanted.
Nothing runs without the Intervals.icu API key and athlete id and the Garmin
Personal API key. A restore keeps the live registry (``registry_before_restore``,
``keep_registry_after_restore``): a field created after the backup stays known.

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
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final

from backend.canonical.vocabulary import ProviderId, RemoteEntityKind, RemoteLinkState
from backend.db.remote_links import RemoteLink, RemoteLinkRepository
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError, public_error_contract
from backend.providers.garmin_capability import (
    NOT_FOUND,
    RATE_LIMITED,
    capability_failure_class,
)
from backend.providers.garmin_intervals_fields import (
    FIELDS,
    SDK_FAMILIES,
    GarminReadHalted,
    MirrorField,
    read_personal_values,
    read_sdk_values,
)
from backend.providers.intervals import (
    GARMIN_FIELD_ITEM_TYPE,
    SOURCE_KEY_CLASSES,
    garmin_field_problem,
    source_key_classes,
)
from backend.sync.garmin import GARMIN_CAPABILITY_PAUSE_SECONDS
from backend.sync.refresh import sync_job_error_class

INTERVALS: Final = ProviderId.INTERVALS.value
KIND: Final = RemoteEntityKind.GARMIN_WELLNESS_DAY
REGISTRY_KEY: Final = "garmin_intervals_fields"
COUNTS_KEY: Final = "garmin_intervals_mirror_counts"
PENDING_KEY: Final = "garmin_intervals_mirror_pending"
BACKFILL_KEY: Final = "garmin_intervals_mirror_backfill_done"
WINDOW_DAYS: Final = 3
BACKFILL_DAYS: Final = 14
SDK_KEY: Final = "garmin_intervals_mirror_sdk"
RETRY_BATCH: Final = 5
# A pending day older than this is dropped, not retried.
RETRY_DAYS: Final = 14
# The SDK core runs once a local day, on the first refresh from this hour, so
# the morning readiness is there.
SDK_FROM_HOUR: Final = 9
# Capability source of the SDK core: three rate limits in a row pause it.
CAPABILITY_SOURCE: Final = "intervals_mirror"
# Capability source of the Personal API reads: a read that ends clears it, so
# rate limits apart from each other never climb Garmin's ladder.
PERSONAL_CAPABILITY_SOURCE: Final = "intervals_mirror_personal"
# Error classes Intervals.icu gives a write it will never accept.
_REJECTED: Final = frozenset(
    {
        "upstream_rejected",
        "upstream_not_found",
        "client_error",
        "training_writes_stopped",
    }
)
_CODES: Final = {field.code: field for field in FIELDS}
SENT, UNCHANGED, PENDING, DROPPED = "sent", "unchanged", "pending", "dropped"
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
        sync_state: Any,
        now: Callable[[], datetime],
    ) -> None:
        self._database = database_manager
        self._intervals = intervals
        self._intervals_configured = intervals_configured
        self._personal = personal
        self._sdk_session = sdk_session
        self._sdk_ready = sdk_ready
        # ``GarminSyncStateService``: Garmin's rate-limit and capability pauses.
        self._sync_state = sync_state
        self._now = now
        # This run's failures (step, error), for the backfill decision.
        self._errors: list[tuple[str, BaseException]] = []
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
        self._errors = []
        self._reopen_for_sdk_days()
        with self._database().reader() as db:
            backfilled = self._key_values.get(db, BACKFILL_KEY) is not None
        today = self._now().date()
        span = WINDOW_DAYS if backfilled else BACKFILL_DAYS
        days = [(today - timedelta(days=n)).isoformat() for n in range(span)][::-1]
        values: dict[str, dict[str, Any]] = {day: {} for day in days}
        halted = self._read_personal(personal, values)
        sdk_covered = self._add_sdk_values(values, today.isoformat(), halted)
        wanted = {code for day in values.values() for code in day}
        client = self._intervals()
        registered = self._fields(client, wanted, note_collisions=True)
        written = 0
        for day in days:
            fields = {c: v for c, v in values[day].items() if c in registered}
            outcome = self._write(client, day, fields, registered) if fields else None
            if outcome in {SENT, UNCHANGED}:
                written += 1
        if not backfilled and not halted and sdk_covered and not self._incomplete():
            with self._database().unit_of_work() as db:
                self._key_values.set(db, BACKFILL_KEY, today.isoformat())
        return written

    def _read_personal(self, personal: Any, values: dict[str, dict[str, Any]]) -> bool:
        """Read the Personal API families; True when Garmin holds the reads:
        its account-wide rate-limit pause (nothing is read; the kept SDK values
        are still written), or a rate limit or rejected key met now (a rate
        limit starts the capability ladder)."""
        if self._sync_state.rate_limit_until() is not None:
            return True
        try:
            read_personal_values(personal, values, self._fail)
        except GarminReadHalted as stop:
            cause = stop.__cause__
            if cause and capability_failure_class(cause) == RATE_LIMITED:
                self._capability(PERSONAL_CAPABILITY_SOURCE, cause)
            return True
        self._capability(PERSONAL_CAPABILITY_SOURCE, None)
        return False

    def _incomplete(self) -> bool:
        """Whether a Personal API family or a field creation failed this run; a
        family Garmin does not serve (HTTP 404) counts as read."""
        return any(
            step == "create"
            or (
                step.startswith("read_")
                and step[5:] not in SDK_FAMILIES
                and capability_failure_class(error) != NOT_FOUND
            )
            for step, error in self._errors
        )

    def _add_sdk_values(
        self, values: dict[str, dict[str, Any]], today: str, halted: bool
    ) -> bool:
        """Add the SDK core's values, kept for ``BACKFILL_DAYS`` (#5142): read
        once a local day from ``SDK_FROM_HOUR`` for the span, and on a later
        run of the day for the span's days it has not read yet (a backfill
        after the day's window). A day asked today is not asked again that day,
        whatever the answer, so a failed read opens no session per refresh.
        False while the span has unread days that only the hour keeps it from
        reading, so the backfill stays open."""
        with self._database().reader() as db:
            kept = self._json(db, SDK_KEY)
        cached, read = _kept_sdk(kept, today)
        new_day = kept.get("day") != today
        tried = set() if new_day else _days(kept.get("tried"))
        unread = [day for day in values if day not in read | tried]
        after_hour = self._now().hour >= SDK_FROM_HOUR
        usable = not halted and self._sdk_ready() and not self._sdk_paused()
        if after_hour and usable and (new_day or unread):
            fresh: dict[str, dict[str, Any]] = {
                day: {} for day in (values if new_day else unread)
            }
            done = self._read_sdk(fresh, today)
            read |= set(fresh) if done else set()
            cached.update({d: {**cached.get(d, {}), **v} for d, v in fresh.items()})
            kept = {
                "day": today,
                "values": cached,
                "read": sorted(read),
                "tried": sorted(tried | set(fresh)),
            }
            with self._database().unit_of_work() as db:
                self._key_values.set(db, SDK_KEY, json.dumps(kept, sort_keys=True))
        for day in values.keys() & cached.keys():
            values[day].update(cached[day])
        # Only the hour holds the backfill: a read that failed is counted and
        # does not keep the span's Personal API reads going.
        return after_hour or not usable or all(day in read for day in values)

    def _reopen_for_sdk_days(self) -> None:
        """Once (#5142): a cache from before it, without its read days and
        with fewer kept days than the backfill span, reopens a closed
        backfill, so the SDK days it never kept are filled; the cache then
        names its read days and never reopens it again."""
        with self._database().reader() as db:
            kept = self._json(db, SDK_KEY)
        if "values" not in kept or "read" in kept:
            return
        stored = kept["values"] if isinstance(kept["values"], dict) else {}
        migrated = {**kept, "read": sorted(_days(list(stored)))}
        with self._database().unit_of_work() as db:
            self._key_values.set(db, SDK_KEY, json.dumps(migrated, sort_keys=True))
            if len(stored) < BACKFILL_DAYS:
                self._key_values.delete(db, BACKFILL_KEY)

    def _read_sdk(self, fresh: dict[str, dict[str, Any]], today: str) -> bool:
        """One SDK core read into ``fresh``; True when it completed (a failed
        family stays empty), told to the capability state either way."""
        try:
            with self._sdk_session() as sdk:
                read_sdk_values(sdk, fresh, today, self._fail)
        except GarminReadHalted as stop:
            self._capability(CAPABILITY_SOURCE, stop.__cause__)
            return False
        except Exception as error:  # noqa: BLE001 - only the SDK fields stay empty
            self._fail("sdk_session", error)
            self._capability(CAPABILITY_SOURCE, error)
            return False
        self._capability(CAPABILITY_SOURCE, None)
        return True

    def _sdk_paused(self) -> bool:
        """Garmin's rate-limit pause or this source's capability pause."""
        limited = self._sync_state.last_rate_limit()
        if limited is not None:
            if limited.tzinfo is None:
                limited = limited.replace(tzinfo=UTC)
            pause = timedelta(seconds=GARMIN_CAPABILITY_PAUSE_SECONDS)
            if self._now() - limited < pause:
                return True
        return not self._sync_state.capability_allowed(CAPABILITY_SOURCE)

    def _capability(self, source: str, error: BaseException | None) -> None:
        """Tell Garmin's capability state how the SDK core or the Personal API
        reads (``source``) ended."""
        try:
            if error is None:
                self._sync_state.record_capability_success(source)
            else:
                self._sync_state.record_capability_failure(source, error)
        except Exception:  # noqa: BLE001 - keep the run's outcome
            _LOGGER.warning(
                "Garmin Intervals mirror state not recorded",
                extra={"event": "garmin_intervals_mirror_error"},
            )

    def _retry(self) -> int:
        with self._database().reader() as db:
            pending = self._json(db, PENDING_KEY)
        if not pending:
            return 0
        oldest = (self._now().date() - timedelta(days=RETRY_DAYS)).isoformat()
        for day in [day for day in pending if day < oldest]:
            self._settle(day, None, None)
            self._count("days_dropped")
        days = sorted((day for day in pending if day >= oldest), reverse=True)
        if not days:
            return 0
        client = self._intervals()
        registered = self._fields(client, set())
        tried = 0
        for day in days[:RETRY_BATCH]:
            tried += 1
            fields = pending[day] if isinstance(pending[day], dict) else {}
            fields = {c: v for c, v in fields.items() if c in registered}
            if not fields:
                self._settle(day, None, None)
            elif self._write(client, day, fields, registered) == PENDING:
                break  # the service is failing: the next tick tries again
        return tried

    # -- Intervals.icu fields -----------------------------------------------

    def _fields(
        self, client: Any, wanted: set[str], *, note_collisions: bool = False
    ) -> frozenset[str]:
        """The registered fields still Pacecraft's own, after creating the
        wanted ones not yet registered. A code another item holds aborts."""
        items = client.list_custom_items()
        if not isinstance(items, list):
            raise AppError(502, "Invalid Intervals.icu custom items")
        with self._database().reader() as db:
            registry = self._json(db, REGISTRY_KEY)
        by_id = {item.get("id"): item for item in items if isinstance(item, dict)}
        holders = _by_code(by_id.values())
        taken = set(holders)
        athlete = client.own_athlete()
        registry = self._drop_gone(registry, by_id, taken)
        own = {
            code
            for code, entry in registry.items()
            if isinstance(entry, dict)
            and code in _CODES
            and garmin_field_problem(
                by_id.get(entry.get("id")), code, _CODES[code].value_type, athlete
            )
            is None
        }
        self._note("mismatched_codes", set(registry) - own)
        collisions: dict[str, str] = {}
        for field in FIELDS:
            if field.code not in wanted or field.code in registry:
                continue
            if field.code not in taken:
                if self._create(client, field, registry):
                    own.add(field.code)
                continue
            found, reason = _adoptable(field, holders[field.code], athlete)
            if found is None:
                collisions[field.code] = reason
                continue
            self._register(registry, field.code, found, "fields_adopted")
            own.add(field.code)
        if note_collisions:
            self._note("collision_codes", set(collisions))
            sources = [
                source_key_classes(holders[code][0], athlete)
                for code, reason in collisions.items()
                if reason.startswith("not_own_from_athlete")
            ]
            self._note_reasons(collisions, sources)
        return frozenset(own)

    def _drop_gone(
        self, registry: dict[str, Any], by_id: dict[Any, Any], taken: set[Any]
    ) -> dict[str, Any]:
        """A registered field deleted in Intervals.icu whose code no item holds
        leaves the registry, so it is created again (still create-only)."""
        gone = {
            code
            for code, entry in registry.items()
            if code not in taken
            and not (isinstance(entry, dict) and entry.get("id") in by_id)
        }
        if not gone:
            return registry
        kept = {code: entry for code, entry in registry.items() if code not in gone}
        with self._database().unit_of_work() as db:
            self._key_values.set(db, REGISTRY_KEY, json.dumps(kept, sort_keys=True))
        return kept

    def _create(
        self, client: Any, field: MirrorField, registry: dict[str, Any]
    ) -> bool:
        """Create one field and register it; False when the create failed."""
        try:
            created = client.create_garmin_field(
                name=field.name,
                description=field.description,
                code=field.code,
                value_type=field.value_type,
            )
        except Exception as error:  # noqa: BLE001 - provider boundary
            self._fail("create", error)
            return False
        self._register(registry, field.code, created, "fields_created")
        return True

    def _register(
        self, registry: dict[str, Any], code: str, item: dict[str, Any], count: str
    ) -> None:
        """Keep a field Pacecraft created or adopted: its id and type. A new
        field reopens the backfill, so the next refresh fills its last
        ``BACKFILL_DAYS`` (unchanged days stay unsent by their fingerprints)."""
        registry[code] = {"id": item["id"], "type": GARMIN_FIELD_ITEM_TYPE}
        with self._database().unit_of_work() as db:
            self._key_values.set(db, REGISTRY_KEY, json.dumps(registry, sort_keys=True))
            self._key_values.delete(db, BACKFILL_KEY)
            self._bump(db, count)

    # -- Intervals.icu writes -------------------------------------------------

    def _write(
        self, client: Any, day: str, fields: dict[str, Any], registered: frozenset[str]
    ) -> str:
        """Bring one day in line: ``sent``, ``unchanged``, ``pending`` (retried
        later) or ``dropped`` (Intervals.icu rejects it for good)."""
        with self._database().reader() as db:
            link = self._links.get(db, KIND, day, INTERVALS)
            registry = self._json(db, REGISTRY_KEY)
        # The field ids count too: a field created again is filled again.
        ids = {code: (registry.get(code) or {}).get("id") for code in fields}
        fingerprint = _fingerprint({"fields": fields, "ids": ids})
        if (
            link is not None
            and link.sync_state is RemoteLinkState.SYNCED
            and link.baseline_hash == fingerprint
        ):
            self._settle(day, None, None)
            return UNCHANGED
        try:
            client.put_garmin_wellness(day, fields, registered)
        except Exception as error:  # noqa: BLE001 - provider boundary, text never kept
            self._fail("write", error)
            if _error_class(error) in _REJECTED:
                self._settle(day, None, None)
                self._count("days_dropped")
                return DROPPED
            self._settle(day, None, fields)
            return PENDING
        self._settle(day, fingerprint, None, written=fields)
        return SENT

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

    def _count(self, name: str) -> None:
        with self._database().unit_of_work() as db:
            self._bump(db, name)

    def _note(self, name: str, codes: set[str]) -> None:
        """Keep the current set of codes for a problem (fixed field codes only)."""
        with self._database().unit_of_work() as db:
            counts = self._json(db, COUNTS_KEY)
            counts[name] = sorted(code for code in codes if isinstance(code, str))
            self._key_values.set(db, COUNTS_KEY, json.dumps(counts, sort_keys=True))

    def _note_reasons(
        self, collisions: dict[str, str], sources: list[list[str]]
    ) -> None:
        """Keep why each colliding code was not adopted: counts by a fixed
        reason (``collision:duplicate``, ``collision:description`` or
        ``collision:not_own_<check>``) and, for a refused ``from_athlete``,
        the classes of its filled keys (#5151); never a value."""
        reasons: dict[str, int] = {}
        for reason in collisions.values():
            name = f"collision:{reason}"
            reasons[name] = reasons.get(name, 0) + 1
        keys: dict[str, int] = {}
        for found in sources:
            for name in found:
                keys[name] = keys.get(name, 0) + 1
        with self._database().unit_of_work() as db:
            counts = self._json(db, COUNTS_KEY)
            counts["collision_reasons"] = reasons
            counts["collision_source_keys"] = keys
            self._key_values.set(db, COUNTS_KEY, json.dumps(counts, sort_keys=True))

    def _fail(self, step: str, error: BaseException) -> None:
        self._errors.append((step, error))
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


def _kept_sdk(
    kept: dict[str, Any], today: str
) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """The SDK core's kept values and read days of the last ``BACKFILL_DAYS``
    (#5142); a cache from before names no read days, so its kept days count."""
    oldest = (date.fromisoformat(today) - timedelta(days=BACKFILL_DAYS - 1)).isoformat()
    stored = kept.get("values")
    cached: dict[str, dict[str, Any]] = {
        day: found
        for day, found in (stored.items() if isinstance(stored, dict) else [])
        if isinstance(day, str) and day >= oldest and isinstance(found, dict)
    }
    listed = kept.get("read")
    days = _days(listed if isinstance(listed, list) else list(cached))
    return cached, {day for day in days if day >= oldest}


def _days(listed: Any) -> set[str]:
    """The ISO days of a kept list; anything else is none."""
    if not isinstance(listed, list):
        return set()
    return {day for day in listed if isinstance(day, str)}


def _by_code(items: Iterable[dict[str, Any]]) -> dict[Any, list[dict[str, Any]]]:
    """The custom items holding each code (Intervals.icu allows one twice)."""
    holders: dict[Any, list[dict[str, Any]]] = {}
    for item in items:
        if isinstance(item.get("content"), dict):
            holders.setdefault(item["content"].get("code"), []).append(item)
    return holders


def _adoptable(
    field: MirrorField, holders: list[dict[str, Any]], athlete: dict[str, str]
) -> tuple[dict[str, Any] | None, str]:
    """The one existing item an unregistered code may be adopted from (#5136):
    Pacecraft's own create whose answer was lost. It must be the only item of
    the code, pass the ownership check (wellness field, private, not copied,
    this athlete, code and content type) and carry Pacecraft's exact
    description; anything else stays a collision, with the fixed reason it
    failed (``duplicate``, ``not_own_<check>`` or ``description``)."""
    if len(holders) != 1:
        return None, "duplicate"
    item = holders[0]
    problem = garmin_field_problem(item, field.code, field.value_type, athlete)
    if problem is not None:
        return None, f"not_own_{problem}"
    if item.get("description") != field.description:
        return None, "description"
    return item, ""


def registry_before_restore(database_manager: Any) -> dict[str, Any]:
    """The live field registry, read before a restore replaces the database."""
    try:
        with database_manager.reader() as db:
            value = json.loads(
                KeyValueRepository(lambda: "").get(db, REGISTRY_KEY) or "{}"
            )
        return value if isinstance(value, dict) else {}
    except Exception:  # noqa: BLE001 - never stops a restore
        _LOGGER.warning(
            "Garmin Intervals registry unreadable before restore",
            extra={"event": "garmin_intervals_mirror_error"},
        )
        return {}


def keep_registry_after_restore(
    database_manager: Any, live: dict[str, Any], now: Callable[[], str]
) -> None:
    """Carry the live registry into the restored database: a field created
    after the backup stays Pacecraft's own instead of a lasting collision. Each
    entry is checked again (``garmin_field_problem``) before the next write. Never
    raises: the restore is complete."""
    try:
        if not live:
            return
        key_values = KeyValueRepository(now)
        with database_manager.unit_of_work() as db:
            try:
                restored = json.loads(key_values.get(db, REGISTRY_KEY) or "{}")
            except TypeError, ValueError:
                restored = {}
            merged = {**(restored if isinstance(restored, dict) else {}), **live}
            key_values.set(db, REGISTRY_KEY, json.dumps(merged, sort_keys=True))
    except Exception:  # noqa: BLE001 - the restore is already done
        _LOGGER.warning(
            "Garmin Intervals registry not kept after restore",
            extra={"event": "garmin_intervals_mirror_error"},
        )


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
        "fields_adopted": int(counts.get("fields_adopted") or 0),
        "field_collisions": len(counts.get("collision_codes") or []),
        "collisions_by_reason": numbers("collision_reasons", error_class),
        "collision_source_keys": numbers(
            "collision_source_keys", SOURCE_KEY_CLASSES.__contains__
        ),
        "field_mismatches": len(counts.get("mismatched_codes") or []),
        "days_written": int(counts.get("days_written") or 0),
        "days_dropped": int(counts.get("days_dropped") or 0),
        "synced_days": len(links) - pending,
        "pending_days": pending,
        "filled": numbers("filled", known_code),
        "failed": numbers("failed", error_class),
        "backfill_done": key_values.get(db, BACKFILL_KEY) is not None,
    }
