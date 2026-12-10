"""Dependency-light Garmin collection adapter.

The application owns authentication, persistence, locking, and redaction.
This module only coordinates calls on an already authenticated Garmin client
and returns a bounded, provider-labelled collection result.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any, Final

from backend.canonical.vocabulary import GARMIN_ID
from backend.providers.garmin_capability import (
    RATE_LIMITED,
    GarminRateLimitSkipped,
    RateLimitGate,
    capability_failure_class,
)
from backend.providers.garmin_fields import (
    GARMIN_ACTIVE_KCAL_ALIASES,
    GARMIN_DATE_ALIASES,
    GARMIN_RESTING_KCAL_ALIASES,
    GARMIN_TOTAL_KCAL_ALIASES,
    first_present,
    flatten_daily_summary,
)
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


@dataclass(frozen=True)
class GarminCollectionOptions:
    # The daily summaries (energy) of the windows.
    include_recovery: bool = True
    # The weigh-ins of the last ``weight_days`` days.
    include_current_metrics: bool = True
    # The run counts as the day's reconciling read (``daily_metrics_on``).
    include_daily_metrics: bool = True
    # Days of weigh-ins to read, ending today (#3718).
    weight_days: int = WEIGHT_READ_DAYS
    # Until when a rate limit holds the account, or None; the per-day reads wait for it (#4760).
    rate_limit_until: Callable[[], Any] | None = None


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


def normalize_range_records(source: str, value: Any) -> list[dict[str, Any]]:
    """Normalize the current SDK range contracts, rejecting unknown response shapes."""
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


def _collect_activities(
    client: Any,
    windows: list[tuple[date, date]],
    payload: dict[str, Any],
    pagination: dict[str, dict[str, Any]],
    status: StatusCallback | None,
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
    capability_allowed: CapabilityAllowed | None,
    capability_failure: CapabilityFailure | None,
    capability_success: CapabilitySuccess | None,
) -> None:
    """Read the activity list of each window."""
    for index, (window_start, window_end) in enumerate(windows, 1):
        if status:
            status(f"Garmin: Zeitraum {index}/{len(windows)} wird synchronisiert…")
        _fetch_range(
            payload,
            pagination,
            "activities",
            client.get_activities_by_date,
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


def _collect_daily_stats(
    client: Any,
    windows: list[tuple[date, date]],
    payload: dict[str, Any],
    pagination: dict[str, dict[str, Any]],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
) -> None:
    """Read the daily summaries of each window, a day alone when the range misses it."""
    fetch = getattr(client, "get_user_summary", None)
    if not callable(fetch) or not windows:
        return
    stats = pagination.setdefault(
        "daily_stats", {"windows": len(windows), "records": 0, "complete": True}
    )
    for window_start, window_end in windows:
        covered = _collect_daily_summaries_window(
            client, window_start, window_end, payload, stats, external_call
        )
        current = window_start
        while current <= window_end:
            if current.isoformat() not in covered:
                _collect_daily_stats_day(
                    fetch, current, payload, stats, external_call, redact, warn
                )
            current += timedelta(days=1)


def _collect_daily_stats_day(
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
            "daily_stats",
            lambda: fetch(current.isoformat()),
            {"date": current.isoformat()},
        )
        records = _daily_stats_records(value, current)
        payload.setdefault("daily_stats", []).extend(records)
        stats["records"] = int(stats["records"]) + len(records)
    except Exception as exc:  # noqa: BLE001 - SDK errors vary; retain other sources and redact.
        stats["complete"] = False
        stats["error"] = redact(str(exc))[:500]
        _add_error(payload, "daily_stats", exc, redact, warn)


def _collect_weight(
    client: Any,
    today: date,
    payload: dict[str, Any],
    external_call: ExternalCall,
    redact: Redact,
    warn: WarningLogger | None,
    weight_days: int,
) -> dict[str, Any]:
    """Read the weigh-ins of the last ``weight_days`` days.

    Returns the read window as ``{"weight_window": ...}`` for the collection's
    ``provider_sync``, or nothing without a weigh-in reader.
    """
    fetch = getattr(client, "get_weigh_ins", None)
    if not callable(fetch):
        return {}
    start = today - timedelta(days=weight_days - 1)
    window = {"start": start.isoformat(), "end": today.isoformat()}
    try:
        value = external_call(
            "garmin",
            "weight",
            lambda: fetch(start.isoformat(), today.isoformat()),
            {"window_start": window["start"], "window_end": window["end"]},
        )
        if not isinstance(value, (dict, list)):
            raise TypeError("Invalid Garmin weight response")
        payload["weight"] = value
    except Exception as exc:  # noqa: BLE001 - SDK errors vary; retain other sources and redact.
        _add_error(payload, "weight", exc, redact, warn)
    return {"weight_window": window}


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

    A run reads the activity list of its windows, the daily summaries and the
    weigh-ins. The per-day reads without a capability of their own (daily stats,
    weight) skip once a rate limit holds the account (``options.rate_limit_until``)
    or any read of the run meets a 429 (#4760); they report it as a rate-limited
    error of their source.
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
    payload: dict[str, Any] = {
        "synced_at": synced_at,
        "start": start.isoformat(),
        "end": today.isoformat(),
        "errors": [],
    }
    pagination: dict[str, dict[str, Any]] = {}
    _collect_activities(
        client,
        windows,
        payload,
        pagination,
        status,
        external_call,
        redact,
        warn,
        capability_allowed,
        capability_failure,
        capability_success,
    )
    if collection_options.include_recovery:
        _collect_daily_stats(client, windows, payload, pagination, read, redact, warn)
    provider_sync: dict[str, Any] = {"pagination": pagination}
    if collection_options.include_current_metrics:
        provider_sync.update(
            _collect_weight(
                client,
                today,
                payload,
                read,
                redact,
                warn,
                collection_options.weight_days,
            )
        )
        if collection_options.include_daily_metrics:
            provider_sync["daily_metrics_on"] = today.isoformat()
    payload["provider_sync"] = provider_sync
    return payload


def fetch_daytime_values(client: Any, day: date) -> dict[str, list[dict[str, Any]]]:
    """Read one day's summary, the values of the day (#2303).

    Errors propagate, so the caller's backoff and ``Retry-After`` apply.
    """
    stats, _complete = fetch_targeted_nutrition(
        client,
        "daily_stats",
        day,
        day,
        external_call=lambda _provider, _source, call, _context: call(),
    )
    return {"daily_stats": stats}
