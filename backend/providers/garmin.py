"""Dependency-light Garmin collection adapter.

The application owns authentication, persistence, locking, and redaction.
This module only coordinates calls on an already authenticated Garmin client
and returns a bounded, provider-labelled collection result.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Collection, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any, Final

from backend.canonical.garmin_payload import ACTIVITY_RATINGS_SECTION
from backend.canonical.section_items import answer_days, record_day
from backend.canonical.vocabulary import GARMIN_ID
from backend.providers.garmin_capability import (
    NOT_FOUND,
    RATE_LIMITED,
    GarminRateLimitSkipped,
    RateLimitGate,
    capability_failure_class,
)
from backend.providers.garmin_daily_families import (
    FAMILY_SECTIONS,
    collect_daily_families,
)
from backend.providers.garmin_fields import (
    GARMIN_ACTIVE_KCAL_ALIASES,
    GARMIN_DATE_ALIASES,
    GARMIN_RESTING_KCAL_ALIASES,
    GARMIN_TOTAL_KCAL_ALIASES,
    first_present,
    flatten_daily_summary,
)
from backend.providers.garmin_morning import has_night
from backend.providers.garmin_training_mapping import history_element
from backend.providers.garmin_weight_walk import WALK_DATE_KEYS

try:
    from garminconnect import Garmin as GarminClient
except ImportError:  # Optional dependency for installations without Garmin enabled.
    GarminClient = None  # type: ignore[assignment,misc]


ExternalCall = Callable[[str, str, Callable[[], Any], dict[str, Any] | None], Any]
Redact = Callable[[str], str]
WarningLogger = Callable[[str, str, BaseException], None]
StatusCallback = Callable[[str], None]
CapabilityAllowed = Callable[[str], bool]
CapabilityFailure = Callable[[str, BaseException], None]
CapabilitySuccess = Callable[[str], None]


# The weigh-in days a current run reads, ending today; the read window is recorded
# (``weight_window``) so the sync merges the answer into the stored weigh-ins.
WEIGHT_READ_DAYS: Final = 90
# The days the historic training reads cover, ending today; a longer window is
# recorded (``training_window``) for the one-off re-read of #3729.
HISTORY_READ_DAYS: Final = 90
# The range-capable training sections the one-off re-read widens (#3729).
TRAINING_HISTORY_SECTIONS: Final = (
    "endurance_score",
    "running_tolerance",
    "training_readiness_history",
    "weekly_training_status",
)


# ``include_daily_metrics`` value of a run that reads the daily metrics and the SDK-only
# reads only once its own sleep read shows today's night (#4765).
AFTER_NIGHT: Final = "after_night"


@dataclass(frozen=True)
class GarminCollectionOptions:
    include_recovery: bool = True
    include_current_metrics: bool = True
    # ``None`` follows the collection profile: full/default collections include
    # historic metrics, while recovery/current-metric-free activity or
    # historical-minimal collections remain activities-only.  Callers can set
    # an explicit boolean to override that profile.
    include_historic_metrics: bool | None = None
    # ``False`` skips the slowly changing metrics (``GARMIN_DAILY_METRIC_SOURCES``)
    # unless the run reads an activity outside ``known_activity_ids``.
    # ``AFTER_NIGHT``: the day's first read, once this run's sleep shows today's night.
    include_daily_metrics: bool | str = True
    known_activity_ids: frozenset[str] | None = None
    # Activities whose watch rating is already stored (``activity_ratings``).
    rated_activity_ids: frozenset[str] = frozenset()
    # Days of Body Battery reports to read again, ending today; ``0`` reads none.
    # Needs ``include_recovery`` and ``include_current_metrics``.
    body_battery_reconcile_days: int = 0
    # Days of weigh-ins to read, ending today (#3718).
    weight_days: int = WEIGHT_READ_DAYS
    # Days of the range-capable training history to read, ending today (#3729).
    history_days: int = HISTORY_READ_DAYS
    # Earlier ISO days whose daily training status and load balance to read (#3729).
    daily_training_days: tuple[str, ...] = ()
    # The stored state of the raw daily families: ``provider_sync["daily_families"]`` (#4800).
    daily_families: Mapping[str, Any] = field(default_factory=dict)
    # Until when a rate limit holds the account, or None; the per-day reads wait for it (#4760).
    rate_limit_until: Callable[[], Any] | None = None

    @property
    def recent(self) -> bool:
        """Whether the run reads the current state, which the SDK-only reads belong to."""
        return self.include_recovery or self.include_current_metrics


# Garmin serves at most this many days of Body Battery reports per request.
BODY_BATTERY_RANGE_DAYS = 31

# Metrics that change at most daily or after an activity: they are read once per
# local day, after a new activity and on the athlete's own refresh instead of on
# every refresh. The first five are the SDK-only reads that used to run every time
# (#4765); the Personal API carries the rest of a refresh.
GARMIN_DAILY_METRIC_SOURCES = (
    "training_load_activities",
    "training_status",
    "daily_training_status",
    "training_load_balance",
    "readiness",
    "heart_rate_zones",
    "gear",
    "race_predictions",
    "personal_records",
    "max_metrics",
    "cycling_ftp",
    "running_threshold",
    "cycling_ftp_history",
    "endurance_score",
    "running_tolerance",
    "training_readiness_history",
    "weekly_training_status",
    # Raw Personal API families, read once a day without mapping (#4800).
    *FAMILY_SECTIONS,
)


class GarminClientFactory:
    """Create the optional Garmin SDK client without leaking it into the app root."""

    @staticmethod
    def available() -> bool:
        return GarminClient is not None

    @staticmethod
    def create(
        email: str | None, password: str | None, *, return_on_mfa: bool = False
    ) -> Any:
        if GarminClient is None:
            raise RuntimeError("The optional Garmin client library is unavailable.")
        if return_on_mfa:
            return GarminClient(email, password, return_on_mfa=True)
        return GarminClient(email, password)


def authenticate_client(
    client_factory: GarminClientFactory,
    email: str | None,
    password: str | None,
    login_argument: str,
    *,
    external_call: ExternalCall,
    tokenstore_exists: bool,
) -> tuple[Any, bool]:
    """Create and authenticate one Garmin SDK client through provider transport."""
    client = client_factory.create(email, password, return_on_mfa=True)
    mfa_status, _ = external_call(
        GARMIN_ID,
        "login",
        lambda: client.login(login_argument),
        {
            "email_configured": bool(email),
            "tokenstore_exists": tokenstore_exists,
        },
    )
    return client, bool(mfa_status)


def targeted_analysis_sources() -> dict[str, dict[str, tuple[str | None, Any]]]:
    """Return bounded targeted-read contracts of the pinned garminconnect SDK.

    The call shapes match the version pinned in requirements.txt. At runtime, an
    SDK method absent from the installed client remains an unsupported
    capability; never guess a Garmin endpoint from a newer or unrelated client.
    """
    date_range = lambda method, first, last: method(first.isoformat(), last.isoformat())
    latest_date = lambda method, _first, last: method(last.isoformat())
    no_dates = lambda method, _first, _last: method()
    return {
        "sessions": {"activities": ("get_activities_by_date", date_range)},
        "load": {
            "activities": ("get_activities_by_date", date_range),
            "training_load_activities": ("get_training_load_activities", date_range),
            "daily_training_status": ("get_daily_training_status", latest_date),
            "training_load_balance": (
                "get_training_four_week_load_balance",
                latest_date,
            ),
            "weekly_training_status": ("get_weekly_training_status", date_range),
        },
        "performance": {
            "cycling_ftp": ("get_cycling_ftp", no_dates),
            "running_threshold": (
                "get_lactate_threshold",
                lambda method, _first, _last: method(latest=True),
            ),
            "race_predictions": ("get_race_predictions", no_dates),
            "personal_records": ("get_personal_record", no_dates),
            "max_metrics": ("get_max_metrics_range", date_range),
            "cycling_ftp_history": (
                "get_functional_threshold_power_range",
                lambda method, first, last: method(
                    first.isoformat(),
                    last.isoformat(),
                    sport="CYCLING",
                    aggregation="daily",
                ),
            ),
            "endurance_score": (
                "get_endurance_score",
                lambda method, first, last: method(
                    first.isoformat(), last.isoformat(), aggregation="daily"
                ),
            ),
            "running_tolerance": (
                "get_running_tolerance",
                lambda method, first, last: method(
                    first.isoformat(), last.isoformat(), aggregation="daily"
                ),
            ),
            "training_readiness_history": ("get_training_readiness_range", date_range),
            "weekly_training_status": ("get_weekly_training_status", date_range),
        },
        "recovery": {
            "sleep": ("get_sleep_daily", date_range),
            "hrv": ("get_hrv_data_range", date_range),
            "readiness": ("get_training_readiness_range", date_range),
            "daily_stats": ("get_daily_summaries", date_range),
            "resting_hr": ("get_heart_rates", None),
        },
    }


def preserve_weight_response(value: Any) -> list[dict[str, Any]]:
    """Keep Garmin's raw weigh-in response intact for snapshot history.

    ``get_weigh_ins`` is already bounded by its date arguments. The returned
    object may contain historic samples and multiple measurements per day; the
    owning snapshot projection, not transport, decides what to display.
    """
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list) and all(isinstance(row, dict) for row in value):
        return value
    raise ValueError("Invalid Garmin weight response")


_WEIGHT_SNAPSHOT_SECTIONS = ("weighIns", "weigh_ins", "weight")
_WEIGHT_OPAQUE_SECTIONS_KEY = "_garmin_weight_opaque_sections"


def _sort_weight_metadata_list(rows: list[Any]) -> None:
    rows.sort(
        key=lambda row: (
            _weight_reading_order(row) if isinstance(row, dict) else (False, 0.0)
        ),
        reverse=True,
    )


def _merge_opaque_section_state(target: dict[str, list[Any]], value: Any) -> None:
    if isinstance(value, dict) and isinstance(value.get("sections"), dict):
        for name, rows in value["sections"].items():
            if isinstance(rows, list):
                for row in rows:
                    _preserve_opaque_weight_section(target, name, row)
        if "existing_value" in value:
            _preserve_opaque_weight_section(
                target, "_reserved_metadata", value["existing_value"]
            )
        return
    _preserve_opaque_weight_section(target, "_reserved_metadata", value)


def _merge_weight_metadata(
    target: dict[str, Any], source: dict[str, Any], *, envelope: bool = False
) -> None:
    for key, value in source.items():
        if envelope and (
            key in _WEIGHT_SNAPSHOT_SECTIONS or key == _WEIGHT_OPAQUE_SECTIONS_KEY
        ):
            continue
        _merge_weight_metadata_value(target, key, value)


def _merge_weight_metadata_value(target: dict[str, Any], key: str, value: Any) -> None:
    current = target.get(key)
    if isinstance(current, dict) and isinstance(value, dict):
        _merge_weight_metadata(current, value)
    elif isinstance(current, list) and isinstance(value, list):
        _merge_weight_metadata_lists(current, value)
    else:
        target[key] = copy.deepcopy(value)
        if isinstance(target[key], list):
            _sort_weight_metadata_list(target[key])


def _merge_weight_metadata_lists(target: list[Any], source: list[Any]) -> None:
    seen = {json.dumps(item, sort_keys=True, default=str) for item in target}
    for item in source:
        identity = json.dumps(item, sort_keys=True, default=str)
        if identity not in seen:
            seen.add(identity)
            target.append(item)
    _sort_weight_metadata_list(target)


def _weight_snapshot_documents(source: Any) -> list[dict[str, Any]]:
    documents = [source] if isinstance(source, dict) else source
    return (
        [row for row in documents if isinstance(row, dict)]
        if isinstance(documents, list)
        else []
    )


def _is_flat_weight_reading(document: dict[str, Any]) -> bool:
    return any(
        key in document for key in ("weight", "weightKg", "weight_kg")
    ) and not any(
        isinstance(document.get(name), list) for name in _WEIGHT_SNAPSHOT_SECTIONS
    )


def _collect_weight_document(
    document: dict[str, Any],
    readings: list[dict[str, Any]],
    metadata: dict[str, Any],
    opaque_sections: dict[str, list[Any]],
) -> None:
    if _is_flat_weight_reading(document):
        readings.append(document)
        return
    opaque_state = document.get(_WEIGHT_OPAQUE_SECTIONS_KEY)
    if opaque_state is not None:
        _merge_opaque_section_state(opaque_sections, opaque_state)
    _merge_weight_metadata(metadata, document, envelope=True)
    for name in _WEIGHT_SNAPSHOT_SECTIONS:
        rows = document.get(name)
        if isinstance(rows, list):
            readings.extend(row for row in rows if isinstance(row, dict))
        elif document.get(name) is not None:
            _preserve_opaque_weight_section(opaque_sections, name, document[name])


def _merge_weight_readings(
    readings: list[dict[str, Any]], previous_count: int
) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    positions: dict[str, int] = {}
    for index, reading in enumerate(readings):
        identities = _weight_snapshot_identities(reading)
        position = next(
            (positions[key] for key in identities if key in positions), None
        )
        if position is None:
            position = len(merged)
            merged.append(reading)
        elif index >= previous_count:
            merged[position] = reading
        for key in identities:
            positions[key] = position
    merged.sort(key=_weight_reading_order, reverse=True)
    return merged


def _weight_snapshot_identities(reading: dict[str, Any]) -> tuple[str, ...]:
    identities = [
        f"id:{key}:{reading[key]}"
        for key in (
            "samplePk",
            "sample_pk",
            "measurementId",
            "measurement_id",
            "weighInId",
            "recordId",
            "id",
        )
        if reading.get(key) not in (None, "")
    ]
    if identities:
        return tuple(identities)
    return (
        "raw:" + json.dumps(reading, sort_keys=True, ensure_ascii=False, default=str),
    )


def _preserve_opaque_weight_section(
    target: dict[str, list[Any]], name: str, value: Any
) -> None:
    rows = target.setdefault(name, [])
    identity = json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    if all(
        json.dumps(row, sort_keys=True, ensure_ascii=False, default=str) != identity
        for row in rows
    ):
        rows.append(copy.deepcopy(value))


def _weight_reading_order(reading: dict[str, Any]) -> tuple[bool, float]:
    for key in (
        "timestampGMT",
        "timestamp",
        "measurementDate",
        "calendarDate",
        "summaryDate",
        "date",
    ):
        value = reading.get(key)
        try:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                seconds = value / 1000 if value > 100_000_000_000 else value
                return True, float(seconds)
            if isinstance(value, str):
                parsed = datetime.fromisoformat(value.strip())
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                return True, parsed.timestamp()
        except OverflowError, OSError, TypeError, ValueError:
            continue
    return False, 0.0


def _weight_row_in_window(row: Any, window: tuple[date, date]) -> bool:
    if not isinstance(row, dict):
        return False
    raw = next((row[key] for key in WALK_DATE_KEYS if row.get(key)), None)
    try:
        if isinstance(raw, int | float) and not isinstance(raw, bool):
            # Epoch milliseconds, read as a UTC day like the health mapper does.
            day = datetime.fromtimestamp(float(raw) / 1000, UTC).date()
        else:
            day = date.fromisoformat(str(raw)[:10])
    except OverflowError, OSError, ValueError:
        return False
    return window[0] <= day <= window[1]


def _without_window_rows(previous: Any, window: tuple[date, date]) -> list[Any]:
    """Drop the earlier dated readings and dated summary rows of the window's days."""
    kept: list[Any] = []
    for document in _weight_snapshot_documents(previous):
        if _is_flat_weight_reading(document):
            if not _weight_row_in_window(document, window):
                kept.append(document)
            continue
        kept.append(
            {
                key: (
                    [row for row in value if not _weight_row_in_window(row, window)]
                    if isinstance(value, list)
                    else value
                )
                for key, value in document.items()
            }
        )
    return kept


