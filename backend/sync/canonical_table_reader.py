"""Canonical observation reader over the tables, without any provider client or sync.

Reads the stored rows only, so the last stored data stays readable with no provider
configured and no sync performed. Served observations are the rows whose
``mapper_version`` equals the current version of their provider. Observations
have no state column, so a row that an upgraded mapper no longer emits is
recognised by its old version and is not served.

Results use inclusive bounds and the canonical total order
(``backend.canonical.ordering``). The activity, sleep, zone and gear tables left
with the training (#4866); the energy model reads the thin Garmin activity feed
(``backend.db.garmin_activity_store``).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from backend.canonical.ordering import observation_order
from backend.canonical.records import (
    FORM_METHOD,
    FORM_METHOD_VERSION,
    MetricValue,
    Observation,
    Provenance,
    fingerprint_inputs,
)
from backend.canonical.vocabulary import (
    MetricKind,
    ObservationAggregation,
    ProviderId,
    RecordingOrigin,
    SourceKind,
    Sport,
)
from backend.db import canonical_store
from backend.providers.canonical_plans import current_observation_mapper_versions
from backend.runtime.ports import ObservationReader


class CanonicalTableReader(ObservationReader):
    """Serves canonical observations from the tables."""

    def observations(
        self,
        db: Any,
        kind: MetricKind,
        *,
        start: date | None = None,
        end: date | None = None,
        sport: Sport | None = None,
    ) -> tuple[Observation, ...]:
        rows = canonical_store.current_observation_rows(
            db,
            kind.value,
            current_observation_mapper_versions(),
            start=_iso(start),
            end=_iso(end),
            sport=None if sport is None else sport.value,
        )
        return tuple(sorted((_observation(row) for row in rows), key=observation_order))


def _iso(day: date | None) -> str | None:
    return None if day is None else day.isoformat()


def _optional_datetime(text: object) -> datetime | None:
    return None if text is None else datetime.fromisoformat(str(text))


def _observation(row: Mapping[str, Any]) -> Observation:
    provider = row["provider"]
    kind = MetricKind(row["metric"])
    source_kind = SourceKind(row["source_kind"])
    derivation = canonical_store.observation_derivation(row["details"])
    method = row["method"]
    method_version = derivation.method_version
    input_fingerprint = derivation.input_fingerprint
    if source_kind is SourceKind.DERIVED and method is None and kind is MetricKind.FORM:
        # A derived FORM stored before schema version 15 has no metadata. It was
        # CTL minus ATL; its fingerprint is fixed by the row, as its inputs are
        # not stored with it. Re-projection replaces it with the full metadata.
        method, method_version = FORM_METHOD, FORM_METHOD_VERSION
        input_fingerprint = fingerprint_inputs(
            {
                "unversioned_row": provider,
                "source_record_id": row["source_record_id"],
                "observed_on": str(row["observed_on"]),
                "value": row["value"],
            }
        )
    aggregation = row["aggregation"]
    return Observation(
        kind=kind,
        value=MetricValue(value=row["value"], unit=row["unit"]),
        observed_on=date.fromisoformat(str(row["observed_on"])),
        observed_at=_optional_datetime(row["observed_at"]),
        provenance=Provenance(
            provider=None if provider is None else ProviderId(provider),
            source_kind=source_kind,
            source_record_id=row["source_record_id"],
            recorded_by=RecordingOrigin(row["recorded_by"]),
            retrieved_at=_optional_datetime(row["retrieved_at"]),
            label=row["label"],
            context=canonical_store.measurement_context(row["details"]),
        ),
        sport=None if row["sport"] is None else Sport(row["sport"]),
        method=method,
        aggregation=(
            None if aggregation is None else ObservationAggregation(aggregation)
        ),
        method_version=method_version,
        input_fingerprint=input_fingerprint,
        period=derivation.period,
    )
