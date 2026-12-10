"""Read one bounded window of Garmin history for the one-off backfill.

The window yields the sections the regular sync stores, so the existing mappers
read them alike:

* ``daily_stats``: the daily summaries, read in ranges of at most 31 days.
* ``weight``: the raw weigh-in range response.

A client error or an unreadable answer skips only that source; any
other error (rate limit, network, rejected login) ends the read so the job is
retried and its cursor stays.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from functools import partial
from typing import Any, Final

from backend.canonical.section_items import record_day
from backend.canonical.vocabulary import GARMIN_ID
from backend.providers.garmin import (
    ExternalCall,
    normalize_range_records,
    preserve_weight_response,
)

DAILY_SUMMARY_RANGE_DAYS: Final = 31
# Weight range keys that list readings; the SDK and Personal API share them.
_WEIGHT_READING_KEYS: Final = ("dailyWeightSummaries", "dateWeightList", "weighIns")


class WellnessSourcePaused(RuntimeError):
    """A wellness source is paused after repeated Garmin failures; retry later."""


@dataclass(frozen=True)
class WellnessHistoryHooks:
    """Policy the sync owner supplies to one wellness history read.

    ``skippable`` names errors that only skip the failed night or source (a client
    error, an unreadable answer); any other error (rate limit, network, rejected
    login) ends the read so the job is retried and the cursor stays.
    """

    skippable: Callable[[BaseException], bool]
    capability_allowed: Callable[[str], bool] = lambda _source: True
    capability_failure: Callable[[str, BaseException], None] = lambda *_: None
    capability_success: Callable[[str], None] = lambda _source: None


def collect_wellness_history(
    client: Any,
    start: date,
    end: date,
    *,
    external_call: ExternalCall,
    hooks: WellnessHistoryHooks,
) -> dict[str, Any]:
    """Return the wellness sections of ``start``..``end`` (inclusive days).

    A paused source or an error that is not skippable raises. A skippable failure
    lists its source in ``skipped_sources`` and stores nothing for it, so one
    permanently failing window never blocks the walk.
    """
    readers: dict[str, Callable[[], list[Any]]] = {
        "daily_stats": lambda: _daily_summaries(client, start, end, external_call),
        "weight": lambda: _weigh_ins(client, start, end, external_call),
    }
    payload: dict[str, Any] = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "skipped_sources": [],
    }
    pagination: dict[str, dict[str, Any]] = {}
    for source, read in readers.items():
        records = _read_source(source, read, hooks)
        if records is None:
            payload["skipped_sources"].append(source)
            pagination[source] = {"records": 0}
            continue
        payload[source] = records
        pagination[source] = {"records": len(records)}
    payload["provider_sync"] = {"pagination": pagination}
    return payload


def _read_source(
    source: str, read: Callable[[], list[Any]], hooks: WellnessHistoryHooks
) -> list[Any] | None:
    """One source's records, or None when it is skipped for this chunk."""
    if not hooks.capability_allowed(source):
        raise WellnessSourcePaused(source)
    try:
        records = read()
    except Exception as exc:
        if not hooks.skippable(exc):
            # Only real provider failures count toward the shared pause; a
            # skipped history window must not pause the hourly sync.
            hooks.capability_failure(source, exc)
            raise
        return None
    hooks.capability_success(source)
    return records


def _in_window(record: object, start: date, end: date) -> bool:
    day = record_day(record)
    return day is not None and start.isoformat() <= day <= end.isoformat()


def _daily_summaries(
    client: Any, start: date, end: date, external_call: ExternalCall
) -> list[Any]:
    rows: list[Any] = []
    first = start
    while first <= end:
        last = min(first + timedelta(days=DAILY_SUMMARY_RANGE_DAYS - 1), end)
        value = external_call(
            GARMIN_ID,
            "daily_stats",
            partial(client.get_daily_summaries, first.isoformat(), last.isoformat()),
            {"window_start": first.isoformat(), "window_end": last.isoformat()},
        )
        data = value.get("data") if isinstance(value, Mapping) else value
        if data is not None:
            rows.extend(
                row
                for row in normalize_range_records("daily_stats", data)
                if _in_window(row, start, end)
            )
        first = last + timedelta(days=1)
    return rows


def _weigh_ins(
    client: Any, start: date, end: date, external_call: ExternalCall
) -> list[Any]:
    value = external_call(
        GARMIN_ID,
        "weight",
        lambda: client.get_weigh_ins(start.isoformat(), end.isoformat()),
        {"window_start": start.isoformat(), "window_end": end.isoformat()},
    )
    if value is None or (
        isinstance(value, Mapping)
        and not any(value.get(key) for key in _WEIGHT_READING_KEYS)
    ):
        # A range without weigh-ins is no record: an empty envelope is not stored.
        return []
    return preserve_weight_response(value)