def merge_weight_snapshots(
    incoming: Any, previous: Any, *, window: tuple[date, date] | None = None
) -> list[Any]:
    """Merge unique raw weigh-ins into one envelope, with newest readings first.

    ``window`` (inclusive days) marks a complete fetch: the earlier readings and
    dated summary rows of those days are replaced by the incoming ones, so a
    weigh-in deleted in Garmin goes. Undated rows and other days stay.
    """
    if window is not None:
        previous = _without_window_rows(previous, window)
    metadata: dict[str, Any] = {}
    readings: list[dict[str, Any]] = []
    opaque_sections: dict[str, list[Any]] = {}
    previous_count = 0
    for source, is_previous in ((previous, True), (incoming, False)):
        for document in _weight_snapshot_documents(source):
            _collect_weight_document(document, readings, metadata, opaque_sections)
        if is_previous:
            previous_count = len(readings)

    envelope: dict[str, Any] = {
        "weight": _merge_weight_readings(readings, previous_count)
    }
    envelope.update(metadata)
    if opaque_sections:
        envelope[_WEIGHT_OPAQUE_SECTIONS_KEY] = {"sections": opaque_sections}
    return [envelope]


def fetch_targeted_analysis(
    client: Any,
    area: str,
    start: date,
    end: date,
    *,
    external_call: ExternalCall,
    capability_allowed: Callable[[str], bool],
    capability_failure: Callable[[str, BaseException], None],
    capability_success: Callable[[str], None],
    warn: WarningLogger,
) -> tuple[dict[str, Any], dict[str, bool]]:
    """Fetch and shape one bounded targeted analysis area from Garmin."""
    sources = targeted_analysis_sources()[area]
    payload: dict[str, Any] = {}
    complete: dict[str, bool] = {}
    for source, (method_name, invoke) in sources.items():
        method = getattr(client, method_name, None) if method_name else None
        if not callable(method) or not capability_allowed(source):
            complete[source] = False
            continue
        if source == "resting_hr":
            payload[source], complete[source] = _fetch_resting_hr_days(
                method,
                start,
                end,
                external_call=external_call,
                capability_failure=capability_failure,
                capability_success=capability_success,
                warn=warn,
            )
            continue
        value, complete[source] = _fetch_analysis_range(
            source,
            method,
            invoke,
            start,
            end,
            external_call=external_call,
            capability_failure=capability_failure,
            capability_success=capability_success,
            warn=warn,
        )
        if complete[source]:
            payload[source] = (
                _with_resting_energy(client, value, external_call)
                if source == "daily_stats"
                else value
            )
    return payload, complete


