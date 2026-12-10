"""Persist the per-provider canonical coverage summary at ingest time.

Coverage reports counts only: how many activities and observations a provider
contributed, how many mapping issues of each reason were met, and the observed
date range. The mapper issues exist only while a payload is mapped, so the
ingest stores the summary in the ``canonical_coverage:<provider>`` key of the
same unit of work that stores the payload. The value is JSON with counts, ISO
timestamps and dates, the mapper versions and the time zone it was computed
for. It holds no record references, field names or athlete text.

A stored summary is current only while its mapper versions and time zone equal the
current ones. By default anything else (missing, corrupt, outdated) reads as "not
stored", and a caller before the first completed backfill reports no summary for
that provider. After that backfill the caller loads with
``allow_outdated`` and keeps reporting the last persisted summary until the next
ingest replaces it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from copy import replace
from datetime import date, datetime, tzinfo
from typing import Any, Final, cast

from backend.canonical.coverage import ProviderCoverage, summarize_provider
from backend.canonical.mapping import IssueReason
from backend.canonical.vocabulary import ProviderId
from backend.db import canonical_store
from backend.db.repositories import KeyValueRepository
from backend.providers.canonical_plans import (
    current_mapper_versions,
)
from backend.providers.snapshot_projection import (
    project_garmin_snapshot,
    stored_retrieved_at,
)

COVERAGE_KEY_PREFIX: Final = "canonical_coverage:"


def coverage_key(provider: ProviderId) -> str:
    return f"{COVERAGE_KEY_PREFIX}{provider.value}"


def garmin_payload_coverage(
    payload: object, *, zone: tzinfo
) -> ProviderCoverage | None:
    """Summarize a stored Garmin payload, or None without a stored sync time."""
    stored_at = stored_retrieved_at(payload, zone=zone)
    if stored_at is None:
        return None
    activities, observations = project_garmin_snapshot(
        payload, zone=zone, retrieved_at=stored_at
    )
    return summarize_provider(ProviderId.GARMIN, stored_at, activities, observations)


def garmin_ingest_coverage(
    db: Any, payload: object, *, zone: tzinfo
) -> ProviderCoverage | None:
    """Summarize Garmin after one ingest: the tables' totals plus this fetch's issues.

    A Garmin write carries only the sections it fetched, so the record counts and
    the observed range come from the tables, which hold everything ingested so far.
    The fetch time and the mapping issue counts are those of the written payload.
    """
    return _stored_totals(db, garmin_payload_coverage(payload, zone=zone))


def _stored_totals(
    db: Any, fetched: ProviderCoverage | None
) -> ProviderCoverage | None:
    """Replace a fetch's record counts and observed range by the tables' totals."""
    if fetched is None:
        return None
    totals = canonical_store.provider_totals(db, fetched.provider.value)
    oldest, newest = totals["oldest"], totals["newest"]
    return cast(
        ProviderCoverage,
        replace(
            fetched,
            activity_count=totals["activities"],
            observation_count=totals["observations"],
            first_observed_on=None if oldest is None else date.fromisoformat(oldest),
            last_observed_on=None if newest is None else date.fromisoformat(newest),
            fetched_activity_count=None,
            fetched_observation_count=None,
        ),
    )


class CanonicalCoverageStore:
    """Reads and writes the persisted coverage summaries in the key/value table."""

    def __init__(self, key_values: KeyValueRepository) -> None:
        self._key_values = key_values

    def persist(
        self, db: Any, coverage: ProviderCoverage | None, *, zone: tzinfo
    ) -> None:
        """Store a summary inside the caller's unit of work. None stores nothing."""
        if coverage is None:
            return
        self._key_values.set(
            db,
            coverage_key(coverage.provider),
            json.dumps(_encode(coverage, zone), sort_keys=True, separators=(",", ":")),
        )

    def load(
        self,
        db: Any,
        provider: ProviderId,
        *,
        zone: tzinfo,
        allow_outdated: bool = False,
    ) -> ProviderCoverage | None:
        """Return the stored summary, or None when absent, corrupt or outdated.

        ``allow_outdated`` also returns a summary computed for other mapper
        versions or another zone.
        """
        raw = self._key_values.get(db, coverage_key(provider))
        if raw is None:
            return None
        try:
            data = json.loads(raw)
            return _decode(data, provider, zone, allow_outdated=allow_outdated)
        except ValueError, TypeError, KeyError, AttributeError:
            return None


def _encode(coverage: ProviderCoverage, zone: tzinfo) -> dict[str, Any]:
    encoded = {
        "provider": coverage.provider.value,
        "mapper_versions": current_mapper_versions(),
        "zone": str(zone),
        "retrieved_at": _iso(coverage.retrieved_at),
        "activities_retrieved_at": _iso(coverage.activities_retrieved_at),
        "observations_retrieved_at": _iso(coverage.observations_retrieved_at),
        "activity_count": coverage.activity_count,
        "observation_count": coverage.observation_count,
        "issue_counts": {
            reason.value: count for reason, count in coverage.issue_counts.items()
        },
        "first_observed_on": _iso(coverage.first_observed_on),
        "last_observed_on": _iso(coverage.last_observed_on),
    }
    if coverage.fetched_activity_count is not None:
        encoded["fetched_activity_count"] = coverage.fetched_activity_count
        encoded["fetched_observation_count"] = coverage.fetched_observation_count
    return encoded


def _decode(
    data: object, provider: ProviderId, zone: tzinfo, *, allow_outdated: bool
) -> ProviderCoverage | None:
    if not isinstance(data, Mapping) or data["provider"] != provider.value:
        return None
    if not allow_outdated and (
        data["mapper_versions"] != current_mapper_versions()
        or data["zone"] != str(zone)
    ):
        return None
    retrieved_at = data["retrieved_at"]
    activities_retrieved_at = data.get("activities_retrieved_at", retrieved_at)
    observations_retrieved_at = data.get("observations_retrieved_at", retrieved_at)
    first = data["first_observed_on"]
    last = data["last_observed_on"]
    return ProviderCoverage(
        provider=provider,
        retrieved_at=None
        if retrieved_at is None
        else datetime.fromisoformat(retrieved_at),
        activities_retrieved_at=(
            None
            if activities_retrieved_at is None
            else datetime.fromisoformat(activities_retrieved_at)
        ),
        observations_retrieved_at=(
            None
            if observations_retrieved_at is None
            else datetime.fromisoformat(observations_retrieved_at)
        ),
        activity_count=data["activity_count"],
        observation_count=data["observation_count"],
        issue_counts={
            IssueReason(reason): count for reason, count in data["issue_counts"].items()
        },
        first_observed_on=None if first is None else date.fromisoformat(first),
        last_observed_on=None if last is None else date.fromisoformat(last),
        fetched_activity_count=data.get("fetched_activity_count"),
        fetched_observation_count=data.get("fetched_observation_count"),
    )


def _iso(value: date | datetime | None) -> str | None:
    return None if value is None else value.isoformat()
