"""Pure plans that turn stored provider payloads into canonical ingest rows.

The plans call the provider mappers and never write. A row that maps to no
record is skipped and counted, so one malformed row never blocks the rest of a
payload. Raw records keep the provider rows as fetched; the sync layer sanitizes
them before they are stored. Activities are mapped from the full raw rows, not
from the compact read model.

A Garmin payload keeps sections from earlier reads when a refresh fails or skips
them. Each Garmin section is therefore stamped with the time it was fetched, not
with the payload's latest sync time.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from typing import Any, Final

from backend.canonical.garmin_payload import ITEM_SECTIONS as GARMIN_ITEM_SECTIONS
from backend.canonical.local_time import (
    local_date,
    parse_provider_datetime,
    wall_time,
)
from backend.canonical.mapping import MappingResult
from backend.canonical.records import ActivityRecord, Observation
from backend.canonical.section_items import (
    SectionItem,
    record_id,
    split_section,
    wrapped,
)
from backend.canonical.vocabulary import ProviderId
from backend.providers.garmin_activity_mapping import (
    MAPPER_VERSION as GARMIN_ACTIVITY_VERSION,
)
from backend.providers.garmin_activity_mapping import (
    map_garmin_activities,
)
from backend.providers.garmin_health_mapping import (
    GARMIN_HEALTH_SECTION_NAMES,
    map_garmin_health,
)
from backend.providers.garmin_health_mapping import (
    MAPPER_VERSION as GARMIN_HEALTH_VERSION,
)
from backend.providers.garmin_weight_walk import WEIGHT_SECTIONS

ACTIVITY_RECORD_KIND: Final = "activity"
HEALTH_RECORD_KIND: Final = "health"

MAX_RECORD_ID_LENGTH: Final = 256
GARMIN_ACTIVITY_ID_KEY: Final = "activityId"

GARMIN_SYNCED_AT_KEY: Final = "synced_at"
GARMIN_FRESHNESS_KEY: Final = "source_freshness"
GARMIN_FETCHED_AT_KEY: Final = "fetched_at"
GARMIN_ACTIVITIES_SECTION: Final = "activities"
GARMIN_WEIGHT_SECTION: Final = "weight"
# The rank of each Garmin health section on a natural key two sections share,
# in ``GARMIN_HEALTH_SECTION_NAMES`` order (the order the live ingest keeps inside
# one payload); the weight aliases share the weight section's rank.
GARMIN_SECTION_RANKS: Final[Mapping[str, int]] = {
    alias: rank
    for rank, name in enumerate(GARMIN_HEALTH_SECTION_NAMES)
    for alias in (WEIGHT_SECTIONS if name == GARMIN_WEIGHT_SECTION else (name,))
}


@dataclass(frozen=True, slots=True)
class RawRecord:
    """One provider row or health section, unsanitized, ready for storage."""

    record_kind: str
    source_record_id: str
    payload: Mapping[str, Any]
    mapper_version: int
    # When the row was fetched; None means the ingest's own retrieval time.
    retrieved_at: datetime | None = None
    # ISO day the row belongs to, for windowed reads; None when it has no day.
    observed_on: str | None = None


@dataclass(frozen=True, slots=True)
class ActivityItem:
    """A mapped activity with the local date it was lived on and its mapper version."""

    record: ActivityRecord
    local_date: date
    mapper_version: int
    # When the row was fetched; None means the ingest's own retrieval time.
    retrieved_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ObservationItem:
    observation: Observation
    mapper_version: int
    # A fill-only value never replaces a stored value of another source record:
    # the accumulated Garmin performance history yields to dedicated sections.
    fill_only: bool = False
    # Source record id of the raw record whose projection emits the observation,
    # or None when that is not known exactly; an unowned row is never retired.
    owner: str | None = None
    # The rank of each section of the provider on a shared natural key
    # (``GARMIN_SECTION_RANKS``); None leaves the key's precedence to the writer.
    ranks: Mapping[str, int] | None = None


@dataclass(frozen=True, slots=True)
class IngestPlan:
    """Everything one fetched payload contributes to the canonical tables.

    ``observation_owners`` map each raw record whose observations the plan maps
    completely to the ISO day it describes: a wellness day, a dated element's
    day, or else the local day of its fetch, which dateless snapshot records
    (athlete, profile, a whole Garmin section) date their values with. A stored
    observation the record owns on that day, or on a day the record still
    emits, is retired when the plan no longer emits it; values of other days
    are history and stay. A raw record the plan does not carry, such as a section
    that failed to load, retires nothing.
    """

    provider: ProviderId
    raw_records: tuple[RawRecord, ...] = ()
    activities: tuple[ActivityItem, ...] = ()
    observations: tuple[ObservationItem, ...] = ()
    present_activity_ids: frozenset[str] = field(default_factory=frozenset)
    skipped_invalid: int = 0
    observation_owners: Mapping[str, str] = field(default_factory=dict)
    # The plan read an activity list in which every row carried a usable id, so
    # ``present_activity_ids`` names every activity the provider returned and a
    # deletion window may be applied.
    activity_ids_complete: bool = False


def garmin_section_retrieved_at(
    payload: Mapping[str, Any], section: str, *, zone: tzinfo
) -> datetime | None:
    """Return when one Garmin section was fetched, or None when that is unknown.

    The section's own source-freshness time wins over the payload's sync time,
    so a section retained from an earlier read keeps that read's time.
    """
    freshness = _mapping(_mapping(payload.get(GARMIN_FRESHNESS_KEY)).get(section))
    section_time = parse_provider_datetime(
        freshness.get(GARMIN_FETCHED_AT_KEY), zone
    ) or parse_provider_datetime(payload.get(GARMIN_SYNCED_AT_KEY), zone)
    return section_time


def garmin_payload_retrieved_at(payload: object, *, zone: tzinfo) -> datetime | None:
    """Return the latest time any part of a stored Garmin payload was fetched."""
    if not isinstance(payload, Mapping):
        return None
    sections = (GARMIN_ACTIVITIES_SECTION, *GARMIN_HEALTH_SECTION_NAMES)
    times = [
        time
        for time in (
            parse_provider_datetime(payload.get(GARMIN_SYNCED_AT_KEY), zone),
            *(
                garmin_section_retrieved_at(payload, section, zone=zone)
                for section in sections
            ),
        )
        if time is not None
    ]
    return max(times, default=None)


# The stored elements of a Garmin section on one day: (section, day) -> elements.
type DayItemsLookup = Callable[[str, str], Sequence[SectionItem]]


def garmin_ingest_plan(payload: object, *, zone: tzinfo) -> IngestPlan:
    """Plan the canonical rows of one stored Garmin payload.

    Every section is mapped with its own fetch time. A section whose fetch time
    is unknown is left out.
    """
    if not isinstance(payload, Mapping):
        return IngestPlan(provider=ProviderId.GARMIN)
    activity_rows: list[ActivityItem] = []
    raw_records: list[RawRecord] = []
    skipped = 0
    present: set[str] = set()
    activities_at = garmin_section_retrieved_at(
        payload, GARMIN_ACTIVITIES_SECTION, zone=zone
    )
    if activities_at is not None:
        # The activities go to the thin feed only (#4866): no raw record.
        activity_rows, _, skipped, present = _activity_batch(
            payload.get(GARMIN_ACTIVITIES_SECTION),
            id_key=GARMIN_ACTIVITY_ID_KEY,
            mapper=lambda rows: map_garmin_activities(
                rows, zone=zone, retrieved_at=activities_at
            ),
            mapper_version=GARMIN_ACTIVITY_VERSION,
            zone=zone,
            retrieved_at=activities_at,
        )
    raw_records.extend(_garmin_section_records(payload, zone=zone))
    observations: list[ObservationItem] = []
    raw_ids = {raw.source_record_id for raw in raw_records}
    owners: dict[str, str] = {}
    for name in GARMIN_HEALTH_SECTION_NAMES:
        section_at = garmin_section_retrieved_at(payload, name, zone=zone)
        if section_at is None:
            continue
        for section in WEIGHT_SECTIONS if name == GARMIN_WEIGHT_SECTION else (name,):
            observations.extend(
                _garmin_section_observations(
                    section,
                    payload.get(section),
                    zone=zone,
                    retrieved_at=section_at,
                    raw_ids=raw_ids,
                    owners=owners,
                )
            )
    return IngestPlan(
        provider=ProviderId.GARMIN,
        raw_records=tuple(raw_records),
        activities=tuple(activity_rows),
        observations=tuple(observations),
        present_activity_ids=frozenset(present),
        activity_ids_complete=activities_at is not None
        and _ids_complete(
            payload.get(GARMIN_ACTIVITIES_SECTION), GARMIN_ACTIVITY_ID_KEY
        ),
        skipped_invalid=skipped,
        observation_owners=owners,
    )


def _garmin_section_observations(
    section: str,
    value: object,
    *,
    zone: tzinfo,
    retrieved_at: Any,
    raw_ids: Collection[str],
    owners: dict[str, str],
) -> Iterator[ObservationItem]:
    """Map each stored element as stored, so re-projection rebuilds the same rows.

    An element stored as a raw record of the plan owns its observations and is
    added to ``owners`` with its day; the observations of any other element have
    no owner.
    """
    for item in split_section(value):
        element_id = record_id(section, item.key)
        owner = element_id if element_id in raw_ids else None
        if owner is not None:
            owners[owner] = _element_day(item.observed_on, retrieved_at, zone)
        if item.value is None:
            continue
        health = map_garmin_health(
            wrapped(section, item), zone=zone, retrieved_at=retrieved_at
        )
        for observation in health.records:
            yield ObservationItem(
                observation,
                GARMIN_HEALTH_VERSION,
                owner=owner,
                ranks=GARMIN_SECTION_RANKS,
            )


def _element_day(observed_on: str | None, fetched: datetime, zone: tzinfo) -> str:
    """Return an element's own day, or the local fetch day its values fall back to."""
    return observed_on or local_date(fetched, zone).isoformat()