def _fetch_resting_hr_days(
    method: Callable[..., Any],
    start: date,
    end: date,
    *,
    external_call: ExternalCall,
    capability_failure: Callable[[str, BaseException], None],
    capability_success: Callable[[str], None],
    warn: WarningLogger,
) -> tuple[list[dict[str, Any]], bool]:
    source = "resting_hr"
    rows: list[dict[str, Any]] = []
    failed = False
    for offset in range((end - start).days + 1):
        day = (start + timedelta(days=offset)).isoformat()

        def fetch_day(day: str = day, method: Callable[..., Any] = method) -> Any:
            return method(day)

        try:
            value = external_call(GARMIN_ID, source, fetch_day, {"date": day})
            if not isinstance(value, dict):
                raise TypeError("Invalid Garmin resting_hr response")
            if not any(key in value for key in ("calendarDate", "date", "summaryDate")):
                value = {"calendarDate": day, **value}
            rows.append(value)
        except Exception as exc:  # noqa: BLE001 - retain successful days.
            failed = True
            capability_failure(source, exc)
            warn(source, "Garmin analysis source failed", exc)
            # The days after a rate limit would only meet it again (#4735).
            if capability_failure_class(exc) == RATE_LIMITED:
                break
    if not failed:
        capability_success(source)
    return rows, not failed


def _fetch_analysis_range(
    source: str,
    method: Callable[..., Any],
    invoke: Callable[..., Any] | None,
    start: date,
    end: date,
    *,
    external_call: ExternalCall,
    capability_failure: Callable[[str, BaseException], None],
    capability_success: Callable[[str], None],
    warn: WarningLogger,
) -> tuple[Any, bool]:
    try:
        assert invoke is not None

        def fetch(
            invoke: Callable[..., Any] = invoke,
            method: Callable[..., Any] = method,
        ) -> Any:
            return invoke(method, start, end)

        value = external_call(
            GARMIN_ID,
            source,
            fetch,
            {"start": start.isoformat(), "end": end.isoformat()},
        )
        value = _normalize_targeted_analysis_response(source, value)
    except Exception as exc:  # noqa: BLE001 - isolate provider failures per source.
        capability_failure(source, exc)
        warn(source, "Garmin analysis source failed", exc)
        return None, False
    capability_success(source)
    return value, True


def fetch_targeted_nutrition(
    client: Any,
    source: str,
    start: date,
    end: date,
    *,
    external_call: ExternalCall,
) -> tuple[list[dict[str, Any]], bool]:
    """Fetch one bounded body measurement or daily energy range."""
    method_name = "get_weigh_ins" if source == "weight" else "get_daily_summaries"
    fetch = getattr(client, method_name, None)
    if not callable(fetch):
        raise NotImplementedError(f"Unsupported Garmin {source} range")
    value = external_call(
        GARMIN_ID,
        source,
        lambda: fetch(start.isoformat(), end.isoformat()),
        {"start": start.isoformat(), "end": end.isoformat()},
    )
    if source == "weight":
        return preserve_weight_response(value), True
    records = value.get("data") if isinstance(value, dict) else value
    if not isinstance(records, list) or any(
        not isinstance(row, dict) for row in records
    ):
        raise ValueError("Invalid Garmin daily_stats response")
    bounded = []
    complete = True
    for row in records:
        raw_day = row.get("calendarDate") or row.get("summaryDate") or row.get("date")
        try:
            observed = date.fromisoformat(str(raw_day)[:10])
        except ValueError:
            complete = False
            continue
        if start <= observed <= end:
            bounded.append(row)
    # A day the answer leaves out is not read: the range is incomplete, so the
    # refresh neither marks it read nor prunes its stored summary (#3157).
    days = {str(first_present(row, GARMIN_DATE_ALIASES))[:10] for row in bounded}
    complete = complete and len(days) == (end - start).days + 1
    return _with_resting_energy(client, bounded, external_call), complete


def fetch_daytime_values(client: Any, day: date) -> dict[str, list[dict[str, Any]]]:
    """Read one day's summary and Body Battery report, the values of the day (#2303).

    Errors propagate, so the caller's backoff and ``Retry-After`` apply.
    """
    stats, _complete = fetch_targeted_nutrition(
        client,
        "daily_stats",
        day,
        day,
        external_call=lambda _provider, _source, call, _context: call(),
    )
    battery = client.get_body_battery(day.isoformat(), day.isoformat())
    return {
        "daily_stats": stats,
        "body_battery": normalize_range_records("body_battery", battery or []),
    }


def _normalize_targeted_analysis_response(source: str, value: Any) -> Any:
    if not isinstance(value, (dict, list)):
        raise TypeError(f"Invalid Garmin {source} response")
    if source == "daily_stats" and isinstance(value, dict):
        value = value.get("data")
    if source == "hrv" and isinstance(value, dict):
        value = value.get("hrvSummaries")
    if source in {"daily_stats", "hrv"} and (
        not isinstance(value, list) or any(not isinstance(row, dict) for row in value)
    ):
        raise TypeError(f"Invalid Garmin {source} response records")
    return value


def normalize_range_records(source: str, value: Any) -> list[dict[str, Any]]:
    """Normalize the current SDK range contracts, rejecting unknown response shapes."""
    if source == "hrv" and isinstance(value, dict) and "hrvSummaries" in value:
        value = value["hrvSummaries"]
    if not isinstance(value, list) or any(
        not isinstance(record, dict) for record in value
    ):
        raise ValueError(f"Invalid Garmin {source} range response")
    return value


def _add_error(
    payload: dict[str, Any],
    source: str,
    exc: BaseException,
    redact: Redact,
    warn: WarningLogger | None,
) -> None:
    message = redact(str(exc))[:500]
    entry: dict[str, Any] = {"source": source, "message": message}
    # A rate limit (HTTP 429) is named, so the refresh waits instead of asking for the athlete (#4735).
    if capability_failure_class(exc) == RATE_LIMITED:
        entry["error_code"] = RATE_LIMITED
        # A source the ladder held back is named once, not for every day it skipped (#4760).
        if isinstance(exc, GarminRateLimitSkipped):
            if any(error.get("source") == source for error in payload["errors"]):
                return
            entry["skipped"] = True
    payload["errors"].append(entry)
    if warn:
        warn(source, message, exc)


def _fetch_range(
    payload: dict[str, Any],
    pagination: dict[str, dict[str, Any]],
    key: str,
    fetch: Any,
    window_start: date,
    window_end: date,
    windows_count: int,
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
    capability_allowed: CapabilityAllowed | None,
    capability_failure: CapabilityFailure | None,
    capability_success: CapabilitySuccess | None,
) -> None:
    stats = pagination.setdefault(
        key, {"windows": windows_count, "records": 0, "complete": True}
    )
    if capability_allowed is not None and not capability_allowed(key):
        stats.update({"complete": False, "paused": True, "error": "capability_paused"})
        return
    try:
        value = external_call(
            "garmin",
            key,
            lambda: fetch(window_start.isoformat(), window_end.isoformat()),
            {
                "window_start": window_start.isoformat(),
                "window_end": window_end.isoformat(),
            },
        )
        records = normalize_range_records(key, value)
        payload.setdefault(key, []).extend(records)
        stats["records"] = int(stats["records"]) + len(records)
        stats.setdefault("completed_windows", []).append(
            {"start": window_start.isoformat(), "end": window_end.isoformat()}
        )
        if capability_success:
            capability_success(key)
    except Exception as exc:  # noqa: BLE001 - SDK errors vary; retain other sources and redact.
        stats["complete"] = False
        stats["error"] = redact(str(exc))[:500]
        if capability_failure:
            capability_failure(key, exc)
        _add_error(payload, key, exc, redact, warn)


def _collect_ranges(
    client: Any,
    windows: list[tuple[date, date]],
    payload: dict[str, Any],
    pagination: dict[str, dict[str, Any]],
    include_recovery: bool,
    status: StatusCallback | None,
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
    capability_allowed: CapabilityAllowed | None,
    capability_failure: CapabilityFailure | None,
    capability_success: CapabilitySuccess | None,
) -> None:
    """Read the activity list per window, with sleep and HRV for a recovery run.

    The SDK-only training load follows in ``_collect_training_load`` once the day's
    SDK read is due (#4765)."""
    for index, (window_start, window_end) in enumerate(windows, 1):
        if status:
            status(f"Garmin: Zeitraum {index}/{len(windows)} wird synchronisiert…")
        requests = [("activities", client.get_activities_by_date)]
        if include_recovery:
            requests[0:0] = [
                ("sleep", client.get_sleep_daily),
                ("hrv", client.get_hrv_data_range),
            ]
        with ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="garmin-range"
        ) as executor:
            futures = [
                executor.submit(
                    _fetch_range,
                    payload,
                    pagination,
                    key,
                    fetch,
                    window_start,
                    window_end,
                    len(windows),
                    external_call,
                    redact,
                    warn,
                    capability_allowed,
                    capability_failure,
                    capability_success,
                )
                for key, fetch in requests
            ]
            for future in futures:
                future.result()


def _collect_training_status(
    client: Any,
    windows: list[tuple[date, date]],
    payload: dict[str, Any],
    pagination: dict[str, dict[str, Any]],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
    read_daily: bool,
) -> None:
    """Read the SDK-only training status of the latest window day, once the day's
    SDK read is due: a current-state read, not one call per window day."""
    if not read_daily:
        return
    latest = max(window_end for _, window_end in windows)
    _collect_daily_stats(
        client,
        [(latest, latest)],
        payload,
        pagination,
        external_call,
        redact,
        warn,
        source="training_status",
        method="get_training_status",
    )


