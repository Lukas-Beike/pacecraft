"""Local zone configuration: read, confirmed edits, receipts and undo.

The athlete's local zones and thresholds are canonical zone configurations
without a provider. They win over provider zones wherever zones are chosen
(``backend.activities.zone_settings``); provider configurations stay readable as
alternatives and a provider refresh never touches local rows. Each save or removal
records a change-history row whose undo restores the previous local state.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping
from datetime import date
from typing import Any, Final, Protocol

from backend import change_history
from backend.canonical.domain_records import ZoneConfiguration
from backend.canonical.records import Provenance
from backend.canonical.vocabulary import (
    Environment,
    RecordingOrigin,
    SourceKind,
    Sport,
    ZoneConfigurationMetric,
    ZonePercentBasis,
)
from backend.db import canonical_domain_store
from backend.errors import AppError

ENTITY_TYPE: Final = "zone_configuration"
LOCAL_LABEL: Final = "Lokal"
MIN_ZONES: Final = 3
MAX_ZONES: Final = 7
# Sports whose planned workouts carry zone targets.
EDITABLE_SPORTS: Final = (Sport.RIDE, Sport.RUN, Sport.SWIM)
_INVALID = "Die Zonen sind ungültig: {}."
# A save of a consented export field: the zone owner's export sends it (#4524).
EXPORT_NOTE: Final = "wird an Intervals.icu übertragen"
# The athlete reads the field, never its key (#3933).
_FIELD_LABELS: Final = {
    "limits": "Obergrenzen",
    "percent_limits": "Prozentgrenzen",
    "threshold": "Schwelle",
    "maximum": "Maximum",
    "valid_from": "Gültig ab",
    "sport": "Sportart",
    "environment": "Umgebung",
    "metric": "Messgröße",
    "limits oder percent_limits": "Obergrenzen oder Prozentgrenzen",
}


def _invalid(reason: Any) -> str:
    return _INVALID.format(_FIELD_LABELS.get(reason, reason))


# Metrics whose zones are placed relative to the threshold, so it must be given.
_THRESHOLD_REQUIRED: Final = {
    ZoneConfigurationMetric.HEART_RATE: "LSHF fehlt",
    ZoneConfigurationMetric.POWER: "FTP fehlt",
}


class ZoneConfigurationReader(Protocol):
    def zone_configurations(self, db: Any) -> tuple[ZoneConfiguration, ...]: ...


def _local_provenance() -> Provenance:
    return Provenance(
        provider=None,
        source_kind=SourceKind.ATHLETE_ENTERED,
        source_record_id=None,
        recorded_by=RecordingOrigin.MANUAL,
        retrieved_at=None,
        label=LOCAL_LABEL,
    )


def _limits(value: Any) -> list[float] | None:
    return None if value is None else [float(item) for item in value]


def public_configuration(configuration: ZoneConfiguration) -> dict[str, Any]:
    """The JSON view of one configuration with its source and key."""
    provider = configuration.provenance.provider
    return {
        "key": canonical_domain_store.zone_configuration_key(configuration),
        "source": "local" if provider is None else provider.value,
        "label": configuration.provenance.label,
        "sport": None if configuration.sport is None else configuration.sport.value,
        "metric": configuration.metric.value,
        "environment": None
        if configuration.environment is None
        else configuration.environment.value,
        "valid_from": None
        if configuration.valid_from is None
        else configuration.valid_from.isoformat(),
        "valid_until": None
        if configuration.valid_until is None
        else configuration.valid_until.isoformat(),
        "threshold": configuration.threshold,
        "maximum": configuration.maximum,
        "limits": _limits(configuration.limits),
        "percent_limits": _limits(configuration.percent_limits),
        "percent_basis": None
        if configuration.percent_basis is None
        else configuration.percent_basis.value,
        "threshold_origin": configuration.threshold_origin,
    }


def _audit_value(configuration: ZoneConfiguration | None) -> dict[str, Any] | None:
    if configuration is None:
        return None
    # Only a marked configuration carries the Garmin limits mark (#4135) or an
    # estimate (#4524), so every other audit value keeps its recorded hash.
    estimate = configuration.threshold_estimate
    view = {
        **public_configuration(configuration),
        "garmin_limits": True,
        "threshold_estimate": None if estimate is None else dict(estimate),
    }
    return {
        field: view[field]
        for field in change_history.ZONE_CONFIGURATION_FIELDS
        if (field != "garmin_limits" or configuration.garmin_limits)
        and (field != "threshold_estimate" or estimate is not None)
    }


def _enum(enum: Any, value: Any, field: str) -> Any:
    try:
        return enum(value)
    except ValueError as exc:
        raise AppError(400, _invalid(field)) from exc


def _optional_number(value: Any, field: str) -> float | None:
    if value is None or value == "":
        return None
    if type(value) not in {int, float}:
        raise AppError(400, _invalid(field))
    try:
        number = float(value)
    except OverflowError:
        raise AppError(400, _invalid(field)) from None
    if not math.isfinite(number):
        raise AppError(400, _invalid(field))
    return number


def _zone_list(value: Any, field: str) -> tuple[float, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not MIN_ZONES <= len(value) <= MAX_ZONES:
        raise AppError(
            400,
            _invalid(
                f"{MIN_ZONES} bis {MAX_ZONES} {_FIELD_LABELS.get(field, field)} erforderlich"
            ),
        )
    numbers = tuple(_optional_number(item, field) for item in value)
    if any(item is None for item in numbers):
        raise AppError(400, _invalid(field))
    return tuple(item for item in numbers if item is not None)


def _optional_day(value: Any) -> date | None:
    if value is None or value == "":
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise AppError(400, _invalid("valid_from")) from exc


def _check_heart_rate_limits(
    threshold: float | None,
    maximum: float | None,
    limits: tuple[float, ...] | None,
    percent_limits: tuple[float, ...] | None,
) -> None:
    """Reject a maximum below the threshold and limits above the maximum."""
    if threshold is not None and maximum is not None and maximum < threshold:
        raise AppError(
            400, "Die maximale Herzfrequenz darf nicht unter der LSHF liegen."
        )
    if maximum is None:
        return
    if limits is not None and limits[-1] > maximum:
        raise AppError(
            400,
            "Die Zonenobergrenzen dürfen nicht über der maximalen Herzfrequenz liegen.",
        )
    if (
        percent_limits is not None
        and threshold
        and percent_limits[-1] > maximum / threshold * 100
    ):
        raise AppError(
            400,
            "Die Zonenobergrenzen dürfen nicht über der maximalen Herzfrequenz liegen.",
        )


def local_configuration(payload: Mapping[str, Any]) -> ZoneConfiguration:
    """Validate one local configuration from the API or a restored history row.

    ``limits`` are absolute upper zone limits in canonical units (bpm, W, m/s)
    and ``percent_limits`` are percent of the threshold; one of them is given,
    the open top zone included.
    """
    sport = _enum(Sport, payload.get("sport"), "sport")
    if sport not in EDITABLE_SPORTS:
        raise AppError(400, _invalid("sport"))
    metric = _enum(ZoneConfigurationMetric, payload.get("metric"), "metric")
    environment = payload.get("environment")
    if environment not in (None, Environment.INDOOR.value):
        raise AppError(400, _invalid("environment"))
    limits = _zone_list(payload.get("limits"), "limits")
    percent_limits = _zone_list(payload.get("percent_limits"), "percent_limits")
    if (limits is None) == (percent_limits is None):
        raise AppError(400, _invalid("limits oder percent_limits"))
    threshold = _optional_number(payload.get("threshold"), "threshold")
    if threshold is None and metric in _THRESHOLD_REQUIRED:
        # Without it the local zones would win but replace the provider's
        # threshold with none and could not place bpm or watt targets.
        raise AppError(400, _invalid(_THRESHOLD_REQUIRED[metric]))
    maximum = (
        _optional_number(payload.get("maximum"), "maximum")
        if metric is ZoneConfigurationMetric.HEART_RATE
        else None
    )
    if metric is ZoneConfigurationMetric.HEART_RATE:
        _check_heart_rate_limits(threshold, maximum, limits, percent_limits)
    try:
        return ZoneConfiguration(
            metric=metric,
            sport=sport,
            environment=None if environment is None else Environment.INDOOR,
            valid_from=_optional_day(payload.get("valid_from")),
            valid_until=None,
            threshold=threshold,
            maximum=maximum,
            resting=None,
            limits=limits,
            percent_limits=percent_limits,
            percent_basis=None
            if percent_limits is None
            else ZonePercentBasis.THRESHOLD,
            provenance=_local_provenance(),
            threshold_origin=payload.get("threshold_origin") or None,
            garmin_limits=payload.get("garmin_limits") is True,
            threshold_estimate=_estimate(payload.get("threshold_estimate")),
        )
    except (TypeError, ValueError) as exc:
        raise AppError(400, _invalid(exc)) from exc


def _estimate(value: Any) -> tuple[tuple[str, str], ...] | None:
    """An adopted estimate's method and window as stored pairs, or None."""
    if not isinstance(value, Mapping) or not value:
        return None
    return tuple(sorted((str(key), str(item)) for key, item in value.items()))


