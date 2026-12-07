"""Dependency-light Garmin snapshot preparation helpers."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from backend.activities.duplicates import deduplicate_api_records
from backend.athlete.local_date import iso_date_prefix
from backend.canonical.garmin_payload import (
    ACTIVITY_RATINGS_SECTION,
    MERGE_SECTIONS,
    REPLACE_SECTIONS,
    SECTIONS,
)
from backend.canonical.section_items import answer_days, merge_records, record_day
from backend.canonical.vocabulary import GARMIN_ID
from backend.config import Config
from backend.db import garmin_store
from backend.db.manager import DatabaseManager
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError
from backend.observability import Redactor
from backend.performance.freshness import GarminSyncStatus
from backend.provider_credentials import GARMIN_PERSONAL_KEY_REJECTED_KEY
from backend.providers.garmin import (
    TRAINING_HISTORY_SECTIONS,
    WEIGHT_READ_DAYS,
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
from backend.providers.garmin_fields import GARMIN_SLEEP_DATE_KEYS
from backend.providers.garmin_gear_fields import garmin_gear_id
from backend.providers.garmin_health_mapping import weigh_in_days
from backend.providers.garmin_training_mapping import (
    DAILY_TRAINING_HISTORY,
    answer_day,
    history_element,
)
from backend.sync.canonical_ingest import DeletionWindow, fetch_deletion_window
from backend.sync.daily import DailySyncMarkerService
from backend.sync.garmin_payload_metrics import (
    garmin_sleep_observed_at,
    garmin_source_observed_at,
)
from backend.sync.garmin_performance_history import append_garmin_performance_history
from backend.sync.garmin_personal_status import SDK_SKIPPED_KEY, sdk_skipped_view
from backend.sync.garmin_snapshot_writer import (
    GarminSnapshotWriter,
    complete_activity_read_window,
)
from backend.sync.state import SyncStateRepository, last_error_key, last_sync_key

GARMIN_CAPABILITY_FAILURE_LIMIT = 3
# What a refresh the Garmin rate limit cut short tells the athlete; the card adds the next attempt (#4735).
RATE_LIMIT_DETAIL = "Garmin bremst Abrufe gerade (zu viele Anfragen)."
GARMIN_CAPABILITY_PAUSE_SECONDS = 24 * 60 * 60
# SDK-only families that carry the Garmin FTP and lactate threshold, and the
# count of syncs in a row whose reads of them failed (#1768).
SDK_THRESHOLD_SOURCES = ("cycling_ftp", "cycling_ftp_history", "running_threshold")
SDK_THRESHOLD_FAILURES_KEY = "garmin_sdk_threshold_failures"
GARMIN_INITIAL_SYNC_DAYS = 84
GARMIN_CATCHUP_MAX_DAYS = 90
# The one-off weigh-in re-read after #3718: 6 months, once, marked in the state.
WEIGHT_REFETCH_DAYS: Final = 182
WEIGHT_REFETCH_KEY: Final = "weight_refetch"
# The one-off 6-month re-read of the range-capable training history (#3729).
TRAINING_REFETCH_KEY: Final = "training_refetch"
TRAINING_REFETCH_DAYS: Final = 182
# The day-by-day re-read of the daily training status and load balance (#3729):
# at most this many earlier days per daily run, back to 182 days before its start.
DAILY_TRAINING_REFETCH_KEY: Final = "daily_training_refetch"
DAILY_TRAINING_BATCH_DAYS: Final = 14
# The days of Garmin read-window sections that the performance views load.
RECENT_VIEW_DAYS = 90
# The first refresh of a local day re-reads this many days, so values a watch
# uploads late replace the partial ones already stored for those days.
GARMIN_RECONCILIATION_DAYS = 7
# Collections every refresh window must cover before it counts as current.
GARMIN_WINDOW_SOURCES = frozenset({"activities", "sleep", "hrv"})

GARMIN_COLLECTION_SOURCES = (
    "sleep",
    "hrv",
    "body_battery",
    "activities",
    "daily_stats",
    "resting_hr",
    "training_status",
    "training_load_activities",
)
GARMIN_METRIC_SOURCES = (
    "training_load_balance",
    "daily_training_status",
    "gear",
    "heart_rate_zones",
    "readiness",
    "race_predictions",
    "personal_records",
    "max_metrics",
    "cycling_ftp",
    "running_threshold",
    "weight",
    "cycling_ftp_history",
    "endurance_score",
    "running_tolerance",
    "training_readiness_history",
    "weekly_training_status",
)


def normalize_fixture_sleep_dates(value: Any, today: date) -> Any:
    """Make the latest static sleep record represent the current local night."""
    fixture_dates = _fixture_sleep_dates(value)
    if not fixture_dates:
        return value
    return _shift_fixture_sleep_dates(value, today - max(fixture_dates))


def _fixture_sleep_dates(value: Any) -> list[date]:
    dates: list[date] = []
    if isinstance(value, list):
        for item in value:
            dates.extend(_fixture_sleep_dates(item))
    elif isinstance(value, dict):
        for key, item in value.items():
            if key in GARMIN_SLEEP_DATE_KEYS and isinstance(item, str):
                try:
                    dates.append(date.fromisoformat(iso_date_prefix(item)))
                except ValueError:
                    pass
            elif isinstance(item, (dict, list)):
                dates.extend(_fixture_sleep_dates(item))
    return dates


def _shift_fixture_sleep_dates(value: Any, shift: timedelta) -> Any:
    if isinstance(value, list):
        return [_shift_fixture_sleep_dates(item, shift) for item in value]
    if not isinstance(value, dict):
        return value
    normalized = {
        key: _shift_fixture_sleep_dates(item, shift) for key, item in value.items()
    }
    for key in GARMIN_SLEEP_DATE_KEYS:
        raw = normalized.get(key)
        if isinstance(raw, str):
            try:
                normalized[key] = (
                    date.fromisoformat(iso_date_prefix(raw)) + shift
                ).isoformat()
            except ValueError:
                pass
    return normalized


def activity_deletion_window(payload: dict[str, Any]) -> DeletionWindow | None:
    """Return the inner days of this run's activity read, or None if incomplete.

    Only a run whose activity list came back for every date window, without an
    error, rate limit, capability pause or cancel, vouches for its ``read_window``.
    """
    window = complete_activity_read_window(payload)
    return None if window is None else fetch_deletion_window(*window)


def _source_deletion_window(
    payload: dict[str, Any], source: str | None
) -> DeletionWindow | None:
    """A fixture is no provider read and never vouches for deletions."""
    return None if source == "fixture" else activity_deletion_window(payload)


def merge_sources(
    payload: dict[str, Any], previous: dict[str, Any], stored: frozenset[str]
) -> None:
    """Retain source-owned freshness across partial reads/backfills.

    ``previous`` is the stored Garmin state (plus the stored gear section) and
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
    skipped = set(provider_sync.get("skipped_sources") or ())
    for source in (*GARMIN_COLLECTION_SOURCES, *GARMIN_METRIC_SOURCES):
        if source in skipped:
            # Not due in this run: the stored rows and their freshness stay.
            continue
        _merge_garmin_source(
            payload, previous, stored, freshness, failed, pagination, source
        )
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