def _collect_training_load(
    client: Any,
    windows: list[tuple[date, date]],
    payload: dict[str, Any],
    pagination: dict[str, dict[str, Any]],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
    capability: tuple[
        CapabilityAllowed | None, CapabilityFailure | None, CapabilitySuccess | None
    ],
    options: GarminCollectionOptions,
    read_daily: bool,
) -> None:
    """Read the SDK-only training load of a run whose day's SDK read is due."""
    if not (read_daily and options.recent):
        return
    fetch = getattr(client, "get_training_load_activities", None)
    if not callable(fetch):
        return
    for window_start, window_end in windows:
        _fetch_range(
            payload,
            pagination,
            "training_load_activities",
            fetch,
            window_start,
            window_end,
            len(windows),
            external_call,
            redact,
            warn,
            *capability,
        )


def _collect_body_battery(
    client: Any,
    today: date,
    days: int,
    payload: dict[str, Any],
    pagination: dict[str, dict[str, Any]],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
    capability_allowed: CapabilityAllowed | None,
    capability_failure: CapabilityFailure | None,
    capability_success: CapabilitySuccess | None,
) -> None:
    """Read the last ``days`` days of Body Battery reports, ending today.

    A report is the whole day's levels with its charged and drained totals, so a
    later read replaces the partial report an earlier morning read stored. Body
    Battery stays optional like the morning read: a failure or a paused source
    adds no payload error and no incomplete range, so it does not mark the
    Garmin sync partial. It counts toward the shared ``body_battery`` pause, and
    the sync tries again until a read succeeds.
    """
    fetch = getattr(client, "get_body_battery", None)
    if not callable(fetch):
        return
    if capability_allowed is not None and not capability_allowed("body_battery"):
        return
    first = today - timedelta(days=max(1, days) - 1)
    records: list[dict[str, Any]] = []
    try:
        while first <= today:
            last = min(first + timedelta(days=BODY_BATTERY_RANGE_DAYS - 1), today)
            value = external_call(
                "garmin",
                "body_battery",
                partial(fetch, first.isoformat(), last.isoformat()),
                {
                    "window_start": first.isoformat(),
                    "window_end": last.isoformat(),
                    "purpose": "reconciliation",
                },
            )
            if value is not None:
                records.extend(normalize_range_records("body_battery", value))
            first = last + timedelta(days=1)
    except Exception as exc:  # noqa: BLE001 - SDK errors vary; the other sources stay.
        if capability_failure:
            capability_failure("body_battery", exc)
        if warn:
            warn("body_battery", redact(str(exc))[:500], exc)
        return
    if capability_success:
        capability_success("body_battery")
    payload["body_battery"] = records
    pagination["body_battery"] = {
        "windows": 1,
        "records": len(records),
        "complete": True,
    }


def _daily_stats_records(value: Any, current: date) -> list[dict[str, Any]]:
    records = value if isinstance(value, list) else [value]
    if any(not isinstance(record, dict) for record in records):
        raise ValueError("Invalid Garmin daily_stats response")
    return [
        record
        if any(key in record for key in ("calendarDate", "summaryDate", "date"))
        else {"calendarDate": current.isoformat(), **record}
        for record in records
    ]


def _with_resting_energy(
    client: Any, rows: list[dict[str, Any]], external_call: ExternalCall
) -> list[dict[str, Any]]:
    """Complete range rows that lack an energy value from the per-day summary.

    Garmin's daily-summaries range can omit the running day's resting calories,
    or a day's total calories, which the per-day summary reports (#3157). A
    row with resting and total kcal is complete (active is their difference)
    and makes no call. A failed or equally empty per-day read keeps the range
    row, whose other values remain valid; the summary only fills the values the
    row lacks.
    """
    fetch = getattr(client, "get_user_summary", None)
    if not callable(fetch):
        return rows
    completed: list[dict[str, Any]] = []
    for row in rows:
        day = first_present(row, GARMIN_DATE_ALIASES)
        if not isinstance(day, str) or not _missing_energy(row, _NEEDED_ENERGY):
            completed.append(row)
            continue
        try:
            summary = external_call(
                GARMIN_ID, "daily_stats", partial(fetch, day[:10]), {"date": day[:10]}
            )
        except Exception:  # noqa: BLE001 - the range row stays the result.
            summary = None
        if isinstance(summary, dict) and len(
            _missing_energy(summary, _ENERGY_ALIASES)
        ) < len(_ENERGY_ALIASES):
            # The summary only fills what the range row lacks; a range value stays.
            row = {
                **{
                    key: value
                    for key, value in summary.items()
                    if value is not None and value not in ("", [], {})
                },
                **{key: value for key, value in row.items() if value is not None},
            }
        completed.append(row)
    return completed


# A daily record is complete with resting and total kcal; a per-day summary
# helps when it has any of resting, total or active kcal (#3157).
_NEEDED_ENERGY = (GARMIN_RESTING_KCAL_ALIASES, GARMIN_TOTAL_KCAL_ALIASES)
_ENERGY_ALIASES = (*_NEEDED_ENERGY, GARMIN_ACTIVE_KCAL_ALIASES)


def _missing_energy(
    record: dict[str, Any], wanted: tuple[tuple[str, ...], ...]
) -> list[tuple[str, ...]]:
    """The ``wanted`` kcal alias groups a daily record has no value for.

    A nested record under a total alias (an empty ``calories`` object) is no value.
    """
    flat = flatten_daily_summary(record)
    return [
        aliases
        for aliases in wanted
        if first_present(flat, aliases) is None
        or isinstance(first_present(flat, aliases), Mapping)
    ]


def _collect_daily_stats_day(
    fetch: Any,
    current: date,
    payload: dict[str, Any],
    stats: dict[str, Any],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
    source: str = "daily_stats",
) -> None:
    try:
        value = external_call(
            "garmin",
            source,
            lambda: fetch(current.isoformat()),
            {"date": current.isoformat()},
        )
        records = _daily_stats_records(value, current)
        payload.setdefault(source, []).extend(records)
        stats["records"] = int(stats["records"]) + len(records)
    except Exception as exc:  # noqa: BLE001 - SDK errors vary; retain other sources and redact.
        stats["complete"] = False
        stats["error"] = redact(str(exc))[:500]
        _add_error(payload, source, exc, redact, warn)


def _collect_daily_stats(
    client: Any,
    windows: list[tuple[date, date]],
    payload: dict[str, Any],
    pagination: dict[str, dict[str, Any]],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
    source: str = "daily_stats",
    method: str = "get_user_summary",
) -> None:
    fetch = getattr(client, method, None)
    if not callable(fetch) or not windows:
        return
    stats = pagination.setdefault(
        source, {"windows": len(windows), "records": 0, "complete": True}
    )
    for window_start, window_end in windows:
        covered = (
            _collect_daily_summaries_window(
                client, window_start, window_end, payload, stats, external_call
            )
            if source == "daily_stats"
            else set()
        )
        current = window_start
        while current <= window_end:
            if current.isoformat() not in covered:
                _collect_daily_stats_day(
                    fetch, current, payload, stats, external_call, redact, warn, source
                )
            current += timedelta(days=1)


def _collect_daily_summaries_window(
    client: Any,
    start: date,
    end: date,
    payload: dict[str, Any],
    stats: dict[str, Any],
    external_call: ExternalCall,
) -> set[str]:
    fetch = getattr(client, "get_daily_summaries", None)
    if not callable(fetch):
        return set()
    try:
        response = external_call(
            "garmin",
            "daily_stats",
            partial(fetch, start.isoformat(), end.isoformat()),
            {"start": start.isoformat(), "end": end.isoformat()},
        )
        records = response.get("data") if isinstance(response, dict) else response
        if not isinstance(records, list) or any(
            not isinstance(row, dict) for row in records
        ):
            return set()
    except Exception:  # noqa: BLE001 - the per-day reader reports any actual gaps.
        return set()
    accepted: list[dict[str, Any]] = []
    covered: set[str] = set()
    for row in records:
        day = row.get("calendarDate") or row.get("summaryDate") or row.get("date")
        try:
            observed = date.fromisoformat(day[:10]) if isinstance(day, str) else None
        except ValueError:
            observed = None
        if observed is not None and start <= observed <= end:
            accepted.append(row)
            covered.add(observed.isoformat())
    accepted = _with_resting_energy(client, accepted, external_call)
    payload.setdefault("daily_stats", []).extend(accepted)
    stats["records"] = int(stats["records"]) + len(accepted)
    return covered


def _resting_value(row: Mapping[str, Any]) -> float | None:
    heart_rate = row.get("heartRate")
    for value in (
        row.get("restingHeartRate"),
        heart_rate.get("restingValue") if isinstance(heart_rate, Mapping) else None,
    ):
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value > 0
        ):
            return float(value)
    return None


def resting_rows(summaries: list[Any]) -> list[dict[str, Any]]:
    """Return one resting-heart-rate row per daily summary that carries one."""
    rows: list[dict[str, Any]] = []
    for row in summaries:
        if not isinstance(row, Mapping):
            continue
        day = record_day(row)
        value = _resting_value(row)
        if day is not None and value is not None:
            rows.append({"calendarDate": day, "restingHeartRate": value})
    return rows


def _collect_resting_hr_day(
    fetch: Any,
    current: date,
    payload: dict[str, Any],
    stats: dict[str, Any],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
) -> None:
    try:
        value = external_call(
            "garmin",
            "resting_hr",
            partial(fetch, current.isoformat()),
            {"date": current.isoformat()},
        )
        if not isinstance(value, dict):
            raise TypeError("Invalid Garmin resting_hr response")
        if not any(key in value for key in ("calendarDate", "date", "summaryDate")):
            value = {"calendarDate": current.isoformat(), **value}
        payload.setdefault("resting_hr", []).append(value)
        stats["records"] = int(stats["records"]) + 1
    except Exception as exc:  # noqa: BLE001 - SDK errors vary; retain other sources and redact.
        stats["complete"] = False
        stats["error"] = redact(str(exc))[:500]
        _add_error(payload, "resting_hr", exc, redact, warn)


