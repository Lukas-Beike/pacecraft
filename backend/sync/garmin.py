"""Dependency-light Garmin snapshot preparation helpers."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from backend.activities.duplicates import deduplicate_api_records
from backend.athlete.local_date import iso_date_prefix
from backend.canonical.garmin_payload import (
    REPLACE_SECTIONS,
)
from backend.canonical.section_items import merge_records
from backend.canonical.vocabulary import GARMIN_ID
from backend.config import Config
from backend.db import garmin_activity_store, garmin_store
from backend.db.manager import DatabaseManager
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError
from backend.observability import Redactor
from backend.performance.freshness import GarminSyncStatus
from backend.provider_credentials import GARMIN_PERSONAL_KEY_REJECTED_KEY
from backend.providers.garmin import (
    merge_weight_snapshots,
)
from backend.providers.garmin_capability import (
    GARMIN_LAST_RATE_LIMIT_KEY,
    GARMIN_RATE_LIMIT_UNTIL_KEY,
    RATE_LIMIT_BACKOFF_SECONDS,
    RATE_LIMITED,
    WELLNESS_BACKFILL_PREFIX,
    capability_failure_class,
    capability_key,
    clear_capability_state,
)
from backend.providers.garmin_health_mapping import weigh_in_days
from backend.sync.daily import DailySyncMarkerService
from backend.sync.garmin_payload_metrics import (
    garmin_source_observed_at,
)
from backend.sync.garmin_snapshot_writer import GarminSnapshotWriter
from backend.sync.state import SyncStateRepository, last_error_key, last_sync_key

GARMIN_CAPABILITY_FAILURE_LIMIT = 3
# What a refresh the Garmin rate limit cut short tells the athlete; the card adds the next attempt (#4735).
RATE_LIMIT_DETAIL = "Garmin bremst Abrufe gerade (zu viele Anfragen)."
GARMIN_CAPABILITY_PAUSE_SECONDS = 24 * 60 * 60
GARMIN_INITIAL_SYNC_DAYS = 84
GARMIN_CATCHUP_MAX_DAYS = 90
# The days of Garmin read-window sections that the performance views load.
RECENT_VIEW_DAYS = 90
# The first refresh of a local day re-reads this many days, so values a watch
# uploads late replace the partial ones already stored for those days.
GARMIN_RECONCILIATION_DAYS = 7
# Collections every refresh window must cover before it counts as current.
GARMIN_WINDOW_SOURCES = frozenset({"activities"})

GARMIN_COLLECTION_SOURCES = ("activities", "daily_stats")
GARMIN_METRIC_SOURCES = ("weight",)


def merge_sources(
    payload: dict[str, Any], previous: dict[str, Any], stored: frozenset[str]
) -> None:
    """Retain source-owned freshness across partial reads/backfills.

    ``previous`` is the stored Garmin state and
    ``stored`` names the sections that hold rows. The payload keeps only what this
    read fetched: records of earlier reads stay in their rows.
    """
    freshness = {
        source: dict(details)
        for source, details in (previous.get("source_freshness") or {}).items()
    }
    failed = {
        error.get("source")
        for error in payload.get("errors") or []
        if isinstance(error, dict)
    }
    provider_sync = payload.get("provider_sync") or {}
    pagination = provider_sync.get("pagination") or {}
    for source in (*GARMIN_COLLECTION_SOURCES, *GARMIN_METRIC_SOURCES):
        _merge_garmin_source(payload, stored, freshness, failed, pagination, source)
    payload["source_freshness"] = freshness
    if previous.get("start") and payload.get("start"):
        payload["start"] = min(str(previous["start"]), str(payload["start"]))


def _daily_metrics_due(state: dict[str, Any], today: date) -> bool:
    provider_sync = state.get("provider_sync")
    marker = (
        provider_sync.get("daily_metrics_on")
        if isinstance(provider_sync, dict)
        else None
    )
    try:
        return date.fromisoformat(str(marker)) < today
    except TypeError, ValueError:
        return True


def _wide_run_today(run: Any, today: date) -> bool:
    """Return whether a run read at least the reconciliation span ending today."""
    try:
        start = date.fromisoformat(str(run["start"]))
        end = date.fromisoformat(str(run["end"]))
    except KeyError, TypeError, ValueError:
        return False
    return end == today and (today - start).days + 1 >= GARMIN_RECONCILIATION_DAYS


def _source_failed(errors: Any, source: str) -> bool:
    return any(
        isinstance(error, dict) and error.get("source") == source
        for error in errors or []
    )


def _keep_daily_read_window(
    provider_sync: dict[str, Any],
    previous_sync: dict[str, Any],
    errors: Any,
    today: date,
) -> None:
    """Remember the wide window the day's first run read, past later one-day runs.

    The window vouches for the previous days' stored daily stats (the resting
    calories behind the running-day projection). It is kept for the local day
    only. A wide run whose daily-stats read failed records ``None``, so later
    runs of the day gain no coverage; only a state stored before the window was
    recorded gets the reconciliation span of the day's first run.
    """
    run = provider_sync["read_window"]
    today_text = today.isoformat()
    kept = previous_sync.get("daily_read_window")
    kept_today = isinstance(kept, dict) and str(kept.get("end")) == today_text
    if "daily_metrics_on" in provider_sync and _wide_run_today(run, today):
        if _source_failed(errors, "daily_stats"):
            provider_sync["daily_read_window"] = kept if kept_today else None
        else:
            provider_sync["daily_read_window"] = dict(run)
    elif previous_sync.get("daily_metrics_on") != today_text:
        return
    elif "daily_read_window" not in previous_sync:
        span_start = today - timedelta(days=GARMIN_RECONCILIATION_DAYS - 1)
        provider_sync["daily_read_window"] = {
            "start": span_start.isoformat(),
            "end": today_text,
        }
    elif kept is None or kept_today:
        provider_sync["daily_read_window"] = kept


def _keep_daily_state(
    provider_sync: dict[str, Any], previous_sync: dict[str, Any]
) -> None:
    """A run that is not the day's reconciling read keeps the day it last ran."""
    if "daily_metrics_on" not in provider_sync and previous_sync.get(
        "daily_metrics_on"
    ):
        provider_sync["daily_metrics_on"] = previous_sync["daily_metrics_on"]