def _body_battery_reconciliation_due(state: dict[str, Any], today: date) -> bool:
    provider_sync = state.get("provider_sync")
    marker = (
        provider_sync.get("body_battery_reconciled_on")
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


DAILY_METRICS_RETRIES_PER_DAY = 3


def _daily_metrics_retry_due(state: dict[str, Any], today: date) -> bool:
    """A failed daily source is read again: at its ladder step after a rate limit,
    and after any other error hourly at most three times a day, then next morning
    (#4765)."""
    provider_sync = state.get("provider_sync")
    if not isinstance(provider_sync, dict) or not provider_sync.get(
        "daily_metrics_retry"
    ):
        return False
    return not provider_sync.get("daily_metrics_retry_other") or (
        _retries_used(provider_sync, today) < DAILY_METRICS_RETRIES_PER_DAY
    )


def _retries_used(provider_sync: dict[str, Any], today: date) -> int:
    attempts = provider_sync.get("daily_metrics_attempts")
    if isinstance(attempts, dict) and attempts.get("on") == today.isoformat():
        return int(attempts.get("count") or 0)
    return 0


def _keep_daily_state(
    provider_sync: dict[str, Any], previous_sync: dict[str, Any], today: date
) -> None:
    """A run that skips the daily metrics keeps the day they were last read, the
    sources still waiting for a retry and the retries used; one that reads them
    counts the same-day retry it is after another error (#4765). The day the
    SDK-only reads last ran is kept by every run that did not run them."""
    if "sdk_read_on" not in provider_sync and previous_sync.get("sdk_read_on"):
        provider_sync["sdk_read_on"] = previous_sync["sdk_read_on"]
    # The raw daily families' skip state outlasts the runs that read none (#4800).
    if "daily_families" not in provider_sync and previous_sync.get("daily_families"):
        provider_sync["daily_families"] = previous_sync["daily_families"]
    if "daily_metrics_on" not in provider_sync:
        for key in (
            "daily_metrics_on",
            "daily_metrics_retry",
            "daily_metrics_retry_other",
            "daily_metrics_attempts",
        ):
            if previous_sync.get(key):
                provider_sync[key] = previous_sync[key]
        return
    day = today.isoformat()
    retried = previous_sync.get("daily_metrics_on") == day and previous_sync.get(
        "daily_metrics_retry_other"
    )
    provider_sync["daily_metrics_attempts"] = {
        "on": day,
        "count": _retries_used(previous_sync, today) + (1 if retried else 0),
    }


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

    def sdk_read_due(self) -> bool:
        """Return whether the SDK-only reads have not run on this local day (#4765)."""
        provider_sync = self.state().get("provider_sync")
        marker = (
            provider_sync.get("sdk_read_on")
            if isinstance(provider_sync, dict)
            else None
        )
        return marker != self._local_today().isoformat()

    def weight_refetch_due(self) -> bool:
        """Return whether the one-off 6-month weigh-in re-read is still due (#3718)."""
        provider_sync = self.state().get("provider_sync")
        return not (
            isinstance(provider_sync, dict) and provider_sync.get(WEIGHT_REFETCH_KEY)
        )

    def training_refetch_due(self) -> bool:
        """Return whether the one-off 6-month training history re-read is due (#3729)."""
        provider_sync = self.state().get("provider_sync")
        return not (
            isinstance(provider_sync, dict) and provider_sync.get(TRAINING_REFETCH_KEY)
        )

    def daily_training_batch(self) -> tuple[str, ...]:
        """The earlier days the next daily run reads day by day (#3729), newest first."""
        marker = _daily_training_marker(self.state(), self._local_today())
        if marker["state"] != "pending":
            return ()
        cursor = date.fromisoformat(marker["cursor"])
        floor = date.fromisoformat(marker["floor"])
        span = min(DAILY_TRAINING_BATCH_DAYS, (cursor - floor).days + 1)
        return tuple((cursor - timedelta(days=i)).isoformat() for i in range(span))

    def body_battery_reconciliation_due(self) -> bool:
        """Return whether no sync has reconciled Body Battery on this local day."""
        return _body_battery_reconciliation_due(self.state(), self._local_today())

    def daily_metrics_retry_due(self) -> bool:
        """Return whether a daily metric source failed on its last read."""
        return _daily_metrics_retry_due(self.state(), self._local_today())

    def known_activity_ids(self, days: int) -> frozenset[str]:
        """Return the stored Garmin activity IDs of the last ``days`` local days."""
        start = (self._local_today() - timedelta(days=max(1, days))).isoformat()
        with self._database_manager.reader() as db:
            rows = garmin_store.read_activities(db, start=start)
        return frozenset(
            str(row["activityId"])
            for row in rows
            if isinstance(row, dict) and row.get("activityId") is not None
        )

    def daily_families(self) -> dict[str, Any]:
        """Return the stored state of the raw daily families (#4800)."""
        provider_sync = self.state().get("provider_sync")
        families = (
            provider_sync.get("daily_families")
            if isinstance(provider_sync, dict)
            else None
        )
        return families if isinstance(families, dict) else {}

    def rated_activity_ids(self, days: int) -> frozenset[str]:
        """Return the Garmin activity IDs of the last ``days`` days with a stored rating."""
        start = (self._local_today() - timedelta(days=max(1, days))).isoformat()
        with self._database_manager.reader() as db:
            rows = garmin_store.read_sections(
                db, (ACTIVITY_RATINGS_SECTION,), start=start
            ).get(ACTIVITY_RATINGS_SECTION)
        return frozenset(
            str(row["activityId"])
            for row in rows or []
            if isinstance(row, dict) and row.get("activityId") is not None
        )

    def automatic_sync_window(self, minimum_days: int) -> tuple[int, date | None]:
        """Return a bounded, contiguous refresh window for the oldest collection.

        The first refresh of a local day widens the window to the reconciliation
        span; later refreshes read from the last covered day.
        """
        snapshot = self.state()
        if _daily_metrics_due(snapshot, self._local_today()):
            minimum_days = max(minimum_days, GARMIN_RECONCILIATION_DAYS)
        freshness = snapshot.get("source_freshness") or {}
        optional = set(freshness) & {"daily_stats", "resting_hr", "training_status"}
        last_read = (snapshot.get("provider_sync") or {}).get("pagination")
        if isinstance(last_read, dict) and {"daily_stats", "resting_hr"} & set(
            last_read
        ):
            # A source the current transport no longer serves (an SDK-only
            # collection after an SDK disconnect) keeps its stored coverage but
            # must not pin the window to its old end. Only a run that read the
            # recovery collections tells this; a backfill chunk skips them all.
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

        The payload keeps only what this read fetched plus the complete state keys;
        the performance history is derived from the stored 90-day window overlaid
        with the fetch, so no read touches the whole stored stock.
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
        # Runs that skip the daily metrics keep the day they were last read
        # and the sources still waiting for a retry.
        previous_sync = previous.get("provider_sync")
        if isinstance(previous_sync, dict):
            _keep_daily_state(provider_sync, previous_sync, today)
        # A run that did not read the watch's last upload keeps the stored time (#2807).
        if "device_synced_at" not in provider_sync and isinstance(previous_sync, dict):
            provider_sync.update(
                {
                    key: previous_sync[key]
                    for key in ("device_synced_at", "device_sync_read_at")
                    if previous_sync.get(key)
                }
            )
        _merge_weight(payload, provider_sync, previous)
        # The marker counts the answer's own days, so it runs before the merge.
        _mark_training_refetch(payload, provider_sync, previous)
        _merge_training_answers(payload, previous)
        _record_daily_training(payload)
        _advance_daily_training(provider_sync, previous, today)
        # A run without the Body Battery reconciliation keeps the day it last ran.
        if (
            "body_battery_reconciled_on" not in provider_sync
            and isinstance(previous_sync, dict)
            and previous_sync.get("body_battery_reconciled_on")
        ):
            provider_sync["body_battery_reconciled_on"] = previous_sync[
                "body_battery_reconciled_on"
            ]
        _keep_daily_read_window(
            provider_sync,
            previous_sync if isinstance(previous_sync, dict) else {},
            payload.get("errors"),
            today,
        )
        merge_sources(payload, previous, stored)
        _stamp_changed_zone_sets(
            payload, previous.get("heart_rate_zones"), today.isoformat()
        )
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
        window = _overlaid(previous, payload)
        append_garmin_performance_history(window, previous, today)
        payload["performance_history"] = window["performance_history"]
        payload["provider_metrics"] = window["provider_metrics"]
        return payload


def _merge_weight(
    payload: dict[str, Any], provider_sync: dict[str, Any], previous: dict[str, Any]
) -> None:
    """Merge this run's weigh-in answer into the stored ones (#3718).

    The answer replaces the stored readings of its read window, so a weigh-in
    deleted in Garmin there goes; readings outside the window stay. An answer
    without any weigh-in cannot be told from a partial failure, so it changes
    nothing and leaves the re-read due. A window longer than the regular read is
    the one-off 6-month re-read: its marker counts the weigh-in days it added.
    """
    # A run without the weigh-in re-read keeps its marker.
    previous_sync = previous.get("provider_sync")
    if isinstance(previous_sync, dict) and previous_sync.get(WEIGHT_REFETCH_KEY):
        provider_sync.setdefault(WEIGHT_REFETCH_KEY, previous_sync[WEIGHT_REFETCH_KEY])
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
    stored = previous.get("weight")
    payload["weight"] = merge_weight_snapshots(
        payload["weight"], stored, window=(start, end)
    )
    if (end - start).days + 1 > WEIGHT_READ_DAYS:
        before = weigh_in_days({"weight": stored or []}, now)
        after = weigh_in_days({"weight": payload["weight"]}, now)
        provider_sync[WEIGHT_REFETCH_KEY] = {
            "state": "finished",
            "added_days": len(after - before),
        }


def _mark_training_refetch(
    payload: dict[str, Any], provider_sync: dict[str, Any], previous: dict[str, Any]
) -> None:
    """Mark the one-off training history re-read once it answered (#3729).

    A run that read the long window marks it when no training section failed and
    at least one answered with days; a section that answers without days does not
    keep it due (#3756). The marker counts the days the stored sections did not
    hold. A run without the re-read keeps the stored marker.
    """
    previous_sync = previous.get("provider_sync")
    if isinstance(previous_sync, dict) and previous_sync.get(TRAINING_REFETCH_KEY):
        provider_sync.setdefault(
            TRAINING_REFETCH_KEY, previous_sync[TRAINING_REFETCH_KEY]
        )
    if not isinstance(provider_sync.get("training_window"), dict):
        return
    if provider_sync.get("training_refetch_failed") or not provider_sync.get(
        "training_refetch_answered"
    ):
        return
    added = {
        (name, day)
        for name in TRAINING_HISTORY_SECTIONS
        for day in answer_days(payload.get(name))
    }
    stored = {
        (name, day)
        for name in TRAINING_HISTORY_SECTIONS
        for day in answer_days(previous.get(name))
    }
    provider_sync[TRAINING_REFETCH_KEY] = {
        "state": "finished",
        "added_days": len({day for _name, day in added - stored}),
    }


def _merge_training_answers(payload: dict[str, Any], previous: dict[str, Any]) -> None:
    """Keep the stored days of a mapping-shaped training answer (#3729).

    A mapping answer (the endurance score's ``groupMap`` by day, the weekly
    status's dated row list) is one stored element, so the stored days outside
    the new answer's day span are merged into it; inside the span the answer wins.
    List answers keep their earlier days through the writer's span prune.
    """
    for name in TRAINING_HISTORY_SECTIONS:
        if name in payload:
            payload[name] = merge_training_answer(
                name, payload[name], previous.get(name)
            )


def merge_training_answer(name: str, incoming: Any, stored: Any) -> Any:
    """A mapping-shaped training history answer with the stored days outside its
    span; any other answer comes back unchanged (#3729, #3756)."""
    if (
        name in TRAINING_HISTORY_SECTIONS
        and isinstance(incoming, dict)
        and incoming
        and isinstance(stored, dict)
    ):
        return {
            key: _merged_days(value, stored.get(key)) for key, value in incoming.items()
        }
    return incoming


def _merged_days(incoming: Any, stored: Any) -> Any:
    """``incoming`` plus the ``stored`` days outside its own day span; an
    ``incoming`` without days keeps the stored days (#3729)."""
    if type(incoming) is not type(stored):
        return incoming
    days = answer_days(incoming)
    if not days:
        return stored if answer_days(stored) else incoming
    first, last = min(days), max(days)
    if isinstance(incoming, dict):
        kept = {k: v for k, v in stored.items() if not first <= str(k) <= last}
        return {**kept, **incoming}
    kept_rows = [
        row for row in stored if not first <= (record_day(row) or first) <= last
    ]
    return kept_rows + list(incoming)


def _record_daily_training(payload: dict[str, Any]) -> None:
    """Copy the current daily status and load balance into their per-day history."""
    for history, base in DAILY_TRAINING_HISTORY.items():
        answer = payload.get(base)
        if not isinstance(answer, dict):
            continue
        day = answer_day(base, answer)
        if day is not None:
            # One element per day: the current answer replaces a batch copy of it.
            payload[history] = [history_element(answer, day)] + [
                row for row in payload.get(history) or [] if record_day(row) != day
            ]


def _daily_training_marker(state: dict[str, Any], today: date) -> dict[str, Any]:
    """The stored day-by-day re-read marker, or a new one starting yesterday."""
    provider_sync = state.get("provider_sync")
    marker = (
        provider_sync.get(DAILY_TRAINING_REFETCH_KEY)
        if isinstance(provider_sync, dict)
        else None
    )
    if isinstance(marker, dict) and marker.get("state") in ("pending", "finished"):
        return dict(marker)
    return {
        "state": "pending",
        "cursor": (today - timedelta(days=1)).isoformat(),
        "floor": (today - timedelta(days=TRAINING_REFETCH_DAYS - 1)).isoformat(),
        "added_days": 0,
    }


def _advance_daily_training(
    provider_sync: dict[str, Any], previous: dict[str, Any], today: date
) -> None:
    """Move the stored cursor past the days this run read; below the floor the
    re-read is finished. The marker is stored once a batch read days, and then
    carried by every run."""
    read = provider_sync.pop("daily_training_read", None)
    days = read.get("days") if isinstance(read, dict) else None
    previous_sync = previous.get("provider_sync")
    stored = isinstance(previous_sync, dict) and DAILY_TRAINING_REFETCH_KEY in (
        previous_sync
    )
    marker = _daily_training_marker(previous, today)
    if marker["state"] == "pending" and days:
        cursor = date.fromisoformat(min(days)) - timedelta(days=1)
        marker |= {
            "state": "finished"
            if cursor < date.fromisoformat(marker["floor"])
            else "pending",
            "cursor": cursor.isoformat(),
            "added_days": int(marker.get("added_days") or 0) + len(days),
        }
    elif not stored:
        return
    provider_sync[DAILY_TRAINING_REFETCH_KEY] = marker


def summarize_history_refetch(db: Any) -> dict[str, Any]:
    """Counts only (#3729): each history re-read's state, the days it added and
    the days still due."""
    state = garmin_store.read_state(db)
    provider_sync = state.get("provider_sync")
    marker = (
        provider_sync.get(TRAINING_REFETCH_KEY)
        if isinstance(provider_sync, dict)
        else None
    )
    daily = _daily_training_marker(state, datetime.now(UTC).date())
    pending = daily["state"] == "pending"
    due = (
        (date.fromisoformat(daily["cursor"]) - date.fromisoformat(daily["floor"])).days
        + 1
        if pending
        else 0
    )
    days = {
        "daily_training_state": daily["state"],
        "daily_training_added_days": daily["added_days"],
        "daily_training_due_days": max(due, 0),
    }
    if not isinstance(marker, dict):
        return {
            "training_state": "pending",
            "training_added_days": None,
            "training_due_days": TRAINING_REFETCH_DAYS,
        } | days
    return {
        "training_state": str(marker.get("state")),
        "training_added_days": marker.get("added_days"),
        "training_due_days": 0,
    } | days


def _overlaid(window: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Return the stored window with this read's fetch applied, as the merged payload."""
    merged = dict(window)
    for key, value in payload.items():
        if key in MERGE_SECTIONS:
            merged[key] = merge_records(value, window.get(key))
        elif key not in SECTIONS or value:
            merged[key] = value
    return merged


def _merge_garmin_source(
    payload: dict[str, Any],
    previous: dict[str, Any],
    stored: frozenset[str],
    freshness: dict[str, Any],
    failed: set[Any],
    pagination: dict[str, Any],
    source: str,
) -> None:
    incoming = payload.get(source)
    previous_freshness = freshness.get(source, {})
    complete = source not in failed and pagination.get(source, {}).get("complete", True)
    if _merge_gear_freshness(source, incoming, complete, payload, freshness):
        _keep_gear_activity_ids(incoming, previous.get("gear"))
        return
    _merge_source_freshness(
        source, incoming, stored, previous_freshness, complete, payload, freshness
    )
    _merge_source_coverage(
        source, previous_freshness, pagination, complete, payload, freshness
    )
    _merge_source_records(source, incoming, payload)


def _zone_set_sport(item: Any) -> str:
    sport = item.get("sport") if isinstance(item, dict) else None
    return str(sport or "DEFAULT").upper()


def _zone_set_content(item: Any) -> str:
    content = {
        key: value
        for key, value in (item.items() if isinstance(item, dict) else ())
        if key not in ("id", "fetchedOn")
    }
    return json.dumps(content, sort_keys=True, default=str)


def _newest_zone_sets(stored: Any) -> dict[str, tuple[str, str]]:
    """The content of the newest stored zone set of each sport, with its day."""
    newest: dict[str, tuple[str, str]] = {}
    for item in stored if isinstance(stored, list) else [stored]:
        if not isinstance(item, dict):
            continue
        sport, stamp = _zone_set_sport(item), str(item.get("fetchedOn") or "")
        if sport not in newest or stamp >= newest[sport][0]:
            newest[sport] = (stamp, _zone_set_content(item))
    return newest


def _stamp_changed_zone_sets(payload: dict[str, Any], stored: Any, day: str) -> None:
    """Keep only the watch zone sets that differ from the newest stored set of their sport.

    A set is dated by the day it was first fetched: a changed one (a new
    threshold or basis) is stored as a new element with that day, and the
    earlier ones stay for the sessions of their days; an unchanged one is not
    stored again. A set that returns to an earlier value counts as changed.
    """
    incoming = payload.get("heart_rate_zones")
    if incoming is None:
        return
    newest = _newest_zone_sets(stored)
    changed = [
        {**item, "id": f"{day}-{_zone_set_sport(item).lower()}", "fetchedOn": day}
        for item in (incoming if isinstance(incoming, list) else [incoming])
        if isinstance(item, dict)
        and newest.get(_zone_set_sport(item), ("", ""))[1] != _zone_set_content(item)
    ]
    if changed:
        payload["heart_rate_zones"] = changed
    else:
        del payload["heart_rate_zones"]


def _merge_gear_freshness(
    source: str,
    incoming: Any,
    complete: bool,
    payload: dict[str, Any],
    freshness: dict[str, Any],
) -> bool:
    if source != "gear" or not isinstance(incoming, list) or not complete:
        return False
    freshness[source] = {
        "freshness": "current",
        "fetched_at": payload["synced_at"],
        "observed_at": payload["synced_at"],
    }
    return True


def _keep_gear_activity_ids(incoming: Any, previous: Any) -> None:
    """Keep an item's last known Garmin activity list when this sync could not read it.

    The kept list is marked stale, so maintenance counted from it reads as partial.
    """
    known = {
        garmin_gear_id(row): row
        for row in (previous if isinstance(previous, list) else [])
        if isinstance(row, dict)
        and garmin_gear_id(row)
        and isinstance(row.get("activity_ids"), list)
    }
    for row in incoming:
        if not isinstance(row, dict) or "activity_ids" in row:
            continue
        stored = known.get(garmin_gear_id(row))
        if stored is not None:
            row["activity_ids"] = stored["activity_ids"]
            row["activity_ids_stale"] = True
            if stored.get("activity_ids_truncated"):
                row["activity_ids_truncated"] = True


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
            "observed_at": (
                garmin_sleep_observed_at(incoming)
                if source == "sleep"
                else garmin_source_observed_at(incoming)
            ),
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
    if source == "cycling_ftp_history" and source in payload:
        payload[source] = merge_records(
            [incoming] if isinstance(incoming, dict) else incoming, None
        )
    elif source in GARMIN_COLLECTION_SOURCES and source in payload:
        payload[source] = merge_records(incoming, None)
    elif (
        isinstance(incoming, dict)
        and not incoming
        and (source in REPLACE_SECTIONS or source == "heart_rate_zones")
    ):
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
        sync_equipment: Callable[[dict[str, Any]], Any] | None = None,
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
        self._sync_equipment = sync_equipment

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

    def record_sdk_skipped(self, reason: str) -> None:
        """Keep the last SDK login skip so the card can ask for a new login."""
        self._set(
            SDK_SKIPPED_KEY,
            json.dumps(
                {"reason": reason, "at": self._utc_now()}, separators=(",", ":")
            ),
        )

    def record_personal_key_result(self, accepted: bool) -> None:
        """Mark a rejected Personal API key until an exchange succeeds again."""
        if accepted:
            if self._get(GARMIN_PERSONAL_KEY_REJECTED_KEY):
                self._set(GARMIN_PERSONAL_KEY_REJECTED_KEY, "")
        else:
            self._set(GARMIN_PERSONAL_KEY_REJECTED_KEY, self._utc_now())

    def personal_key_rejected(self) -> bool:
        return bool(self._get(GARMIN_PERSONAL_KEY_REJECTED_KEY))

    def clear_sdk_skipped(self) -> None:
        if self._get(SDK_SKIPPED_KEY):
            self._set(SDK_SKIPPED_KEY, "")

    def sdk_skipped(self) -> dict[str, str] | None:
        try:
            value = json.loads(self._get(SDK_SKIPPED_KEY) or "null")
        except TypeError, ValueError:
            value = None
        return sdk_skipped_view(value)

    def sdk_threshold_failure(self) -> dict[str, str] | None:
        """The SDK failure that freezes Garmin thresholds, or None (#1768).

        A skipped SDK login counts at once; otherwise the threshold reads must
        have failed in ``GARMIN_CAPABILITY_FAILURE_LIMIT`` syncs in a row.
        """
        skipped = self.sdk_skipped()
        if skipped:
            return skipped
        state = self._threshold_read_state()
        if int(state.get("count") or 0) < GARMIN_CAPABILITY_FAILURE_LIMIT:
            return None
        return {"reason": "requests_failed", "at": str(state.get("at") or "")}

    def _threshold_read_state(self) -> dict[str, Any]:
        try:
            value = json.loads(self._get(SDK_THRESHOLD_FAILURES_KEY) or "{}")
        except TypeError, ValueError:
            value = {}
        return value if isinstance(value, dict) else {}

    def _track_threshold_reads(self, payload: dict[str, Any]) -> None:
        """Count syncs in a row whose SDK threshold reads failed; a read resets.
        A read the rate-limit wait held back made no request: it counts for neither (#4760)."""
        failed = any(
            isinstance(entry, dict)
            and entry.get("source") in SDK_THRESHOLD_SOURCES
            and not entry.get("skipped")
            for entry in payload.get("errors") or ()
        )
        if failed:
            count = int(self._threshold_read_state().get("count") or 0) + 1
            self._set(
                SDK_THRESHOLD_FAILURES_KEY,
                json.dumps(
                    {"count": count, "at": self._utc_now()}, separators=(",", ":")
                ),
            )
        elif any(source in payload for source in SDK_THRESHOLD_SOURCES) and self._get(
            SDK_THRESHOLD_FAILURES_KEY
        ):
            self._set(SDK_THRESHOLD_FAILURES_KEY, "")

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

    def core_error_entries(self) -> list[dict[str, Any]]:
        """Return Garmin errors unrelated to the separate morning recovery read."""
        return [
            entry
            for entry in self.error_entries()
            if entry.get("source") != "body_battery"
        ]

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
            counters = self._snapshot_writer.write(
                db,
                payload,
                deletion_window=_source_deletion_window(payload, source),
            )
        if self._sync_equipment is not None and source != "fixture":
            # Equipment reads the canonical gear just written; the payload gives
            # only the gear's sync freshness.
            self._sync_equipment(payload)
        self._set(last_sync_key(GARMIN_ID), synced_at)
        self._mark_daily(end_date, limited)
        self._set(
            last_error_key(GARMIN_ID),
            ""
            if not payload.get("errors")
            else json.dumps(payload["errors"], ensure_ascii=False),
        )
        self._track_threshold_reads(payload)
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
        payload["sleep"] = normalize_fixture_sleep_dates(payload.get("sleep"), today)
        payload.setdefault("start", start.isoformat())
        payload.setdefault("end", today.isoformat())
        payload["synced_at"] = self._utc_now()
        payload.setdefault("errors", [])
        payload["source"] = "fixture"
        return payload