# The consented Intervals.icu export fields (``metric_export_consent``) a local
# configuration of a sport and metric carries.
_EXPORT_KEYS: Final = {
    ZoneConfigurationMetric.HEART_RATE: ("threshold_hr", "max_hr"),
    ZoneConfigurationMetric.PACE: ("threshold_pace",),
}


def export_keys(key: str) -> frozenset[str]:
    """The export fields of the configuration ``key`` (provider|metric|sport|...)."""
    parts = str(key).split("|")
    if len(parts) < 3 or parts[2] not in (Sport.RUN.value, Sport.RIDE.value):
        return frozenset()
    if parts[1] == ZoneConfigurationMetric.POWER.value:
        return frozenset({"ftp" if parts[2] == Sport.RIDE.value else "run_ftp"})
    try:
        return frozenset(_EXPORT_KEYS.get(ZoneConfigurationMetric(parts[1]), ()))
    except ValueError:
        return frozenset()


EffectiveZone = Callable[..., ZoneConfiguration | None]


def _effective(
    configurations: tuple[ZoneConfiguration, ...],
    today: date,
    effective_zone_configuration: EffectiveZone,
) -> list[dict[str, Any]]:
    """Per sport, metric and environment the configuration in effect today."""
    result = []
    for sport, metric, indoor in itertools.product(
        EDITABLE_SPORTS, ZoneConfigurationMetric, (False, True)
    ):
        chosen = effective_zone_configuration(
            configurations, metric, sport, indoor=indoor, day=today
        )
        # The indoor view lists only a configuration of its own.
        if chosen is None or (indoor and chosen.environment is None):
            continue
        result.append(
            {
                "sport": sport.value,
                "metric": metric.value,
                "environment": "indoor" if indoor else None,
                "key": canonical_domain_store.zone_configuration_key(chosen),
            }
        )
    return result


