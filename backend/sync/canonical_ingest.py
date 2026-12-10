"""Provider-neutral use case that writes one fetched payload into the canonical tables.

The functions run inside the caller's unit of work, so the rows written here and
the legacy snapshot write commit or roll back together. They return counters
only and never commit or log provider content.

Garmin activities go to the thin ``garmin_activities`` feed (#4866), one row per
listed activity; a complete read of a window removes the rows of that window
the list no longer returns.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from typing import Any

from backend.canonical.vocabulary import ProviderId
from backend.db import canonical_store, garmin_activity_store
from backend.db.canonical_store import ObservationScope, WriteOutcome
from backend.observability import sanitized_provider_payload
from backend.providers.canonical_plans import (
    IngestPlan,
    garmin_ingest_plan,
    garmin_payload_retrieved_at,
)


@dataclass(slots=True)
class CanonicalIngestCounters:
    """How many canonical rows one ingest wrote, kept, or skipped."""

    written: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped_invalid: int = 0
    deleted: int = 0
    retired: int = 0

    def count(self, outcome: WriteOutcome) -> None:
        if outcome is WriteOutcome.WRITTEN:
            self.written += 1
        elif outcome is WriteOutcome.UPDATED:
            self.updated += 1
        else:
            self.unchanged += 1

    def as_dict(self) -> dict[str, int]:
        return {
            "written": self.written,
            "updated": self.updated,
            "unchanged": self.unchanged,
            "skipped_invalid": self.skipped_invalid,
            "deleted": self.deleted,
            "retired": self.retired,
        }


def ingest_garmin_payload(
    db: Any,
    payload: Mapping[str, Any],
    *,
    zone: tzinfo,
    activity_window: tuple[date, date] | None = None,
) -> CanonicalIngestCounters:
    """Write one stored Garmin payload.

    Rows keep the fetch time of their own section; the latest fetch time of the
    payload is the write time. A payload without any fetch time writes nothing.
    ``activity_window`` is the local day range the payload's activity list read
    completely: its stored activities the list no longer holds are deleted.
    """
    retrieved_at = garmin_payload_retrieved_at(payload, zone=zone)
    if retrieved_at is None:
        return CanonicalIngestCounters()
    plan = garmin_ingest_plan(payload, zone=zone)
    counters = ingest_plan(db, plan, retrieved_at=retrieved_at)
    stamp = retrieved_at.isoformat()
    for item in plan.activities:
        row = garmin_activity_store.activity_row(item.record, zone)
        fetched = _fetched_at(item.retrieved_at, stamp)
        if garmin_activity_store.upsert(db, row, fetched_at=fetched):
            counters.written += 1
        else:
            counters.unchanged += 1
    if activity_window is not None and plan.activity_ids_complete:
        counters.deleted += garmin_activity_store.delete_missing(
            db, *activity_window, plan.present_activity_ids
        )
    return counters


def ingest_plan(
    db: Any,
    plan: IngestPlan,
    *,
    retrieved_at: datetime,
) -> CanonicalIngestCounters:
    """Write raw records and observations.

    An observation owned by one of the plan's ``observation_owners`` that the plan
    no longer emits is retired. A raw record the plan does not carry keeps its
    rows, so a payload without a section (a failed or skipped fetch) never
    retires that section's rows. The plan's activities are written by
    ``ingest_garmin_payload``.
    """
    stamp = retrieved_at.isoformat()
    provider = plan.provider.value
    counters = CanonicalIngestCounters(skipped_invalid=plan.skipped_invalid)
    for raw in plan.raw_records:
        canonical_store.upsert_provider_record(
            db,
            provider=provider,
            record_kind=raw.record_kind,
            source_record_id=raw.source_record_id,
            payload=sanitized_provider_payload(raw.payload),
            mapper_version=raw.mapper_version,
            fetched_at=_fetched_at(raw.retrieved_at, stamp),
            now=stamp,
            observed_on=raw.observed_on,
            # Garmin re-projects with the latest delivery time (#2782).
            refresh_fetched_at=plan.provider is ProviderId.GARMIN,
        )
    # First retire what an owner no longer emits, then write: a value that
    # another record still emits (a fill-only history, a key collision) is then
    # written again instead of staying behind as the cleared value.
    counters.retired += canonical_store.retire_unemitted_observations(
        db,
        provider=provider,
        scopes=observation_scopes(plan),
        now=stamp,
    )
    # Natural-key collisions inside one payload: the first wins, later ones are
    # skipped. Two ranked Garmin sections are left to the store, which decides
    # them by the one rule the re-projection follows (#2782).
    seen_keys: set[tuple[str, str | None]] = set()
    for item in plan.observations:
        slot = (
            canonical_store.observation_natural_key(item.observation),
            canonical_store.rank_section(
                item.owner, item.observation.provenance.source_record_id, item.ranks
            ),
        )
        if slot in seen_keys:
            counters.skipped_invalid += 1
            continue
        seen_keys.add(slot)
        counters.count(
            canonical_store.upsert_observation(
                db,
                item.observation,
                mapper_version=item.mapper_version,
                now=stamp,
                fill_only=item.fill_only,
                owner=item.owner,
                ranks=item.ranks,
            )
        )
    return counters


def observation_scopes(plan: IngestPlan) -> dict[str, ObservationScope]:
    """Return what each owning raw record of the plan covers, for retirement.

    Only raw records the plan carries count. An owner covers its own day and every
    day it still emits, and keeps the natural keys it emits.
    """
    raw_ids = {raw.source_record_id for raw in plan.raw_records}
    days: dict[str, set[str]] = {}
    emitted: dict[str, set[str]] = {}
    for owner, day in plan.observation_owners.items():
        if owner in raw_ids:
            days[owner] = {day}
            emitted[owner] = set()
    for item in plan.observations:
        if item.owner in days:
            days[item.owner].add(item.observation.observed_on.isoformat())
            emitted[item.owner].add(
                canonical_store.observation_natural_key(item.observation)
            )
    return {
        owner: ObservationScope(frozenset(days[owner]), frozenset(emitted[owner]))
        for owner in days
    }


def _fetched_at(row_time: datetime | None, stamp: str) -> str:
    """Return a row's own fetch time, or the ingest stamp when it has none."""
    return stamp if row_time is None else row_time.isoformat()