def _garmin_section_records(
    payload: Mapping[str, Any], *, zone: tzinfo
) -> Iterator[RawRecord]:
    """Yield one raw record per element of each Garmin section the payload carries.

    The stored object is the exact mapper input of that element, so re-projection
    rebuilds its rows. A section without a fetch time is left out.
    """
    for section in sorted(GARMIN_ITEM_SECTIONS):
        value = payload.get(section)
        if value is None:
            continue
        # The weight aliases are one fetch and share the weight section's time.
        stamp_section = GARMIN_WEIGHT_SECTION if section in WEIGHT_SECTIONS else section
        section_at = garmin_section_retrieved_at(payload, stamp_section, zone=zone)
        if section_at is None:
            continue
        for item in split_section(value):
            yield RawRecord(
                HEALTH_RECORD_KIND,
                record_id(section, item.key),
                wrapped(section, item),
                GARMIN_HEALTH_VERSION,
                retrieved_at=section_at,
                observed_on=item.observed_on,
            )


_MAPPER_VERSIONS: Final[dict[tuple[str, str], int]] = {
    (ProviderId.GARMIN.value, ACTIVITY_RECORD_KIND): GARMIN_ACTIVITY_VERSION,
    (ProviderId.GARMIN.value, HEALTH_RECORD_KIND): GARMIN_HEALTH_VERSION,
}