class GarminPayloadService:
    """Read local Garmin state and prepare collected payloads for persistence."""

    def __init__(
        self,
        database_manager: DatabaseManager,
        key_value_repository: KeyValueRepository,
        sync_state_repository: SyncStateRepository,
        local_today: Callable[[], date],
    ) -> None:
        self._database_manager = database_manager
        self._key_value_repository = key_value_repository
        self._sync_state_repository = sync_state_repository
        self._local_today = local_today

    def state(self) -> dict[str, Any]:
        """Return the small stored Garmin state: freshness, sync metadata, errors."""
        with self._database_manager.reader() as db:
            return garmin_store.read_state(db)

    def view(
        self,
        sources: Iterable[str],
        *,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        """Return the Garmin state plus only the named stored sections.

        The bounded read-window sections honour the inclusive ISO day range.
        """
        with self._database_manager.reader() as db:
            return garmin_store.read_view(db, sources, start=start, end=end)

    def sync_status(self) -> GarminSyncStatus:
        """Return the stored Garmin sync status; no section or value is read."""
        with self._database_manager.reader() as db:
            return self.sync_status_in(db)

    def sync_status_in(self, db: Any) -> GarminSyncStatus:
        """Read ``sync_status`` inside the caller's transaction."""
        return GarminSyncStatus.from_state(
            garmin_store.read_state(db), stored_sections=garmin_store.section_names(db)
        )

    def automatic_sync_days(self, minimum_days: int) -> int:
        return self.automatic_sync_window(minimum_days)[0]

    def daily_metrics_due(self) -> bool:
        """Return whether no refresh has reconciled the recent window on this local day."""
        return _daily_metrics_due(self.state(), self._local_today())

    def known_activity_ids(self, days: int) -> frozenset[str]:
        """Return the stored Garmin activity IDs of the last ``days`` local days."""
        start = self._local_today() - timedelta(days=max(1, days))
        with self._database_manager.reader() as db:
            return frozenset(garmin_activity_store.read_ids(db, start))

    def automatic_sync_window(self, minimum_days: int) -> tuple[int, date | None]:
        """Return a bounded, contiguous refresh window for the oldest collection.

        The first refresh of a local day widens the window to the reconciliation
        span; later refreshes read from the last covered day.
        """
        snapshot = self.state()
        if _daily_metrics_due(snapshot, self._local_today()):
            minimum_days = max(minimum_days, GARMIN_RECONCILIATION_DAYS)
        freshness = snapshot.get("source_freshness") or {}
        optional = set(freshness) & {"daily_stats"}
        last_read = (snapshot.get("provider_sync") or {}).get("pagination")
        if isinstance(last_read, dict) and "daily_stats" in last_read:
            # A source the current transport no longer serves keeps its stored
            # coverage but must not pin the window to its old end. Only a run that
            # read the daily summaries tells this; a backfill chunk skips them.
            optional &= set(last_read)
        sources = GARMIN_WINDOW_SOURCES | optional
        today = self._local_today()
        oldest_end: date | None = None
        for source in sources:
            coverage = freshness.get(source, {})
            try:
                start = date.fromisoformat(coverage["synced_start"])
                end = date.fromisoformat(coverage["synced_end"])
            except KeyError, TypeError, ValueError:
                return max(minimum_days, GARMIN_INITIAL_SYNC_DAYS), None
            if (end - start).days + 1 < GARMIN_INITIAL_SYNC_DAYS:
                return max(minimum_days, GARMIN_INITIAL_SYNC_DAYS), None
            oldest_end = end if oldest_end is None else min(oldest_end, end)
        if oldest_end is None:
            return minimum_days, None
        span = (today - oldest_end).days + 1
        if span <= GARMIN_CATCHUP_MAX_DAYS:
            return max(minimum_days, span), None
        return GARMIN_CATCHUP_MAX_DAYS, oldest_end + timedelta(
            days=GARMIN_CATCHUP_MAX_DAYS - 1
        )

    def awaited_run_status(
        self, days: int, end_date: date | None, synced_at: str | None
    ) -> str | None:
        """Return the stored run's status if it completely read the window.

        ``None`` means the run from ``synced_at`` is no longer the latest
        snapshot or did not completely read the window's core collections. The
        run's own ``read_window`` is checked, not the merged snapshot range, so
        coverage from an older run cannot vouch for it; empty but complete
        reads still count. A failed collection outside the window's core makes
        the run ``partial``.
        """
        snapshot = self.state()
        if not synced_at or snapshot.get("synced_at") != synced_at:
            return None
        end = end_date or self._local_today()
        start = end - timedelta(days=days - 1)
        provider_sync = snapshot.get("provider_sync") or {}
        read_window = provider_sync.get("read_window") or {}
        try:
            covered = (
                date.fromisoformat(read_window["start"]) <= start
                and date.fromisoformat(read_window["end"]) >= end
            )
        except KeyError, TypeError, ValueError:
            return None
        pagination = provider_sync.get("pagination") or {}
        failed = {
            error.get("source")
            for error in snapshot.get("errors") or []
            if isinstance(error, dict)
        }
        if not covered or not all(
            source not in failed
            and (pagination.get(source) or {}).get("complete") is True
            for source in GARMIN_WINDOW_SOURCES
        ):
            return None
        return "ok" if collection_complete(snapshot) else "partial"

    def prepare_fixture(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._prepare(payload, fixture=True)

    def prepare_remote(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._prepare(payload, fixture=False)

    def _prepare(self, payload: dict[str, Any], *, fixture: bool) -> dict[str, Any]:
        """Turn one collected payload into the delta to store.

        The payload keeps only what this read fetched plus the complete state keys.
        """
        # Merging widens ``start`` to older runs; keep this run's own window.
        provider_sync = payload.setdefault("provider_sync", {})
        provider_sync["read_window"] = {
            "start": payload.get("start"),
            "end": payload.get("end"),
        }
        today = self._local_today()
        start = (today - timedelta(days=RECENT_VIEW_DAYS - 1)).isoformat()
        with self._database_manager.reader() as db:
            previous = garmin_store.read_view(db, None, start=start)
            stored = garmin_store.stored_sources(db)
        # A run that is not the day.s reconciling read keeps the day it last ran.
        previous_sync = previous.get("provider_sync")
        if isinstance(previous_sync, dict):
            _keep_daily_state(provider_sync, previous_sync)
        _merge_weight(payload, provider_sync, previous)
        _keep_daily_read_window(
            provider_sync,
            previous_sync if isinstance(previous_sync, dict) else {},
            payload.get("errors"),
            today,
        )
        merge_sources(payload, previous, stored)
        if not fixture:
            payload["activities"] = deduplicate_api_records(
                payload.get("activities", [])
            )
        if fixture:
            payload["provider_sync"].setdefault(
                "pagination",
                {
                    "fixture": {
                        "windows": 1,
                        "records": len(payload.get("activities") or []),
                        "complete": True,
                    }
                },
            )
        return payload


def _merge_weight(
    payload: dict[str, Any], provider_sync: dict[str, Any], previous: dict[str, Any]
) -> None:
    """Merge this run's weigh-in answer into the stored ones (#3718).

    The answer replaces the stored readings of its read window, so a weigh-in
    deleted in Garmin there goes; readings outside the window stay. An answer
    without any weigh-in cannot be told from a partial failure, so it changes
    nothing.
    """
    window = provider_sync.get("weight_window")
    if not payload.get("weight") or not isinstance(window, dict):
        return
    try:
        start = date.fromisoformat(str(window["start"]))
        end = date.fromisoformat(str(window["end"]))
    except KeyError, ValueError:
        return
    now = datetime.now(UTC)
    if not weigh_in_days({"weight": payload["weight"]}, now):
        del payload["weight"]
        del provider_sync["weight_window"]
        return
    payload["weight"] = merge_weight_snapshots(
        payload["weight"], previous.get("weight"), window=(start, end)
    )


def _merge_garmin_source(
    payload: dict[str, Any],
    stored: frozenset[str],
    freshness: dict[str, Any],
    failed: set[Any],
    pagination: dict[str, Any],
    source: str,
) -> None:
    incoming = payload.get(source)
    previous_freshness = freshness.get(source, {})
    complete = source not in failed and pagination.get(source, {}).get("complete", True)
    _merge_source_freshness(
        source, incoming, stored, previous_freshness, complete, payload, freshness
    )
    _merge_source_coverage(
        source, previous_freshness, pagination, complete, payload, freshness
    )
    _merge_source_records(source, incoming, payload)


def _merge_source_freshness(
    source: str,
    incoming: Any,
    stored: frozenset[str],
    previous_freshness: dict[str, Any],
    complete: bool,
    payload: dict[str, Any],
    freshness: dict[str, Any],
) -> None:
    if incoming:
        freshness[source] = {
            "freshness": "current" if complete else "partial",
            "fetched_at": payload["synced_at"],
            "observed_at": garmin_source_observed_at(incoming),
        }
    elif source in stored:
        freshness[source] = {**previous_freshness, "freshness": "stale"}


def _merge_source_coverage(
    source: str,
    previous_freshness: dict[str, Any],
    pagination: dict[str, Any],
    complete: bool,
    payload: dict[str, Any],
    freshness: dict[str, Any],
) -> None:
    if source in GARMIN_COLLECTION_SOURCES:
        coverage: dict[str, Any] = {
            key: previous_freshness[key]
            for key in ("synced_start", "synced_end")
            if key in previous_freshness
        }
        if source in pagination and complete:
            coverage = _merge_collection_coverage(coverage, payload)
        if source in freshness or source in pagination:
            freshness[source] = {**freshness.get(source, {}), **coverage}


def _merge_source_records(source: str, incoming: Any, payload: dict[str, Any]) -> None:
    """Normalize what this read fetched; earlier records stay in their rows."""
    if source in GARMIN_COLLECTION_SOURCES and source in payload:
        payload[source] = merge_records(incoming, None)
    elif isinstance(incoming, dict) and not incoming and source in REPLACE_SECTIONS:
        # An empty answer must not overwrite the stored record.
        del payload[source]


def _merge_collection_coverage(
    previous: dict[str, Any], payload: dict[str, Any]
) -> dict[str, str]:
    """Keep the latest continuous successfully read window, including empty reads."""
    try:
        start = date.fromisoformat(payload["start"])
        end = date.fromisoformat(payload["end"])
    except KeyError, TypeError, ValueError:
        return previous
    if previous:
        prior_start = date.fromisoformat(previous["synced_start"])
        prior_end = date.fromisoformat(previous["synced_end"])
        if start <= prior_end + timedelta(days=1) and end >= prior_start - timedelta(
            days=1
        ):
            start, end = min(start, prior_start), max(end, prior_end)
        elif end < prior_end:
            start, end = prior_start, prior_end
    return {"synced_start": start.isoformat(), "synced_end": end.isoformat()}


def collection_complete(payload: dict[str, Any]) -> bool:
    pagination = payload.get("provider_sync", {}).get("pagination", {})
    return (
        not payload.get("errors")
        and bool(pagination)
        and all(details.get("complete") is True for details in pagination.values())
    )


def _parse_time(stamp: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(stamp))
    except TypeError, ValueError:
        return None


def _recent(stamp: Any, now: datetime) -> bool:
    """Whether a stored failure time lies within two days of ``now``."""
    parsed = _parse_time(stamp)
    return parsed is not None and now - parsed <= timedelta(days=2)


class GarminSyncStateService:
    """Persist Garmin sync state without depending on application globals."""

    def __init__(
        self,
        database_manager: DatabaseManager,
        key_value_repository: KeyValueRepository,
        sync_state_repository: SyncStateRepository,
        daily_sync_marker_service: DailySyncMarkerService,
        redactor: Redactor,
        utc_now: Callable[[], str],
        current_time: Callable[[], datetime],
        *,
        snapshot_writer: GarminSnapshotWriter,
    ) -> None:
        self._database_manager = database_manager
        self._snapshot_writer = snapshot_writer
        self._key_value_repository = key_value_repository
        self._sync_state_repository = sync_state_repository
        self._daily_sync_marker_service = daily_sync_marker_service
        self._redactor = redactor
        self._utc_now = utc_now
        self._current_time = current_time

    def _get(self, key: str) -> str | None:
        with self._database_manager.reader() as db:
            return self._key_value_repository.get(db, key)

    def _set(self, key: str, value: str) -> None:
        with self._database_manager.unit_of_work() as db:
            self._key_value_repository.set(db, key, value)

    def persist_error(self, message: Any, source: str = "sync") -> None:
        safe_message = self._redactor.redact_text(
            str(message or "Garmin synchronization failed.")
        )[:1000]
        self._set(
            last_error_key(GARMIN_ID),
            json.dumps(
                [{"source": source, "message": safe_message}], ensure_ascii=False
            ),
        )

    def capability_state(self, source: str) -> dict[str, Any]:
        try:
            value = json.loads(self._get(capability_key(source)) or "{}")
        except TypeError, ValueError:
            value = {}
        if not isinstance(value, dict):
            return {}
        if self._is_legacy_rate_limit(source, value):
            return self._migrate_legacy_rate_limit(source, value)
        return value

    @staticmethod
    def _is_legacy_rate_limit(source: str, state: dict[str, Any]) -> bool:
        """A rate-limit state the old rule wrote (three failures, a pause of 24 hours)
        carries no ``ladder`` mark; the wellness backfill keeps the old rule."""
        return (
            state.get("error_class") == RATE_LIMITED
            and "ladder" not in state
            and not source.startswith(WELLNESS_BACKFILL_PREFIX)
        )

    def _migrate_legacy_rate_limit(
        self, source: str, state: dict[str, Any]
    ) -> dict[str, Any]:
        """Map an old 24-hour rate-limit pause onto the ladder (#4735): one last
        failed longer than 15 minutes ago is released, so the source is read once
        after the update; a younger one becomes the first step."""
        failed = _parse_time(state.get("last_failed_at"))
        if failed is None or self._current_time() - failed > timedelta(
            seconds=RATE_LIMIT_BACKOFF_SECONDS[0]
        ):
            self._set(capability_key(source), "")
            return {}
        until = failed + timedelta(seconds=RATE_LIMIT_BACKOFF_SECONDS[0])
        migrated = {**state, "count": 1, "paused_until": until.isoformat(), "ladder": 1}
        self._set(
            capability_key(source),
            json.dumps(migrated, ensure_ascii=False, separators=(",", ":")),
        )
        self._extend_rate_limit(until)
        return migrated

    def capability_allowed(self, source: str) -> bool:
        state = self.capability_state(source)
        paused_until = str(state.get("paused_until") or "")
        try:
            return datetime.fromisoformat(paused_until) <= self._current_time()
        except TypeError, ValueError:
            return True

    def record_capability_failure(self, source: str, error: BaseException) -> None:
        """Count a capability failure; three in a row of one class pause the source.

        Only the classes of ``capability_failure_class`` count (rate limited,
        not found, unsupported); a network error, timeout or 5xx is ignored and
        leaves the count as it is. An expired pause starts the count again, so
        one later failure does not pause for another day.
        """
        error_class = capability_failure_class(error)
        if error_class is None:
            return
        now = self._current_time()
        # The wellness backfill keeps its own rows and never holds the regular sync.
        regular_limit = error_class == RATE_LIMITED and not source.startswith(
            WELLNESS_BACKFILL_PREFIX
        )
        state = self.capability_state(source)
        expired = bool(state.get("paused_until")) and self.capability_allowed(source)
        # A rate limit's streak outlives its pause (a read can only fail again once the
        # pause is over), so the waits grow; a success clears it (#4735).
        kept = regular_limit and _recent(state.get("last_failed_at"), now)
        if (expired and not kept) or state.get("error_class") != error_class:
            state = {"error_class": error_class, "count": 0}
        count = int(state.get("count") or 0) + 1
        state["count"] = count
        state["last_failed_at"] = self._utc_now()
        if regular_limit:
            state["ladder"] = 1
            # Garmin limits the account: the first limit already waits, so a refresh
            # the athlete presses next does not extend it (#4735).
            wait = RATE_LIMIT_BACKOFF_SECONDS[
                min(count, len(RATE_LIMIT_BACKOFF_SECONDS)) - 1
            ]
            state["paused_until"] = (now + timedelta(seconds=wait)).isoformat()
        elif count >= GARMIN_CAPABILITY_FAILURE_LIMIT:
            state["paused_until"] = (
                now + timedelta(seconds=GARMIN_CAPABILITY_PAUSE_SECONDS)
            ).isoformat()
        self._set(
            capability_key(source),
            json.dumps(state, ensure_ascii=False, separators=(",", ":")),
        )
        if error_class == RATE_LIMITED:
            self._set(GARMIN_LAST_RATE_LIMIT_KEY, now.isoformat())
        if regular_limit:
            self._extend_rate_limit(datetime.fromisoformat(state["paused_until"]))

    def _extend_rate_limit(self, until: datetime) -> None:
        held = self.rate_limit_until()
        self._set(GARMIN_RATE_LIMIT_UNTIL_KEY, max(until, held or until).isoformat())

    def rate_limit_until(self, sources: Iterable[str] | None = None) -> datetime | None:
        """Until when a Garmin rate limit keeps the reads waiting, or None (#4735).

        Without ``sources`` the account-wide end; with them only the end of the
        pauses a rate limit set on these sources, so a run that is incomplete for
        another reason is not named after a limit it did not meet.
        """
        if sources is None:
            stamps = [self._get(GARMIN_RATE_LIMIT_UNTIL_KEY)]
        else:
            stamps = [
                state.get("paused_until")
                for state in map(self.capability_state, set(sources))
                if state.get("error_class") == RATE_LIMITED
            ]
        now = self._current_time()
        ends = []
        for stamp in stamps:
            try:
                ends.append(datetime.fromisoformat(str(stamp)))
            except ValueError:
                continue
        future = [end for end in ends if end > now]
        return max(future) if future else None

    def last_rate_limit(self) -> datetime | None:
        """When Garmin last answered any call with a rate limit, or None."""
        try:
            return datetime.fromisoformat(str(self._get(GARMIN_LAST_RATE_LIMIT_KEY)))
        except TypeError, ValueError:
            return None

    def record_capability_success(self, source: str) -> None:
        if self.capability_state(source):
            self._set(capability_key(source), "")

    def clear_capability_state(self) -> None:
        """Forget every capability pause after a new key, login or reconnect."""
        with self._database_manager.unit_of_work() as db:
            clear_capability_state(db, self._key_value_repository)

    def record_personal_key_result(self, accepted: bool) -> None:
        """Mark a rejected Personal API key until an exchange succeeds again."""
        if accepted:
            if self._get(GARMIN_PERSONAL_KEY_REJECTED_KEY):
                self._set(GARMIN_PERSONAL_KEY_REJECTED_KEY, "")
        else:
            self._set(GARMIN_PERSONAL_KEY_REJECTED_KEY, self._utc_now())

    def personal_key_rejected(self) -> bool:
        return bool(self._get(GARMIN_PERSONAL_KEY_REJECTED_KEY))

    def error_entries(self) -> list[dict[str, Any]]:
        try:
            errors = json.loads(self._get(last_error_key(GARMIN_ID)) or "[]")
        except TypeError, ValueError:
            errors = []
        return (
            [entry for entry in errors if isinstance(entry, dict)]
            if isinstance(errors, list)
            else []
        )

    def set_error_entries(self, errors: list[dict[str, Any]]) -> None:
        self._set(
            last_error_key(GARMIN_ID),
            json.dumps(errors, ensure_ascii=False, separators=(",", ":"))
            if errors
            else "",
        )

    def persist_payload(
        self,
        payload: dict[str, Any],
        end_date: date | None,
        fallback_end: date,
        *,
        source: str | None = None,
        historical_cursor: str | None = None,
    ) -> dict[str, Any]:
        synced_at = payload["synced_at"]
        complete = collection_complete(payload)
        limited = self._rate_limit_result(payload, complete)
        # Canonical rows and the Garmin state commit together; cursors come later.
        with self._database_manager.unit_of_work() as db:
            counters = self._snapshot_writer.write(db, payload)
        self._set(last_sync_key(GARMIN_ID), synced_at)
        self._mark_daily(end_date, limited)
        self._set(
            last_error_key(GARMIN_ID),
            ""
            if not payload.get("errors")
            else json.dumps(payload["errors"], ensure_ascii=False),
        )
        if complete:
            self._sync_state_repository.update_cursor(
                GARMIN_ID,
                "data",
                iso_date_prefix(str(payload.get("end") or fallback_end.isoformat())),
                synced_at,
            )
            if end_date is not None and historical_cursor is not None:
                self._sync_state_repository.update_cursor(
                    GARMIN_ID, "historical", historical_cursor, synced_at
                )
        pagination = payload["provider_sync"]["pagination"]
        result = {
            "status": "ok" if complete else "partial",
            "synced_at": synced_at,
            "errors": len(payload.get("errors") or []),
            "activities": len(payload.get("activities") or []),
            # Records fetched by this run's collections (historic metrics excluded).
            "window_records": sum(
                int((pagination.get(source) or {}).get("records") or 0)
                for source in GARMIN_COLLECTION_SOURCES
            ),
            "pagination": pagination,
            # Counts only, such as the activities Garmin no longer returns.
            "canonical": counters.as_dict(),
        }
        if source is not None:
            result["source"] = source
        result.update(limited)
        return result

    def _mark_daily(self, end_date: date | None, limited: dict[str, Any]) -> None:
        """A run a rate limit cut short is no success of the day: it is due again
        once the wait is over (#4735)."""
        if end_date is None and not limited:
            self._daily_sync_marker_service.mark(GARMIN_ID)

    def _rate_limit_result(
        self, payload: dict[str, Any], complete: bool
    ) -> dict[str, Any]:
        """A partial run a Garmin rate limit cut short (or kept from reading) is named
        with its wait, so the card and the refresh say why and when, and the next
        attempt waits (#4735). The run's own evidence names it: an error entry with
        the code, or a source paused by a rate limit; any other partial run is not."""
        if complete:
            return {}
        stats = (payload.get("provider_sync") or {}).get("pagination") or {}
        paused = [name for name, item in stats.items() if (item or {}).get("paused")]
        named = [
            str(entry.get("source"))
            for entry in payload.get("errors") or ()
            if isinstance(entry, dict) and entry.get("error_code") == RATE_LIMITED
        ]
        until = self.rate_limit_until([*paused, *named])
        if until is None and not named:
            return {}
        # A read the wait held back has no pause of its own: the account's wait counts (#4760).
        until = until or self.rate_limit_until()
        wait = (
            int((until - self._current_time()).total_seconds())
            if until
            else RATE_LIMIT_BACKOFF_SECONDS[0]
        )
        return {
            "error_code": RATE_LIMITED,
            "error_detail": RATE_LIMIT_DETAIL,
            "retry_after_seconds": max(1, wait),
        }


class GarminFixtureLoader:
    """Load an explicit local Garmin fixture without accessing global state."""

    def __init__(
        self,
        config: Config,
        root: Path,
        local_now: Callable[[], datetime],
        utc_now: Callable[[], str],
        earliest_date: date,
        all_sync_days: int,
    ) -> None:
        self._config = config
        self._root = root
        self._local_now = local_now
        self._utc_now = utc_now
        self._earliest_date = earliest_date
        self._all_sync_days = all_sync_days

    def path(self) -> Path | None:
        raw = (self._config.garmin_fixture_path or "").strip()
        if not raw:
            return None
        path = Path(raw)
        return path if path.is_absolute() else self._root / path

    def load(self, days: int) -> dict[str, Any]:
        path = self.path()
        if path is None:
            raise AppError(
                503,
                "GARMIN_FIXTURE_PATH ist nicht konfiguriert.",
                reason="not_configured",
            )
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise AppError(
                503,
                f"Garmin-Testdatei nicht gefunden: {path}",
                reason="not_configured",
            ) from exc
        except (OSError, ValueError) as exc:
            # ValueError covers malformed JSON and undecodable (non-UTF-8) bytes.
            raise AppError(
                503,
                f"Garmin-Testdatei konnte nicht gelesen werden: {exc}",
                reason="not_configured",
            ) from exc
        if not isinstance(value, dict):
            raise AppError(
                503,
                "Die Garmin-Testdatei muss ein JSON-Objekt enthalten.",
                reason="not_configured",
            )
        today = self._local_now().date()
        start = (
            self._earliest_date
            if days == self._all_sync_days
            else today - timedelta(days=max(1, min(days, 90)) - 1)
        )
        payload = dict(value)
        payload.setdefault("start", start.isoformat())
        payload.setdefault("end", today.isoformat())
        payload["synced_at"] = self._utc_now()
        payload.setdefault("errors", [])
        payload["source"] = "fixture"
        return payload