def _collect_resting_hr(
    client: Any,
    windows: list[tuple[date, date]],
    payload: dict[str, Any],
    pagination: dict[str, dict[str, Any]],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
) -> None:
    fetch = getattr(client, "get_heart_rates", None)
    if not callable(fetch):
        return
    stats = pagination.setdefault(
        "resting_hr", {"windows": len(windows), "records": 0, "complete": True}
    )
    # Days whose daily summary already carries the resting value need no
    # intraday heart-rate download.
    covered: dict[str, dict[str, Any]] = {
        row["calendarDate"]: row
        for row in resting_rows(payload.get("daily_stats") or [])
    }
    for window_start, window_end in windows:
        current = window_start
        while current <= window_end:
            known = covered.get(current.isoformat())
            if known is None:
                _collect_resting_hr_day(
                    fetch, current, payload, stats, external_call, redact, warn
                )
            else:
                payload.setdefault("resting_hr", []).append(dict(known))
                stats["records"] = int(stats["records"]) + 1
            current += timedelta(days=1)


def _collect_profile_metrics(
    client: Any,
    payload: dict[str, Any],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
) -> None:
    """Read the heart-rate zones and gear, which change at most daily."""
    fetch = getattr(client, "get_heart_rate_zones", None)
    if callable(fetch):
        _collect_optional_metric(
            payload, "heart_rate_zones", fetch, None, external_call, redact, warn
        )
    if callable(getattr(client, "get_user_profile", None)) and callable(
        getattr(client, "get_gear", None)
    ):
        _collect_optional_metric(
            payload,
            "gear",
            lambda: _gear_inventory(client, external_call),
            None,
            external_call,
            redact,
            warn,
        )


def _collect_threshold_metrics(
    client: Any,
    payload: dict[str, Any],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
) -> None:
    """Read the cycling FTP and running threshold, which change at most daily."""
    fetch = getattr(client, "get_cycling_ftp", None)
    if callable(fetch):
        _collect_optional_metric(
            payload, "cycling_ftp", fetch, None, external_call, redact, warn
        )
    fetch = getattr(client, "get_lactate_threshold", None)
    if callable(fetch):
        _collect_optional_metric(
            payload,
            "running_threshold",
            lambda: fetch(latest=True),
            {"latest": True},
            external_call,
            redact,
            warn,
        )


def _collect_current_metrics(
    client: Any,
    today: date,
    payload: dict[str, Any],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
    include_daily: bool = True,
    weight_days: int = WEIGHT_READ_DAYS,
) -> dict[str, Any]:
    """Read the current metrics; ``include_daily`` adds the slowly changing ones.

    Returns the weigh-in read window as ``{"weight_window": ...}`` for the
    collection's ``provider_sync``, or nothing without a weigh-in reader.
    """
    if include_daily:
        _collect_profile_metrics(client, payload, external_call, redact, warn)
    max_metrics_start = today - timedelta(days=89)
    max_metrics_range = getattr(client, "get_max_metrics_range", None)
    metrics = (
        (
            "daily_training_status",
            "get_daily_training_status",
            lambda fetch: fetch(today.isoformat()),
            {"date": today.isoformat()},
        ),
        (
            "training_load_balance",
            "get_training_four_week_load_balance",
            lambda fetch: fetch(today.isoformat()),
            {"date": today.isoformat()},
        ),
        (
            "readiness",
            "get_training_readiness",
            lambda fetch: fetch(today.isoformat()),
            {"date": today.isoformat()},
        ),
        ("race_predictions", "get_race_predictions", lambda fetch: fetch(), None),
        # Read-only; the running records fill missing own distance bests (#2806).
        ("personal_records", "get_personal_record", lambda fetch: fetch(), None),
        (
            "max_metrics",
            "get_max_metrics_range",
            lambda fetch: _dated_max_metrics(
                fetch(max_metrics_start.isoformat(), today.isoformat())
            ),
            {
                "window_start": max_metrics_start.isoformat(),
                "window_end": today.isoformat(),
                "range_supported": callable(max_metrics_range),
            },
        ),
    )
    for key, method_name, invoke, details in metrics:
        if not include_daily and key in GARMIN_DAILY_METRIC_SOURCES:
            continue
        # A method the transport does not serve (SDK not connected) is skipped.
        fetch = getattr(client, method_name, None)
        if not callable(fetch):
            continue
        _collect_optional_metric(
            payload, key, partial(invoke, fetch), details, external_call, redact, warn
        )
    if include_daily:
        _collect_threshold_metrics(client, payload, external_call, redact, warn)
    fetch = getattr(client, "get_weigh_ins", None)
    if callable(fetch):
        weight_start = today - timedelta(days=weight_days - 1)
        _collect_optional_metric(
            payload,
            "weight",
            lambda: fetch(weight_start.isoformat(), today.isoformat()),
            {"window_start": weight_start.isoformat(), "window_end": today.isoformat()},
            external_call,
            redact,
            warn,
        )
        window = {"start": weight_start.isoformat(), "end": today.isoformat()}
        return {"weight_window": window}
    return {}


def _collect_historic_metrics(
    client: Any,
    today: date,
    payload: dict[str, Any],
    pagination: dict[str, dict[str, Any]],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
    capability_allowed: CapabilityAllowed | None,
    capability_failure: CapabilityFailure | None,
    capability_success: CapabilitySuccess | None,
) -> None:
    """Fetch optional, bounded historical metrics with explicit SDK semantics."""
    start = today - timedelta(days=HISTORY_READ_DAYS - 1)
    end = today
    requests = (
        (
            "cycling_ftp_history",
            getattr(client, "get_functional_threshold_power_range", None),
            lambda fetch: fetch(
                start.isoformat(),
                end.isoformat(),
                sport="CYCLING",
                aggregation="daily",
            ),
            "daily",
        ),
        (
            "endurance_score",
            getattr(client, "get_endurance_score", None),
            # Weekly buckets are keyed by their week start and hide newer days;
            # the analysis view picks the latest daily reading per week itself.
            lambda fetch: fetch(
                start.isoformat(), end.isoformat(), aggregation="daily"
            ),
            "daily",
        ),
        (
            "running_tolerance",
            getattr(client, "get_running_tolerance", None),
            lambda fetch: fetch(
                start.isoformat(), end.isoformat(), aggregation="daily"
            ),
            "daily",
        ),
        (
            "training_readiness_history",
            getattr(client, "get_training_readiness_range", None),
            lambda fetch: fetch(start.isoformat(), end.isoformat()),
            "daily",
        ),
        (
            "weekly_training_status",
            getattr(client, "get_weekly_training_status", None),
            lambda fetch: fetch(start.isoformat(), end.isoformat()),
            "weekly",
        ),
    )
    for key, fetch, invoke, aggregation in requests:
        stats = pagination.setdefault(
            key,
            {
                "windows": 1,
                "records": 0,
                "complete": True,
                "available": callable(fetch),
                "status": "pending" if callable(fetch) else "unsupported",
                "aggregation": aggregation,
            },
        )
        if not callable(fetch):
            continue
        if capability_allowed is not None and not capability_allowed(key):
            stats.update({"complete": False, "paused": True, "status": "paused"})
            continue
        details = {
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
            "aggregation": aggregation,
        }
        if key == "cycling_ftp_history":
            details["sport"] = "CYCLING"
        _fetch_historic_metric(
            key,
            fetch,
            invoke,
            details,
            stats,
            payload,
            external_call,
            redact,
            warn,
            capability_failure,
            capability_success,
        )


def _reread_training_history(
    client: Any,
    today: date,
    payload: dict[str, Any],
    days: int,
    external_call: Any,
    allowed: CapabilityAllowed | None,
) -> dict[str, Any]:
    """Read the training sections once more over ``days`` when it exceeds the
    regular window (#3729).

    It runs after the regular read, whose answer stays when this one fails or
    holds no day, and it touches no capability state; a paused source is not read
    and counts as failed, so the re-read stays due. A section that answers
    without days is neither failed nor answered, so it cannot keep the re-read
    due forever (#3756). Returns ``training_window``, the sections whose re-read
    failed (``training_refetch_failed``) and those that answered with days
    (``training_refetch_answered``) for ``provider_sync``.
    """
    if days <= HISTORY_READ_DAYS:
        return {}
    start, end = (today - timedelta(days=days - 1)).isoformat(), today.isoformat()
    calls = {
        "endurance_score": ("get_endurance_score", {"aggregation": "daily"}),
        "running_tolerance": ("get_running_tolerance", {"aggregation": "daily"}),
        "training_readiness_history": ("get_training_readiness_range", {}),
        "weekly_training_status": ("get_weekly_training_status", {}),
    }
    failed: list[str] = []
    answered: list[str] = []
    for key, (method, extra) in calls.items():
        fetch = getattr(client, method, None)
        if not callable(fetch):
            continue
        if allowed is not None and not allowed(key):
            failed.append(key)
            continue
        details = {"window_start": start, "window_end": end, **extra}
        try:
            value = external_call(
                "garmin", key, partial(fetch, start, end, **extra), details
            )
            _validate_historic_metric(value, key)
        except Exception:  # noqa: BLE001 - the regular answer stays.
            failed.append(key)
            continue
        if answer_days(value):
            payload[key] = value
            answered.append(key)
    return {
        "training_window": {"start": start, "end": end},
        "training_refetch_failed": failed,
        "training_refetch_answered": answered,
    }


