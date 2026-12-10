"""Persistence owner for raw provider records and canonical activity and observation rows.

Every function writes through the connection of the caller's unit of work and
never commits. The caller's transaction decides whether these rows and the legacy
snapshot are kept together or rolled back together.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any, Final, NamedTuple

from backend.canonical.records import (
    UNKNOWN_CONTEXT,
    MeasurementContext,
    Observation,
    ObservationPeriod,
)
from backend.canonical.section_items import section_of
from backend.canonical.vocabulary import (
    DeviceType,
    MetricKind,
    ProjectionState,
    ProviderId,
    ProviderRecordState,
    SourceKind,
)

ATHLETE_SERIES: Final = "athlete"
_ATHLETE_SERIES_KINDS: Final = frozenset(
    {MetricKind.WEIGHT, MetricKind.EFTP, MetricKind.BODY_FAT}
)
# Metrics whose athlete-entered rows (no provider) the current-row read returns
# beside the providers' rows: the hand-entered weight (#3252) and body fat
# (#3402). Other entered metrics (the skinfolds) keep their own service.
ENTERED_METRICS: Final = frozenset({MetricKind.WEIGHT.value, MetricKind.BODY_FAT.value})
# Kinds whose athlete value collides with a wellness value only without a sport:
# the athlete's sport VO2max keeps the daily key it had before mapper version 9.
_ATHLETE_SPORTLESS_SERIES_KINDS: Final = frozenset({MetricKind.VO2MAX})
OBSERVATION_DETAILS: Final = "{}"
_ELAPSED_DURATION_KEY: Final = "elapsed_duration_s"
_MAX_HR_KEY: Final = "max_hr"
_MAX_SPEED_KEY: Final = "max_speed_mps"
_STEPS_KEY: Final = "steps"
_DEVICE_TYPE_KEY: Final = "device_type"
_TRAINING_EFFECT_LABEL_KEY: Final = "training_effect_label"
_CONTEXT_KEY: Final = "context"
_METHOD_VERSION_KEY: Final = "method_version"
_INPUT_FINGERPRINT_KEY: Final = "input_fingerprint"
_DERIVATION_KEY: Final = "derivation"
_PERIOD_KEY: Final = "period"

_OBSERVATION_COLUMNS: Final = (
    "metric",
    "value",
    "unit",
    "source_kind",
    "recorded_by",
    "provider",
    "source_record_id",
    "sport",
    "observed_on",
    "observed_at",
    "retrieved_at",
    "label",
    "mapper_version",
    "method",
    "aggregation",
    "details",
    "state",
    "owner_record_id",
)
_ACTIVE_OBSERVATION: Final = f"state = '{ProjectionState.ACTIVE.value}'"
_RETIRE_BATCH: Final = 500


class ObservationScope(NamedTuple):
    """What the latest projection of one owning raw record covers.

    ``days`` are the ISO days whose owned rows the projection speaks for;
    ``emitted`` are the natural keys it produced.
    """

    days: frozenset[str]
    emitted: frozenset[str]


class WriteOutcome(StrEnum):
    WRITTEN = "written"
    UPDATED = "updated"
    UNCHANGED = "unchanged"
    # A deleted row was left as it is; only re-projection returns this.
    PRESERVED = "preserved"


def canonical_json(value: Mapping[str, Any]) -> str:
    """Return the deterministic JSON text that is stored and hashed."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def payload_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def upsert_provider_record(
    db: Any,
    *,
    provider: str,
    record_kind: str,
    source_record_id: str,
    payload: Mapping[str, Any],
    mapper_version: int,
    fetched_at: str,
    now: str,
    observed_on: str | None = None,
    refresh_fetched_at: bool = False,
) -> WriteOutcome:
    """Store one sanitized raw record; an unchanged hash and version is not rewritten.

    ``observed_on`` is the ISO day the record belongs to, for windowed reads. With
    ``refresh_fetched_at`` a record delivered again unchanged keeps its row and
    only takes a later ``fetched_at``, so a re-projection stamps its observations
    with the retrieval time the live ingest stamped (#2782).
    """
    text = canonical_json(payload)
    digest = payload_hash(text)
    key = {
        "provider": provider,
        "record_kind": record_kind,
        "source_record_id": source_record_id,
    }
    row = {
        "payload": text,
        "payload_hash": digest,
        "fetched_at": fetched_at,
        "mapped_version": mapper_version,
        "state": ProviderRecordState.ACTIVE.value,
        "updated_at": now,
        "observed_on": observed_on,
    }
    existing = _fetch_row(
        db,
        "SELECT payload_hash, mapped_version, state, observed_on, fetched_at "
        "FROM provider_records "
        "WHERE provider = ? AND record_kind = ? AND source_record_id = ?",
        tuple(key.values()),
    )
    if existing is None:
        insert_row(db, "provider_records", {**key, **row, "created_at": now})
        return WriteOutcome.WRITTEN
    if (
        existing["payload_hash"] == digest
        and existing["mapped_version"] == mapper_version
        and existing["state"] == ProviderRecordState.ACTIVE.value
        and existing["observed_on"] == observed_on
    ):
        if refresh_fetched_at and datetime.fromisoformat(
            fetched_at
        ) > datetime.fromisoformat(existing["fetched_at"]):
            update_row(db, "provider_records", {"fetched_at": fetched_at}, key)
        return WriteOutcome.UNCHANGED
    update_row(db, "provider_records", row, key)
    return WriteOutcome.UPDATED