class ZoneConfigurationService:
    """Own local zone edits and the zone configurations other reads choose from."""

    def __init__(
        self,
        database_manager: Any,
        reader: ZoneConfigurationReader,
        now: Callable[[], str],
        *,
        today: Callable[[], date],
        effective_zone: EffectiveZone,
        on_change: Callable[[], None] = lambda: None,
        threshold_warnings: Callable[[], dict[str, Any] | None] = lambda: None,
        default_limits: Mapping[str, tuple[float, ...]] | None = None,
        first_threshold_check: Callable[
            [Any, Sport, float, date | None, date | None], None
        ]
        | None = None,
        export_fields: Callable[[Any], frozenset[str]] = lambda _db: frozenset(),
        threshold_previews: Callable[[], list[dict[str, Any]]] = list,
    ) -> None:
        self._database_manager = database_manager
        # The kept zones a threshold change previews, still waiting for
        # "Übernehmen" (``ThresholdChange.pending_previews``, #4525).
        self._threshold_previews = threshold_previews
        # The consented Intervals.icu export fields in a transaction; empty
        # when the export is not configured (#4524).
        self._export_fields = export_fields
        # Refuses a threshold HR at or below any LT1 of the sport in the span the
        # configuration is in effect (#4522).
        self._first_threshold_check = first_threshold_check
        # The standard zones in effect when no configuration exists, in percent of
        # the threshold, per metric (named by the activities owner).
        self._default_limits = dict(default_limits or {})
        # Stale-threshold and Garmin SDK warning shown with the zones (#1768).
        self._threshold_warnings = threshold_warnings
        self._reader = reader
        self._now = now
        # Athlete-local today: dates a save and picks the zones in effect.
        self._today = today
        # ``effective_zone_configuration`` of the activities owner.
        self._effective_zone = effective_zone
        # Runs after a save, a removal or an undo: the local load follows it.
        self._on_change = on_change

    def configurations(self) -> tuple[ZoneConfiguration, ...]:
        """Every active local and provider configuration."""
        with self._database_manager.reader() as db:
            return self._reader.zone_configurations(db)

    def threshold_warnings(self) -> dict[str, Any] | None:
        """The stale-threshold warning for the app-wide status strip, or None."""
        return self._threshold_warnings() or None

    def read(self) -> dict[str, Any]:
        configurations = self.configurations()
        today = self._today()
        payload: dict[str, Any] = {
            "sports": [sport.value for sport in EDITABLE_SPORTS],
            "today": today.isoformat(),
            "configurations": [
                public_configuration(configuration)
                for configuration in configurations
                if configuration.sport in EDITABLE_SPORTS
                or (configuration.sport is None and configuration.provenance.provider)
            ],
            "effective": _effective(configurations, today, self._effective_zone),
            "defaults": {
                metric: list(limits) for metric, limits in self._default_limits.items()
            },
        }
        warnings = self._threshold_warnings()
        if warnings:
            payload["threshold_warnings"] = warnings
        payload["threshold_previews"] = self._threshold_previews()
        return payload

    def save(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Save one local configuration; without a date it starts today.

        ``from_beginning`` is the explicit undated base value for the first
        configuration; any other save keeps earlier days on their old value.
        """
        # Only an adoption names an origin or Garmin's limits (#4135); a value
        # entered by hand has neither.
        dated = {
            **payload,
            "threshold_origin": None,
            "garmin_limits": None,
            "threshold_estimate": None,
        }
        if payload.get("from_beginning") is True:
            dated["valid_from"] = None
        elif payload.get("valid_from") in (None, ""):
            dated["valid_from"] = self._today().isoformat()
        return self._save(local_configuration(dated))

    def save_adopted(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Save one local configuration adopted from a local estimate, from today.

        ``payload`` names its ``threshold_origin``; the receipt and the undo are
        those of every local save (#3273).
        """
        return self._save(
            local_configuration({**payload, "valid_from": self._today().isoformat()})
        )

    def _save(self, configuration: ZoneConfiguration) -> dict[str, Any]:
        key = canonical_domain_store.zone_configuration_key(configuration)
        with self._database_manager.unit_of_work() as db:
            change = self.save_in_transaction(db, configuration)
            exported = change is not None and self.exported(db, key)
        self._on_change()
        receipt = self._receipt(public_configuration(configuration), change)
        # A changed configuration of a consented metric: the receipt says so,
        # as the threshold change's does (#4525).
        return {**receipt, "export": EXPORT_NOTE} if exported else receipt

    def save_in_transaction(
        self, db: Any, configuration: ZoneConfiguration
    ) -> dict[str, Any] | None:
        """Store one checked local configuration in the caller's transaction and
        record it; the caller runs the zone owner's ``on_change`` after the commit."""
        if configuration.valid_from and configuration.valid_from > self._today():
            raise AppError(400, "Das Datum „Gilt ab“ darf nicht in der Zukunft liegen.")
        key = canonical_domain_store.zone_configuration_key(configuration)
        if (
            self._first_threshold_check is not None
            and configuration.metric is ZoneConfigurationMetric.HEART_RATE
            and configuration.sport is not None
            and configuration.threshold is not None
        ):
            self._first_threshold_check(
                db,
                configuration.sport,
                configuration.threshold,
                configuration.valid_from,
                self._next_local_start(db, configuration),
            )
        current, _ = self.current(db, key)
        canonical_domain_store.upsert_local_zone_configuration(
            db, configuration, now=self._now()
        )
        return change_history.record_change(
            db,
            ENTITY_TYPE,
            key,
            "create" if current is None else "update",
            current,
            _audit_value(configuration),
        )

    def exported(self, db: Any, key: str) -> bool:
        """Whether a change of the configuration ``key`` reaches Intervals.icu."""
        return bool(export_keys(key) & self._export_fields(db))

    def effective_on(
        self, db: Any, metric: ZoneConfigurationMetric, sport: Sport, *, indoor: bool
    ) -> ZoneConfiguration | None:
        """The configuration of ``metric`` in effect today for ``sport``, read in ``db``."""
        return self._effective_zone(
            self._reader.zone_configurations(db),
            metric,
            sport,
            indoor=indoor,
            day=self._today(),
        )

    def default_limits(self, metric: ZoneConfigurationMetric) -> tuple[float, ...]:
        """The standard zones in percent of the threshold, without the open top."""
        return tuple(self._default_limits.get(metric.value, ()))

    def _next_local_start(
        self, db: Any, configuration: ZoneConfiguration
    ) -> date | None:
        """The first day of the next local configuration of the same sport,
        metric and environment, where ``configuration`` stops being in effect."""
        start = configuration.valid_from
        return min(
            (
                other.valid_from
                for other in self._reader.zone_configurations(db)
                if other.provenance.provider is None
                and (other.sport, other.metric, other.environment)
                == (
                    configuration.sport,
                    configuration.metric,
                    configuration.environment,
                )
                and other.valid_from is not None
                and (start is None or other.valid_from > start)
            ),
            default=None,
        )

    def remove(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Retire one local configuration; the request must be confirmed."""
        if payload.get("confirmed") is not True:
            raise AppError(400, "Das Entfernen lokaler Zonen muss bestätigt werden.")
        key = str(payload.get("key") or "")
        with self._database_manager.unit_of_work() as db:
            current, _ = self.current(db, key)
            if current is None:
                raise AppError(404, "Lokale Zonen nicht gefunden.")
            canonical_domain_store.retire_local_zone_configuration(
                db, key, now=self._now()
            )
            change = change_history.record_change(
                db, ENTITY_TYPE, key, "delete", current, None
            )
        self._on_change()
        return self._receipt(None, change)

    def current(
        self, db: Any, key: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The audit value of the active local configuration ``key``."""
        found = next(
            (
                configuration
                for configuration in self._reader.zone_configurations(db)
                if configuration.provenance.provider is None
                and canonical_domain_store.zone_configuration_key(configuration) == key
            ),
            None,
        )
        value = _audit_value(found)
        return value, change_history.audit_projection(ENTITY_TYPE, value)

    def restore_in_transaction(
        self,
        db: Any,
        key: str,
        current: dict[str, Any] | None,
        target: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Restore the local configuration ``key`` to an earlier audit value.

        ``target`` holds the changed fields only; the others keep their current
        value. None removes the local configuration again.
        """
        # The undo commits after this returns; the requested pass waits for the
        # writer, so it reads the restored configuration.
        self._on_change()
        if target is None:
            canonical_domain_store.retire_local_zone_configuration(
                db, key, now=self._now()
            )
            return None
        configuration = local_configuration({**(current or {}), **target})
        if canonical_domain_store.zone_configuration_key(configuration) != key:
            raise AppError(409, "Die Änderungshistorie ist beschädigt.")
        restored = _audit_value(configuration)
        # The restored value keeps the age of its own save, so an undo never
        # makes an old threshold look freshly confirmed (#1768).
        saved_at = (
            canonical_domain_store.local_zone_previous_saved_at(db, key)
            or change_history.value_recorded_at(db, ENTITY_TYPE, key, restored or {})
            or self._now()
        )
        canonical_domain_store.upsert_local_zone_configuration(
            db, configuration, now=saved_at, renew=False
        )
        return restored

    @staticmethod
    def _receipt(
        configuration: dict[str, Any] | None, change: dict[str, Any] | None
    ) -> dict[str, Any]:
        return {
            "configuration": configuration,
            "change": None
            if change is None
            else {key: change[key] for key in change_history.UNDO_REFERENCE_FIELDS},
        }