def _read_daily_training_days(
    client: Any,
    payload: dict[str, Any],
    days: tuple[str, ...],
    external_call: Any,
) -> dict[str, Any]:
    """Read the daily training status and load balance of earlier ``days`` (#3729).

    Each answer is stored as one history element with its ``calendarDate``. The
    first failed call ends the batch; the days read before it count. Returns
    ``daily_training_read`` (the days read and whether a call failed). A client
    that serves neither source (no SDK this run) reads no day, so no day counts.
    """
    if not days:
        return {}
    methods = {
        "daily_training_status": "get_daily_training_status",
        "training_load_balance": "get_training_four_week_load_balance",
    }
    served = {
        key: fetch
        for key, method in methods.items()
        if callable(fetch := getattr(client, method, None))
    }
    if not served:
        return {}
    done: list[str] = []
    failed = False
    for day in days:
        answers: dict[str, Any] = {}
        try:
            for key, fetch in served.items():
                answers[key] = external_call(
                    "garmin", key, partial(fetch, day), {"day": day}
                )
        except Exception:  # noqa: BLE001 - the batch ends; the cursor stays.
            failed = True
            break
        for key, answer in answers.items():
            if isinstance(answer, dict) and answer:
                payload.setdefault(f"{key}_history", []).append(
                    history_element(answer, day)
                )
        done.append(day)
    return {"daily_training_read": {"days": done, "failed": failed}}


def _fetch_historic_metric(
    key,
    fetch,
    invoke,
    details,
    stats,
    payload,
    external_call,
    redact,
    warn,
    capability_failure,
    capability_success,
) -> None:
    try:
        value = external_call("garmin", key, partial(invoke, fetch), details)
        _validate_historic_metric(value, key)
        payload[key] = value
        stats.update(
            {
                "records": len(value) if isinstance(value, list) else 1,
                "status": "complete",
                "completed_windows": [details],
            }
        )
        if capability_success:
            capability_success(key)
    except Exception as exc:  # noqa: BLE001 - optional metric failures are isolated.
        stats.update(
            {"complete": False, "status": "failed", "error": redact(str(exc))[:500]}
        )
        if capability_failure:
            capability_failure(key, exc)
        _add_error(payload, key, exc, redact, warn)


def _gear_inventory(client: Any, external_call: ExternalCall) -> list[dict[str, Any]]:
    profile = external_call("garmin", "gear_profile", client.get_user_profile, None)
    profile_number = profile.get("id") if isinstance(profile, dict) else None
    if not profile_number:
        raise ValueError("Garmin gear profile is unavailable")
    inventory = external_call(
        "garmin", "gear_inventory", lambda: client.get_gear(profile_number), None
    )
    if isinstance(inventory, dict):
        inventory = inventory.get("gear")
    if not isinstance(inventory, list) or len(inventory) > 100:
        raise ValueError("Invalid Garmin gear inventory")
    result = []
    for item in inventory:
        normalized = _normalize_gear_row(item)
        if normalized is None:
            continue
        stats = _gear_usage_stats(client, normalized["gearUUID"], external_call)
        linked = _gear_activity_ids(client, normalized["gearUUID"], external_call)
        result.append({**normalized, "stats": stats or {}, **(linked or {})})
    return result