_OBSERVATION_READ_COLUMNS: Final = (
    "metric",
    "value",
    "unit",
    "source_kind",
    "recorded_by",
    "provider",
    "source_record_id",
    "sport",
    "observed_on",
    "observed_at",
    "retrieved_at",
    "label",
    "method",
    "aggregation",
    "details",
)


def _current_version_clause(
    versions: Mapping[str, int], oldest_versions: Mapping[str, int] | None
) -> tuple[str, list[object]]:
    """Return the parenthesised provider and version-window clause with its parameters.

    A provider's rows count from the lower of its oldest pending version and its
    current version up to the current one. Without ``oldest_versions`` the window
    is the current version alone.
    """
    lowest = oldest_versions or {}
    provider_clause = " OR ".join(
        "(provider = ? AND mapper_version BETWEEN ? AND ?)" for _ in versions
    )
    params: list[object] = []
    for provider, version in versions.items():
        params.extend((provider, min(lowest.get(provider, version), version), version))
    return f"({provider_clause})", params


def current_observation_rows(
    db: Any,
    metric: str,
    versions: Mapping[str, int],
    *,
    start: str | None = None,
    end: str | None = None,
    sport: str | None = None,
    oldest_versions: Mapping[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Return active observation rows of one metric at each provider's current mapper version.

    ``versions`` maps a provider value to its current observation mapper version;
    rows of any other version, or of no provider, are not returned, except the
    athlete-entered rows of ``ENTERED_METRICS`` (#3252, #3402). Bounds are
    inclusive ISO dates on ``observed_on``. A natural key has one row, which a
    re-projection rewrites in place, so ``oldest_versions`` also returns the rows
    that still carry a version from that provider's oldest version up to the
    current one: the newest stored version of each identity while a re-projection
    is pending. Rows below the oldest version were retired by an earlier mapper
    and stay hidden.
    """
    version_clause, version_params = _current_version_clause(versions, oldest_versions)
    params: list[object] = [metric, *version_params]
    if metric in ENTERED_METRICS:
        version_clause = f"({version_clause} OR (provider IS NULL AND source_kind = ?))"
        params.append(SourceKind.ATHLETE_ENTERED.value)
    clauses = ["metric = ?", version_clause, _ACTIVE_OBSERVATION]
    if start is not None:
        clauses.append("observed_on >= ?")
        params.append(start)
    if end is not None:
        clauses.append("observed_on <= ?")
        params.append(end)
    if sport is not None:
        clauses.append("sport = ?")
        params.append(sport)
    return _fetch_all(
        db,
        f"SELECT {', '.join(_OBSERVATION_READ_COLUMNS)} FROM observations "
        f"WHERE {' AND '.join(clauses)} ORDER BY observed_on, id",
        tuple(params),
    )


def observation_metric_windows(
    db: Any,
    versions: Mapping[str, int],
    *,
    oldest_versions: Mapping[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Return the count and newest observed day of each provider metric, without values.

    The rows are the ones ``current_observation_rows`` serves for the same
    ``versions`` and ``oldest_versions``, so the counts match what the tables serve.
    Each dict holds ``provider``, ``metric``, ``observations``, ``oldest`` and
    ``newest`` (the earliest and latest ``observed_on`` as ISO text) and no other
    column.
    """
    if not versions:
        return []
    version_clause, params = _current_version_clause(versions, oldest_versions)
    return _fetch_all(
        db,
        "SELECT provider, metric, COUNT(*) AS observations, "
        "MIN(observed_on) AS oldest, MAX(observed_on) AS newest FROM observations "
        f"WHERE {version_clause} AND {_ACTIVE_OBSERVATION} GROUP BY provider, metric",
        tuple(params),
    )


def provider_totals(db: Any, provider: str) -> dict[str, Any]:
    """Return how many observations one provider holds in the tables.

    The dict holds ``activities`` (0: the activity tables left with #4866, the
    thin ``garmin_activities`` feed counts itself), ``observations`` and the
    earliest and latest observed day as ISO text (``oldest``, ``newest``; None
    without observations).
    """
    observations = _fetch_row(
        db,
        "SELECT COUNT(*) AS count, MIN(observed_on) AS oldest, "
        "MAX(observed_on) AS newest FROM observations WHERE provider = ? "
        f"AND {_ACTIVE_OBSERVATION}",
        (provider,),
    )
    return {
        "activities": 0,
        "observations": int(observations["count"]) if observations else 0,
        "oldest": observations["oldest"] if observations else None,
        "newest": observations["newest"] if observations else None,
    }


def observation_natural_key(observation: Observation) -> str:
    """Return provider|metric|sport|series|(observed_at or observed_on).

    NULL parts are empty strings. The series part is empty except for a weight
    or eFTP that the Intervals.icu athlete profile reports (see
    ``_observation_series``), which therefore never shares a key with the
    wellness value of the same day.
    """
    provider = observation.provenance.provider
    sport = observation.sport
    when = (
        observation.observed_at.isoformat()
        if observation.observed_at is not None
        else observation.observed_on.isoformat()
    )
    return "|".join(
        (
            provider.value if provider is not None else "",
            observation.kind.value,
            sport.value if sport is not None else "",
            _observation_series(observation),
            when,
        )
    )


def _observation_series(observation: Observation) -> str:
    """Return the series part of an observation's natural key.

    ``athlete`` marks an Intervals.icu athlete-profile value and
    ``session:<id>`` a local per-session derived value (card M6); else empty.

    Weight, eFTP, body fat and the sport-less VO2max come from both records. A
    wellness row is identified by its ISO day, so such a value whose source record
    is anything else comes from the athlete record. The consumers tell the two
    apart by the same rule. Both values are kept: the current-metrics reader shows
    the wellness weight and body fat first and the athlete values as their
    fallbacks; eFTP is stored history that no view reads.
    """
    provenance = observation.provenance
    shared = observation.kind in _ATHLETE_SERIES_KINDS or (
        observation.kind in _ATHLETE_SPORTLESS_SERIES_KINDS
        and observation.sport is None
    )
    if (
        provenance.provider is ProviderId.INTERVALS
        and shared
        and provenance.source_record_id != observation.observed_on.isoformat()
    ):
        return ATHLETE_SERIES
    return ""


def rank_section(
    owner: str | None, source_record_id: str | None, ranks: object = True
) -> str | None:
    """The section a ranked observation comes from: its owner's, else its source's.

    None for an observation without ``ranks``, which has no section precedence.
    """
    if ranks is None:
        return None
    return section_of(owner) if owner else str(source_record_id).partition(":")[0]


def _rank_section(row: Mapping[str, Any]) -> str:
    return rank_section(row["owner_record_id"], row["source_record_id"]) or ""


def _outranked(
    existing: Mapping[str, Any],
    values: Mapping[str, Any],
    ranks: Mapping[str, int] | None,
) -> bool:
    """Whether the stored row of another record wins over ``values`` (#2782).

    A value of the last-ranked (fill-only) section loses to any other; then the
    later retrieval wins; then the lower rank. On the same rank the later write
    wins, so a replaced element of one section moves the row to its successor
    (several elements of one section on one key are #2844).
    """
    if ranks is None or existing["owner_record_id"] == values["owner_record_id"]:
        return False
    stored_rank, new_rank = (
        ranks.get(_rank_section(row)) for row in (existing, values)
    )
    if stored_rank is None or new_rank is None:
        return False
    fill = max(ranks.values())
    if (stored_rank == fill) != (new_rank == fill):
        return new_rank == fill
    stored, new = (
        datetime.fromisoformat(row["retrieved_at"]) if row["retrieved_at"] else None
        for row in (existing, values)
    )
    if stored is not None and new is not None and stored != new:
        return stored > new
    return stored_rank < new_rank


def upsert_observation(
    db: Any,
    observation: Observation,
    *,
    mapper_version: int,
    now: str,
    fill_only: bool = False,
    owner: str | None = None,
    derivation: Mapping[str, Any] | None = None,
    ranks: Mapping[str, int] | None = None,
) -> WriteOutcome:
    """Insert or update one observation by its natural key; the row becomes active.

    ``derivation`` is stored under the details key ``derivation`` of a locally
    derived observation (the branch and thresholds of a local method).

    ``owner`` is the source record id of the raw record whose projection emits the
    observation (see ``retire_unemitted_observations``); None keeps the stored
    owner. A ``fill_only`` observation never replaces an active row another
    source record wrote; it inserts, updates its own row, revives a retired row,
    or replaces a row left at an older mapper version, which no stored record
    re-projects any more.

    ``ranks`` (each section's rank, None for no precedence) makes one rule for a
    natural key two records of one provider share, the same in the live ingest and
    the re-projection (#2782; see ``_outranked``). A record always updates its own
    row, and a row left at an older mapper version is always replaced.
    """
    natural_key = observation_natural_key(observation)
    values = _observation_values(
        observation, mapper_version=mapper_version, owner=owner
    )
    if derivation is not None:
        values["details"] = canonical_json(
            {**json.loads(values["details"]), _DERIVATION_KEY: dict(derivation)}
        )
    existing = _fetch_row(
        db,
        "SELECT "
        + ", ".join(_OBSERVATION_COLUMNS)
        + " FROM observations WHERE natural_key = ?",
        (natural_key,),
    )
    if existing is None:
        insert_row(
            db,
            "observations",
            {
                "natural_key": natural_key,
                **{column: values[column] for column in _OBSERVATION_COLUMNS},
                "created_at": now,
                "updated_at": now,
            },
        )
        return WriteOutcome.WRITTEN
    if (
        existing["state"] == ProjectionState.ACTIVE.value
        and existing["mapper_version"] >= values["mapper_version"]
        and existing["source_record_id"] != values["source_record_id"]
        and (fill_only or _outranked(existing, values, ranks))
    ):
        return WriteOutcome.UNCHANGED
    if owner is None:
        values["owner_record_id"] = existing["owner_record_id"]
    if all(existing[column] == values[column] for column in _OBSERVATION_COLUMNS):
        return WriteOutcome.UNCHANGED
    update_row(
        db,
        "observations",
        {
            **{column: values[column] for column in _OBSERVATION_COLUMNS},
            "updated_at": now,
        },
        {"natural_key": natural_key},
    )
    return WriteOutcome.UPDATED


def retire_unemitted_observations(
    db: Any,
    *,
    provider: str,
    scopes: Mapping[str, ObservationScope],
    now: str,
) -> int:
    """Retire the active observations each owner holds on its days but no longer emits.

    ``scopes`` maps the source record id of an owning raw record to what its
    latest projection covers. Rows of other days or other owners are untouched.
    The rows stay in the table, so history, backups and a later projection that
    emits them again (which makes them active) still see them. Returns how many
    rows were retired.
    """
    owners = sorted(scopes)
    stale: list[str] = []
    for start in range(0, len(owners), _RETIRE_BATCH):
        batch = owners[start : start + _RETIRE_BATCH]
        rows = _fetch_all(
            db,
            "SELECT natural_key, owner_record_id, observed_on FROM observations "
            f"WHERE provider = ? AND {_ACTIVE_OBSERVATION} "
            f"AND owner_record_id IN ({', '.join('?' * len(batch))})",
            (provider, *batch),
        )
        for row in rows:
            scope = scopes[str(row["owner_record_id"])]
            if (
                row["observed_on"] in scope.days
                and row["natural_key"] not in scope.emitted
            ):
                stale.append(str(row["natural_key"]))
    for start in range(0, len(stale), _RETIRE_BATCH):
        keys = stale[start : start + _RETIRE_BATCH]
        db.execute(
            "UPDATE observations SET state = ?, updated_at = ? "
            f"WHERE natural_key IN ({', '.join('?' * len(keys))})",
            (ProjectionState.RETIRED.value, now, *keys),
        )
    return len(stale)


def insert_row(db: Any, table: str, row: Mapping[str, object]) -> None:
    """Insert one full row; the mapping's keys are the column names.

    Table and column names are written into the statement: pass only the
    stores' own trusted identifiers, never keys taken from a payload.
    """
    values = tuple(row.values())
    db.execute(
        f"INSERT INTO {table} ({', '.join(row)}) VALUES ({_placeholders(values)})",
        values,
    )


def update_row(
    db: Any, table: str, row: Mapping[str, object], key: Mapping[str, object]
) -> None:
    """Overwrite ``row``'s columns of the row that matches every ``key`` column.

    Names are trusted identifiers, as for ``insert_row``.
    """
    db.execute(
        f"UPDATE {table} SET {', '.join(f'{column} = ?' for column in row)} "
        f"WHERE {' AND '.join(f'{column} = ?' for column in key)}",
        (*row.values(), *key.values()),
    )


def _known(value: StrEnum, unknown: StrEnum) -> str | None:
    return None if value is unknown else value.value


def activity_elapsed_duration(details: object) -> float | None:
    """Return the elapsed duration stored in an activity's details, if any."""
    return _activity_detail_number(details, _ELAPSED_DURATION_KEY)


def activity_max_hr(details: object) -> float | None:
    """Return the maximum heart rate stored in an activity's details, if any."""
    return _activity_detail_number(details, _MAX_HR_KEY)


def activity_max_speed(details: object) -> float | None:
    """Return the maximum speed in metres per second stored in the details, if any."""
    return _activity_detail_number(details, _MAX_SPEED_KEY)


def activity_steps(details: object) -> float | None:
    """Return the step count stored in an activity's details, if any."""
    return _activity_detail_number(details, _STEPS_KEY)


def activity_device_type(details: object) -> DeviceType | None:
    """Return the recording device type stored in an activity's details, if any.

    A missing, non-text or unknown value is None; it never raises.
    """
    value = _activity_detail_value(details, _DEVICE_TYPE_KEY)
    if not isinstance(value, str):
        return None
    try:
        return DeviceType(value)
    except ValueError:
        return None


def measurement_context(details: object) -> MeasurementContext:
    """Return the measurement context stored in activity or observation details.

    A missing or invalid stored context is unknown; it never raises.
    """
    value = _activity_detail_value(details, _CONTEXT_KEY)
    if value is None:
        return UNKNOWN_CONTEXT
    try:
        return MeasurementContext.from_details(value)
    except TypeError, ValueError:
        return UNKNOWN_CONTEXT


class ObservationDerivation(NamedTuple):
    method_version: int | None
    input_fingerprint: str | None
    period: ObservationPeriod | None


def observation_derivation(details: object) -> ObservationDerivation:
    """Return the method version, input fingerprint and period stored in details.

    Missing values are None. A stored value of the wrong type raises ValueError,
    because only validated observations are written.
    """
    version = _activity_detail_value(details, _METHOD_VERSION_KEY)
    fingerprint = _activity_detail_value(details, _INPUT_FINGERPRINT_KEY)
    period = _activity_detail_value(details, _PERIOD_KEY)
    if version is not None and (
        isinstance(version, bool) or not isinstance(version, int)
    ):
        raise ValueError("stored method_version must be an integer")
    if fingerprint is not None and not isinstance(fingerprint, str):
        raise ValueError("stored input_fingerprint must be text")
    if period is None:
        return ObservationDerivation(version, fingerprint, None)
    if not isinstance(period, dict) or set(period) != {"start", "end"}:
        raise ValueError("stored period must have a start and an end")
    return ObservationDerivation(
        version,
        fingerprint,
        ObservationPeriod(
            start=datetime.fromisoformat(str(period["start"])),
            end=datetime.fromisoformat(str(period["end"])),
        ),
    )


def _activity_detail_number(details: object, key: str) -> float | None:
    value = _activity_detail_value(details, key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _activity_detail_value(details: object, key: str) -> object:
    return activity_details_object(details).get(key)


def activity_details_object(details: object) -> dict[str, Any]:
    """The stored details as an object; an already parsed object is returned as is.

    A reader that needs several values of one row parses its details once and
    passes the object to the helpers above (#3017).
    """
    if isinstance(details, dict):
        return details
    if not isinstance(details, str):
        return {}
    try:
        loaded = json.loads(details)
    except ValueError, RecursionError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _observation_values(
    observation: Observation, *, mapper_version: int, owner: str | None = None
) -> dict[str, Any]:
    provenance = observation.provenance
    return {
        "metric": observation.kind.value,
        "value": observation.value.value,
        "unit": observation.value.unit,
        "source_kind": provenance.source_kind.value,
        "recorded_by": provenance.recorded_by.value,
        "provider": provenance.provider.value
        if provenance.provider is not None
        else None,
        "source_record_id": provenance.source_record_id,
        "sport": observation.sport.value if observation.sport is not None else None,
        "observed_on": observation.observed_on.isoformat(),
        "observed_at": (
            observation.observed_at.isoformat()
            if observation.observed_at is not None
            else None
        ),
        "retrieved_at": (
            provenance.retrieved_at.isoformat()
            if provenance.retrieved_at is not None
            else None
        ),
        "label": provenance.label,
        "mapper_version": mapper_version,
        "method": observation.method,
        "aggregation": (
            observation.aggregation.value
            if observation.aggregation is not None
            else None
        ),
        "details": _observation_details(observation),
        "state": ProjectionState.ACTIVE.value,
        "owner_record_id": owner,
    }


def _observation_details(observation: Observation) -> str:
    # Metadata without a column of its own. A row without any keeps "{}", so
    # stored rows written before schema version 15 compare unchanged.
    period = observation.period
    details = {
        key: value
        for key, value in (
            (_CONTEXT_KEY, observation.provenance.context.as_details() or None),
            (_METHOD_VERSION_KEY, observation.method_version),
            (_INPUT_FINGERPRINT_KEY, observation.input_fingerprint),
            (
                _PERIOD_KEY,
                None
                if period is None
                else {"start": period.start.isoformat(), "end": period.end.isoformat()},
            ),
        )
        if value is not None
    }
    return canonical_json(details) if details else OBSERVATION_DETAILS


def _fetch_row(db: Any, sql: str, params: tuple[object, ...]) -> dict[str, Any] | None:
    """Return the first row as a dict whatever row factory the connection uses."""
    cursor = db.execute(sql, params)
    row = cursor.fetchone()
    if row is None:
        return None
    if isinstance(row, Mapping):
        return dict(row)
    names = [column[0] for column in cursor.description]
    return dict(zip(names, row, strict=True))


def _fetch_all(db: Any, sql: str, params: tuple[object, ...]) -> list[dict[str, Any]]:
    """Return every row as a dict whatever row factory the connection uses."""
    cursor = db.execute(sql, params)
    rows = cursor.fetchall()
    if not rows:
        return []
    if isinstance(rows[0], Mapping):
        return [dict(row) for row in rows]
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in rows]


def _placeholders(values: Sequence[object]) -> str:
    return ", ".join("?" * len(values))