def current_mapper_versions() -> dict[str, int]:
    """Return every current mapper version, keyed by ``provider.record_kind``."""
    return {
        f"{provider}.{kind}": version
        for (provider, kind), version in sorted(_MAPPER_VERSIONS.items())
    }


_OBSERVATION_RECORD_KINDS: Final = frozenset({HEALTH_RECORD_KIND})


def current_observation_mapper_versions() -> dict[str, int]:
    """Return the current mapper version of each provider's observations, by provider.

    Observations carry no state column, so a table row is current only when its
    ``mapper_version`` equals the version returned here for its provider.
    """
    return observation_mapper_versions(current_mapper_versions())


def observation_mapper_versions(versions: Mapping[str, Any]) -> dict[str, int]:
    """Return the observation mapper version of each provider in ``versions``.

    ``versions`` is keyed by ``provider.record_kind`` as ``current_mapper_versions``
    returns it; keys of other record kinds and non-integer values are ignored.
    """
    result: dict[str, int] = {}
    for key, version in sorted(versions.items()):
        provider, _, kind = key.partition(".")
        if (
            kind in _OBSERVATION_RECORD_KINDS
            and isinstance(version, int)
            and not isinstance(version, bool)
        ):
            result[provider] = version
    return result


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _activity_batch(
    rows: object,
    *,
    id_key: str,
    mapper: Callable[[list[Any]], MappingResult[ActivityRecord]],
    mapper_version: int,
    zone: tzinfo,
    retrieved_at: datetime | None = None,
    stored: Callable[[Any], Any] | None = None,
) -> tuple[list[ActivityItem], list[RawRecord], int, set[str]]:
    """Map activity rows one by one so each invalid row is counted on its own.

    Every row with a usable identifier is reported as present, even when it does
    not map, so a full-window deletion never removes a record that the provider
    still returned. ``stored`` turns a row into the payload kept in the raw record;
    the mapping itself always reads the unchanged row.
    """
    if not isinstance(rows, list):
        return [], [], 0, set()
    items: list[ActivityItem] = []
    raw_records: list[RawRecord] = []
    present: set[str] = set()
    skipped = 0
    for row in rows:
        row_id = _row_id(row, id_key)
        if row_id is not None:
            present.add(row_id)
        mapped = mapper([row]).records
        source_id = mapped[0].provenance.source_record_id if mapped else None
        if not mapped or source_id is None:
            skipped += 1
            continue
        record = mapped[0]
        present.add(source_id)
        # The day the activity was lived: its own offset, else the athlete zone.
        day = wall_time(record.started_at, zone, record.local_offset_minutes).date()
        raw_records.append(
            RawRecord(
                ACTIVITY_RECORD_KIND,
                source_id,
                row if stored is None else stored(row),
                mapper_version,
                retrieved_at=retrieved_at,
                observed_on=day.isoformat(),
            )
        )
        items.append(
            ActivityItem(
                record=record,
                local_date=day,
                mapper_version=mapper_version,
                retrieved_at=retrieved_at,
            )
        )
    return items, raw_records, skipped, present


def _ids_complete(rows: object, key: str) -> bool:
    """Return whether ``rows`` is a list in which every row has a usable id."""
    return isinstance(rows, list) and all(_row_id(row, key) is not None for row in rows)


def _row_id(row: object, key: str) -> str | None:
    """Return a usable provider identifier from a row, or None when it has none."""
    if not isinstance(row, Mapping):
        return None
    value = row.get(key)
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        value = str(value)
    if not isinstance(value, str) or not value.strip():
        return None
    if len(value) > MAX_RECORD_ID_LENGTH:
        return None
    return value