def _normalize_gear_row(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    gear_uuid = item.get("gearUUID") or item.get("uuid")
    if not gear_uuid:
        return None
    gear_name = (
        item.get("gearName")
        or item.get("displayName")
        or item.get("customMakeModel")
        or " ".join(
            str(item.get(key) or "").strip()
            for key in ("gearMakeName", "gearModelName")
            if item.get(key)
        )
    )
    return {
        **item,
        "gearUUID": str(gear_uuid),
        **({"gearName": str(gear_name)} if gear_name else {}),
    }


def _gear_usage_stats(
    client: Any, gear_uuid: str, external_call: ExternalCall
) -> dict[str, Any] | None:
    try:
        result = external_call(
            "garmin",
            "gear_usage",
            partial(client.get_gear_stats, gear_uuid),
            None,
        )
    except Exception:  # noqa: BLE001 - omit only this unavailable optional row.
        return None
    return result if isinstance(result, dict) else None


GEAR_ACTIVITIES_LIMIT = 1000


def _gear_activity_ids(
    client: Any, gear_uuid: str, external_call: ExternalCall
) -> dict[str, Any] | None:
    """Read the Garmin activities linked to one gear item (read-only).

    ``None`` means the link list is unknown (method missing or call failed), which
    is not the same as an empty list of activities.
    """
    fetch = getattr(client, "get_gear_activities", None)
    if not callable(fetch):
        return None
    try:
        result = external_call(
            "garmin",
            "gear_activities",
            partial(fetch, gear_uuid, GEAR_ACTIVITIES_LIMIT),
            None,
        )
    except Exception:  # noqa: BLE001 - omit only this unavailable optional row.
        return None
    if not isinstance(result, list):
        return None
    if not result and callable(getattr(client, "connectapi", None)):
        # The pinned SDK maps this endpoint's 404 to []. Check only ambiguous empty
        # results against the same authenticated URL so genuine empty 200s clear links.
        base = getattr(client, "garmin_connect_activities_baseurl", None)
        if not isinstance(base, str):
            return None
        try:
            verified = external_call(
                "garmin",
                "gear_activities",
                lambda: client.connectapi(
                    f"{base}{gear_uuid}/gear",
                    params={"start": 0, "limit": GEAR_ACTIVITIES_LIMIT},
                ),
                None,
            )
        except Exception:  # noqa: BLE001 - a hidden 404 leaves old links stale.
            return None
        if not isinstance(verified, list):
            return None
        result = verified
    ids = list(
        dict.fromkeys(
            str(item["activityId"])
            for item in result
            if isinstance(item, dict) and item.get("activityId") not in (None, "")
        )
    )
    linked: dict[str, Any] = {"activity_ids": ids}
    if len(result) >= GEAR_ACTIVITIES_LIMIT:
        linked["activity_ids_truncated"] = True
    return linked


def _dated_max_metrics(rows: Any) -> Any:
    """Date each maxmet daily row by its sport objects' day (#2345).

    The range leaves the row undated and dates ``generic`` and ``cycling``; the
    row's day keeps a stored element keyed by its day, so a changed value of the
    day replaces it instead of adding one.
    """
    if not isinstance(rows, list):
        return rows
    dated = []
    for row in rows:
        if isinstance(row, dict) and not row.get("calendarDate"):
            day = next(
                (
                    item["calendarDate"]
                    for item in row.values()
                    if isinstance(item, dict)
                    and isinstance(item.get("calendarDate"), str)
                    and item["calendarDate"]
                ),
                None,
            )
            if day:
                row = {**row, "calendarDate": day}
        dated.append(row)
    return dated


def _collect_optional_metric(
    payload: dict[str, Any],
    key: str,
    fetch: Any,
    details: Any,
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
) -> None:
    try:
        payload[key] = external_call("garmin", key, fetch, details)
    except Exception as exc:  # noqa: BLE001 - SDK errors vary; retain other sources and redact.
        _add_error(payload, key, exc, redact, warn)


ACTIVITY_DETAIL_MAX_CHART_POINTS = 2000


def collect_garmin_activity_detail(
    client: Any,
    activity_id: str,
    *,
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None = None,
    capability_allowed: CapabilityAllowed | None = None,
    capability_failure: CapabilityFailure | None = None,
    capability_success: CapabilitySuccess | None = None,
    exercise_sets: bool = False,
    workouts: bool = False,
    sdk_parts: Collection[str] = (),
) -> dict[str, Any]:
    """Collect one Garmin activity's detail parts, keeping each part that succeeds.

    Every part is a separate call. ``exercise_sets`` adds the exercise-set part,
    which the caller requests for strength activities only; ``workouts`` the
    workouts the activity ran, which it requests while none are stored;
    ``sdk_parts`` the raw SDK-only parts (``SDK_PARTS``, #4801) it requests while
    none is stored, which only an SDK transport serves. A paused part is skipped without a call and
    its capability is listed in ``skipped``; a failed part is omitted from the
    result and recorded in ``errors`` after redaction. ``errors`` and ``skipped``
    are present only when at least one part failed or was skipped.
    """
    payload: dict[str, Any] = {"activity_id": activity_id, "errors": []}
    skipped: list[str] = []
    parts = _activity_detail_parts(
        activity_id,
        exercise_sets=exercise_sets,
        workouts=workouts,
        sdk_parts=sdk_parts,
    )
    for capability, key, method_name, invoke in parts:
        method = getattr(client, method_name, None)
        if not callable(method):
            # The Personal API serves no splits or zone times and the SDK no FIT
            # file; a part no transport serves is absent, not incomplete.
            continue
        fetch = partial(invoke, method)
        if capability_allowed is not None and not capability_allowed(capability):
            skipped.append(capability)
            continue
        try:
            payload[key] = external_call(
                "garmin", capability, fetch, {"activity_id": activity_id}
            )
            if capability_success is not None:
                capability_success(capability)
        except Exception as exc:  # noqa: BLE001 - SDK errors vary; keep other parts and redact.
            if capability_failure is not None:
                capability_failure(capability, exc)
            _add_error(payload, capability, exc, redact, warn)
    skipped = _without_optional_parts(payload, skipped)
    if not payload["errors"]:
        del payload["errors"]
    if skipped:
        payload["skipped"] = skipped
    return payload


# The raw SDK-only parts of one activity (#4801), in call order, by payload key. The
# Personal API serves none of them; a later probe may move one there.
SDK_PARTS: Final[dict[str, tuple[str, str, Callable[[str, Any], Any]]]] = {
    "time_in_gear": (
        "activity_time_in_gear",
        "get_activity_time_in_gear",
        lambda activity_id, method: method(activity_id),
    ),
    "stamina_zones": (
        "activity_stamina_zones",
        "get_activity_stamina_time_in_zones",
        lambda activity_id, method: {
            metric: _answer_or_none(method, activity_id, metric)
            for metric in ("speed", "power")
        },
    ),
    "connect_iq_fields": (
        "activity_connect_iq_fields",
        "get_activity_connect_iq_fields",
        lambda activity_id, method: method(activity_id),
    ),
}
# Parts whose failure or pause never makes a detail incomplete: no later fetch is
# needed for them (the workouts of #4797 and the SDK parts of #4801).
OPTIONAL_PARTS: Final = frozenset(
    {"activity_workouts", *(capability for capability, *_rest in SDK_PARTS.values())}
)


def _answer_or_none(method: Callable[..., Any], *args: Any) -> Any:
    """One metric's answer, or None when Garmin has none for the activity (404), so
    the other metric's answer is kept and the part is not asked again."""
    try:
        return method(*args)
    except Exception as exc:
        if capability_failure_class(exc) == NOT_FOUND:
            return None
        raise


def _without_optional_parts(payload: dict[str, Any], skipped: list[str]) -> list[str]:
    """Drop a failed or paused optional part: it is no answer a later fetch asks
    again, never an incomplete detail; a rate limit still stops the fetch. Returns
    the remaining skipped parts."""
    payload["errors"] = [
        error
        for error in payload["errors"]
        if error.get("source") not in OPTIONAL_PARTS
        or error.get("error_code") == RATE_LIMITED
    ]
    return [item for item in skipped if item not in OPTIONAL_PARTS]


def _activity_detail_parts(
    activity_id: str,
    *,
    exercise_sets: bool,
    workouts: bool = False,
    sdk_parts: Collection[str] = (),
) -> tuple[tuple[str, str, str, Callable[[Any], Any]], ...]:
    """The detail parts to collect for one activity, in call order."""
    # (capability key, payload key, fetch). The capability key also names the
    # external call, matching ``_fetch_range``.
    parts: tuple[tuple[str, str, str, Callable[[Any], Any]], ...] = (
        (
            "activity_details",
            "details",
            "get_activity_details",
            lambda method: method(
                activity_id, maxchart=ACTIVITY_DETAIL_MAX_CHART_POINTS
            ),
        ),
        (
            "activity_splits",
            "splits",
            "get_activity_splits",
            lambda method: method(activity_id),
        ),
        (
            "activity_hr_zones",
            "hr_zones",
            "get_activity_hr_in_timezones",
            lambda method: method(activity_id),
        ),
        (
            "activity_power_zones",
            "power_zones",
            "get_activity_power_in_timezones",
            lambda method: method(activity_id),
        ),
        # Personal API only: device laps and full record streams from the file.
        (
            "activity_fit",
            "fit",
            "download_activity_fit",
            lambda method: method(activity_id),
        ),
    )
    if exercise_sets:
        # SDK only: the executed sets, including the athlete's Connect edits.
        parts += (
            (
                "activity_exercise_sets",
                "exercise_sets",
                "get_activity_exercise_sets",
                lambda method: method(activity_id),
            ),
        )
    if workouts:
        # The workouts the activity ran, for its planned unit (#4797): asked
        # only while none are stored for it.
        parts += (
            (
                "activity_workouts",
                "workouts",
                "get_activity_workouts",
                lambda method: method(activity_id),
            ),
        )
    for key, (capability, method_name, invoke) in SDK_PARTS.items():
        if key in sdk_parts:
            parts += (
                (
                    capability,
                    key,
                    method_name,
                    partial(invoke, activity_id),
                ),
            )
    return parts


def _validate_current_metrics(
    payload: dict[str, Any], redact: Redact, warn: WarningLogger | None
) -> None:
    keys = (
        "daily_training_status",
        "training_load_balance",
        "heart_rate_zones",
        "readiness",
        "race_predictions",
        "personal_records",
        "max_metrics",
        "cycling_ftp",
        "running_threshold",
        "weight",
        "gear",
        "cycling_ftp_history",
        "endurance_score",
        "running_tolerance",
    )
    for key in keys:
        if key in ("daily_training_status", "training_load_balance") and key in payload:
            if isinstance(payload[key], dict):
                continue
            payload.pop(key)
            _add_error(
                payload,
                key,
                ValueError(f"Invalid Garmin {key} response"),
                redact,
                warn,
            )
            continue
        if key in payload and not isinstance(payload[key], (dict, list)):
            payload.pop(key)
            _add_error(
                payload, key, ValueError(f"Invalid Garmin {key} response"), redact, warn
            )


# The athlete's own ratings live only in the single-activity read (summaryDTO).
ACTIVITY_RATING_KEYS = ("directWorkoutRpe", "directWorkoutFeel", "minHR")
# Activities of the last three days are read again, so a rating corrected after
# the save is picked up. Older ones of the last two weeks are read once, when no
# rating row is stored yet; history is not read (its Intervals.icu copy stays).
ACTIVITY_RATING_RECHECK_DAYS = 3
ACTIVITY_RATING_NEW_DAYS = 14
MAX_ACTIVITY_RATING_READS = 30


def _collect_activity_ratings(
    client: Any,
    payload: dict[str, Any],
    today: date,
    rated_activity_ids: frozenset[str],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
) -> None:
    """Read the ratings of unrated and recent activities into ``activity_ratings``.

    At most ``MAX_ACTIVITY_RATING_READS`` reads, newest first; the rest follow on
    later syncs. The first failed read (a rate limit, an outage) stops the reads
    of this run and is only logged: the ratings supplement the activities, so the
    sync stays complete and the stored ratings stay.
    """
    fetch = getattr(client, "get_activity", None)
    if not callable(fetch):
        return
    ratings: list[dict[str, Any]] = []
    for started, activity_id in _rating_candidates(payload, today, rated_activity_ids):
        try:
            value = external_call(
                GARMIN_ID,
                ACTIVITY_RATINGS_SECTION,
                partial(fetch, activity_id),
                {"activity_id": activity_id},
            )
        except Exception as exc:  # noqa: BLE001 - the activities stay complete.
            if warn:
                warn(ACTIVITY_RATINGS_SECTION, redact(str(exc))[:500], exc)
            break
        row = rating_row(value, activity_id, started)
        if row is not None:
            ratings.append(row)
    if ratings:
        payload[ACTIVITY_RATINGS_SECTION] = ratings


def _rating_candidates(
    payload: dict[str, Any], today: date, rated_activity_ids: frozenset[str]
) -> list[tuple[str, str]]:
    """(start, id) of the activities whose rating is read, newest first, capped."""
    recheck_from = (today - timedelta(days=ACTIVITY_RATING_RECHECK_DAYS)).isoformat()
    new_from = (today - timedelta(days=ACTIVITY_RATING_NEW_DAYS)).isoformat()
    candidates = sorted(
        (
            (str(row.get("startTimeLocal") or ""), str(row["activityId"]))
            for row in payload.get("activities") or []
            if isinstance(row, dict)
            and row.get("activityId") is not None
            and row.get("manualActivity") is not True
        ),
        reverse=True,
    )
    return [
        (started, activity_id)
        for started, activity_id in candidates
        if started[:10] >= recheck_from
        or (started[:10] >= new_from and activity_id not in rated_activity_ids)
    ][:MAX_ACTIVITY_RATING_READS]


def rating_row(value: Any, activity_id: str, started: str) -> dict[str, Any] | None:
    """The stored rating row of one single-activity read, or None without a summary.

    Every key is present, so a rating cleared on the watch clears the stored one.
    """
    summary = value.get("summaryDTO") if isinstance(value, dict) else None
    if not isinstance(summary, dict):
        return None
    return {
        "activityId": activity_id,
        "startTimeLocal": started,
        **{key: summary.get(key) for key in ACTIVITY_RATING_KEYS},
    }


def _reconciles_body_battery(options: GarminCollectionOptions) -> bool:
    """Body Battery is reconciled only by a current run that reads recovery."""
    return (
        options.body_battery_reconcile_days > 0
        and options.include_recovery
        and options.include_current_metrics
    )


def _rate_limit_gate(
    external_call: ExternalCall,
    options: GarminCollectionOptions,
    capability_failure: CapabilityFailure | None,
    capability_success: CapabilitySuccess | None,
) -> RateLimitGate:
    """The gate of one run; it starts waiting while a rate limit holds the account."""
    until = options.rate_limit_until
    return RateLimitGate(
        external_call,
        waiting=until is not None and until() is not None,
        capability_failure=capability_failure,
        capability_success=capability_success,
    )


def collect_garmin_data(
    client: Any,
    windows: Iterable[tuple[date, date]],
    *,
    start: date,
    today: date,
    synced_at: str,
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None = None,
    status: StatusCallback | None = None,
    capability_allowed: CapabilityAllowed | None = None,
    capability_failure: CapabilityFailure | None = None,
    capability_success: CapabilitySuccess | None = None,
    options: GarminCollectionOptions | None = None,
) -> dict[str, Any]:
    """Collect bounded Garmin data through injected application boundaries.

    The per-day reads without a capability of their own (daily stats, resting heart
    rate, training status, the current metrics, weight, ratings) skip once a rate
    limit holds the account (``options.rate_limit_until``) or any read of the run
    meets a 429 (#4760); they report it as a rate-limited error of their source.
    """
    windows = list(windows)
    collection_options = options or GarminCollectionOptions()
    gate = _rate_limit_gate(
        external_call,
        collection_options,
        capability_failure,
        capability_success,
    )
    capability_failure = gate.failure
    read = gate.call
    # The SDK-only reads stop while a rate limit holds the account (#4765).
    sdk_allowed = gate.holding(capability_allowed)
    payload: dict[str, Any] = {
        "synced_at": synced_at,
        "start": start.isoformat(),
        "end": today.isoformat(),
        "errors": [],
    }
    pagination: dict[str, dict[str, Any]] = {}
    _collect_ranges(
        client,
        windows,
        payload,
        pagination,
        collection_options.include_recovery,
        status,
        external_call,
        redact,
        warn,
        capability_allowed,
        capability_failure,
        capability_success,
    )
    # The daily SDK read: the first run of a local day, a new activity, the
    # athlete's own refresh and a retry of a failed source (#4765).
    read_daily = _daily_read_due(payload, collection_options, today)
    _ensure_sdk(client, collection_options, read_daily, sdk_allowed)
    _collect_training_load(
        client,
        windows,
        payload,
        pagination,
        external_call,
        redact,
        warn,
        (sdk_allowed, capability_failure, capability_success),
        collection_options,
        read_daily,
    )
    if collection_options.include_recovery:
        _collect_daily_stats(client, windows, payload, pagination, read, redact, warn)
        _collect_resting_hr(client, windows, payload, pagination, read, redact, warn)
        _collect_training_status(
            client, windows, payload, pagination, read, redact, warn, read_daily
        )
    if _reconciles_body_battery(collection_options):
        _collect_body_battery(
            client,
            today,
            collection_options.body_battery_reconcile_days,
            payload,
            pagination,
            external_call,
            redact,
            warn,
            capability_allowed,
            capability_failure,
            capability_success,
        )
    if (
        collection_options.include_recovery
        or collection_options.include_current_metrics
    ):
        # Historical chunks read no ratings: history keeps its Intervals.icu copy.
        _collect_activity_ratings(
            client,
            payload,
            today,
            collection_options.rated_activity_ids,
            read,
            redact,
            warn,
        )
    weight_window: dict[str, Any] = {}
    if collection_options.include_current_metrics:
        weight_window = _collect_current_metrics(
            client,
            today,
            payload,
            read,
            redact,
            warn,
            include_daily=read_daily,
            weight_days=collection_options.weight_days,
        )
    include_historic_metrics = collection_options.include_historic_metrics
    if include_historic_metrics is None:
        include_historic_metrics = read_daily and (
            options is None or collection_options.recent
        )
    training_window: dict[str, Any] = {}
    if include_historic_metrics:
        _collect_historic_metrics(
            client,
            today,
            payload,
            pagination,
            external_call,
            redact,
            warn,
            sdk_allowed,
            capability_failure,
            capability_success,
        )
        training_window = _reread_training_history(
            client,
            today,
            payload,
            collection_options.history_days,
            read,
            sdk_allowed,
        )
    daily_read = _read_daily_training_days(
        client, payload, collection_options.daily_training_days, read
    )
    provider_sync: dict[str, Any] = {
        "pagination": pagination,
        **weight_window,
        **training_window,
        **daily_read,
    }
    _record_device_sync(
        provider_sync,
        client,
        collection_options.include_current_metrics and read_daily,
        synced_at,
        read,
        redact,
        warn,
    )
    if _reconciles_body_battery(collection_options) and "body_battery" in pagination:
        provider_sync["body_battery_reconciled_on"] = today.isoformat()
    # Last: a rate limit on a raw family never skips a read the app maps (#4800).
    provider_sync.update(
        collect_daily_families(
            client,
            today,
            payload,
            collection_options.daily_families,
            read,
            lambda source, exc: _add_error(payload, source, exc, redact, warn),
            warn,
            daily=read_daily,
            current=collection_options.include_current_metrics,
        )
    )
    payload["provider_sync"] = provider_sync
    _validate_current_metrics(payload, redact, warn)
    if collection_options.include_current_metrics:
        _record_daily_metrics(
            payload, provider_sync, today, read_daily, collection_options
        )
    return payload


def _record_device_sync(
    provider_sync: dict[str, Any],
    client: Any,
    current: bool,
    read_at: str,
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
) -> None:
    """Record when the watch last uploaded to Garmin Connect, as UTC (#2807).

    Read-only and only on a ``current`` sync; ``read_at`` is that run's time. The pinned SDK answers a UTC time without an offset. A missing method,
    a failed call or an answer that is no time records nothing, so the stored
    state keeps the previous time; the run stays complete, and the answer is
    never logged here. ``device_sync_read_at`` says how current the time is.
    """
    if not current:
        return
    fetch = getattr(client, "get_sync_timestamp", None)
    if not callable(fetch):
        return
    try:
        value = external_call("garmin", "device_sync_timestamp", fetch, None)
    except Exception as exc:  # noqa: BLE001 - an optional fact; the run goes on.
        if warn:
            warn("device_sync_timestamp", redact(str(exc))[:500], exc)
        return
    if not isinstance(value, str) or len(value) > 40:
        return
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return
    parsed = parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed
    provider_sync["device_synced_at"] = parsed.astimezone(UTC).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    provider_sync["device_sync_read_at"] = read_at


def _record_daily_metrics(
    payload: dict[str, Any],
    provider_sync: dict[str, Any],
    today: date,
    read_daily: bool,
    options: GarminCollectionOptions,
) -> None:
    """Record the daily metric read; failed sources are read again next run.

    A run without a Body Battery reconciliation due keeps the stored reports and
    their freshness. A run that waits for the night (``AFTER_NIGHT``) still counts as
    the day's reconciliation, and the SDK-only reads stay due until one runs: it
    stamps ``sdk_read_on`` (#4765).
    """
    body_battery_idle = (
        options.include_recovery and options.body_battery_reconcile_days <= 0
    )
    skipped = (
        [
            source
            for source in GARMIN_DAILY_METRIC_SOURCES
            if source not in provider_sync["pagination"]
        ]
        if not read_daily
        else []
    )
    if body_battery_idle and "body_battery" not in provider_sync["pagination"]:
        skipped.append("body_battery")
    if skipped:
        # Skipped, not failed: the stored values and their freshness stay.
        provider_sync["skipped_sources"] = skipped
    if not read_daily:
        if options.include_daily_metrics:
            provider_sync["daily_metrics_on"] = today.isoformat()
        return
    provider_sync["daily_metrics_on"] = today.isoformat()
    provider_sync["sdk_read_on"] = today.isoformat()
    failed = {
        error.get("source")
        for error in payload.get("errors") or []
        if isinstance(error, dict)
    }
    # A failed raw family waits for tomorrow: it never starts another daily run (#4800).
    retry = [
        source
        for source in GARMIN_DAILY_METRIC_SOURCES
        if source in failed and source not in FAMILY_SECTIONS
    ]
    if retry:
        provider_sync["daily_metrics_retry"] = retry
        # A rate-limited source waits for its ladder step; another error is
        # retried hourly, at most three times a day (#4765).
        provider_sync["daily_metrics_retry_other"] = any(
            error.get("source") in retry and error.get("error_code") != RATE_LIMITED
            for error in payload.get("errors") or []
            if isinstance(error, dict)
        )


def _ensure_sdk(
    client: Any,
    options: GarminCollectionOptions,
    read_daily: bool,
    allowed: CapabilityAllowed,
) -> None:
    """Log the SDK in only for a run that reads the SDK-only sources, and not while a
    rate limit holds the account: a transport made without it (the Personal API
    alone carries the rest) connects here; the login reads the profile and the
    settings from Garmin (#4787)."""
    if read_daily and options.recent and allowed("sdk_login"):
        ensure = getattr(client, "ensure_sdk", None)
        if callable(ensure):
            ensure()


def _daily_read_due(
    payload: dict[str, Any], options: GarminCollectionOptions, today: date
) -> bool:
    """Whether the run reads the daily metrics and the SDK-only reads: the athlete's
    own refresh, a retry or the day's last chance (``include_daily_metrics`` true), a
    new activity, or the day's first read once this run's sleep shows tonight's night
    (``AFTER_NIGHT``: readiness and training status exist only then, #4765)."""
    wanted = options.include_daily_metrics
    if wanted == AFTER_NIGHT:
        wanted = has_night(payload.get("sleep"), today)
    return bool(wanted) or _reads_new_activity(payload, options.known_activity_ids)


def _reads_new_activity(
    payload: dict[str, Any], known_activity_ids: frozenset[str] | None
) -> bool:
    """Return whether the run read an activity missing from the stored snapshot."""
    if known_activity_ids is None:
        return False
    return any(
        isinstance(row, dict)
        and row.get("activityId") is not None
        and str(row["activityId"]) not in known_activity_ids
        for row in payload.get("activities") or []
    )


def _validate_historic_metric(value: Any, key: str) -> None:
    if not isinstance(value, (dict, list)):
        raise TypeError(f"Invalid Garmin {key} response")
    if isinstance(value, list) and any(not isinstance(item, dict) for item in value):
        raise TypeError(f"Invalid Garmin {key} response records")
