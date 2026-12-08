"""The local LT2 estimates of one athlete and their adoption (#3273).

Garmin's LT2 stays where it is (the current metrics); this service adds the
local estimate beside it: DFA-a1 at 0.5 for runs (heart rate, and the pace at
that heart rate from the athlete's own steady runs, card M9). Critical speed
or power over 42 days (card M4) is read here as its own value, never adopted or
offered as LT2 or FTP (#4858). The profile and the Coach read them; only the
athlete's explicit adoption (``adopt``) writes, one value at a time (F8), as the
LT2 valid from today with its origin, method and window, through the threshold
change use case (#4518) with its receipt and undo. Nothing is adopted
automatically. The
open offers of a new LT1 or LT2 (``offers``, #4135) and their dismissal live here
too; Garmin's LT2 value is adopted the same way, as a local value.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from backend import change_history
from backend.activities.zone_settings import (
    HR_ZONE_LIMITS,
    PACE_ZONE_LIMITS,
    POWER_ZONE_LIMITS,
    effective_zone_configuration,
)
from backend.athlete.threshold_change import FTP, LT2_HR, LT2_PACE, ThresholdChange
from backend.canonical.domain_records import ZoneConfiguration
from backend.canonical.first_threshold import stored_bpm
from backend.canonical.vocabulary import (
    Environment,
    ProviderId,
    Sport,
    ZoneConfigurationMetric,
)
from backend.db import activity_detail_store
from backend.errors import AppError
from backend.performance.canonical_current import read_export_thresholds
from backend.performance.critical_power import critical_power_speed
from backend.performance.first_threshold_estimate import window_days
from backend.performance.pace_at_hr import LT1_DAYS, output_at_heart_rate
from backend.performance.second_threshold_estimate import (
    CRITICAL_WINDOW_DAYS,
    ESTIMATE_DAYS,
    critical_second_threshold,
    dfa_second_threshold,
)
from backend.performance.threshold_evidence import EFFORT_WINDOW_DAYS
from backend.performance.threshold_offers import (
    DISMISSED_KEY,
    GARMIN_SOURCE,
    LT2_KEYS,
    MAX_DISMISSED,
    open_offers,
)

RUNS_ONLY = {"status": "unknown", "reason": "nur aus Läufen", "sessions": 0}
# Above this share of the value in effect an adoption needs a second confirmation (F9).
CONFIRM_DEVIATION_SHARE = 0.05
# Adoptable value -> (estimate field, zone metric, label, unit).
_VALUES: dict[str, tuple[str, ZoneConfigurationMetric, str, str]] = {
    "heart_rate": (
        "heart_rate_bpm",
        ZoneConfigurationMetric.HEART_RATE,
        "Herzfrequenz",
        "bpm",
    ),
    "pace": ("pace_seconds_per_km", ZoneConfigurationMetric.PACE, "Pace", "s/km"),
    "power": ("power_w", ZoneConfigurationMetric.POWER, "Leistung", "W"),
}
# The threshold change's field of each adoptable value: bpm, s/km and W.
_THRESHOLD_FIELDS = {"heart_rate": LT2_HR, "pace": LT2_PACE, "power": FTP}
# The run step test's LT2 (#3833), adopted with the DFA-a1 origin.
STEP_TEST_SOURCE = "step_test"
# The standard zones in effect without a configuration, in percent of the
# threshold, with the open top zone; an adoption without zones keeps them (#4135).
_STANDARD_LIMITS: dict[ZoneConfigurationMetric, tuple[float, ...]] = {
    ZoneConfigurationMetric.POWER: POWER_ZONE_LIMITS,
    ZoneConfigurationMetric.HEART_RATE: HR_ZONE_LIMITS,
    ZoneConfigurationMetric.PACE: PACE_ZONE_LIMITS,
}
OPEN_ZONE_PERCENT = 999.0
# The change-history source of the one-time store of Garmin's LT2 values in
# effect (athlete decision 2026-11-24, #4135).
GARMIN_STORE_SOURCE = "system:#4135"
_SOURCES = {
    "run": ("dfa_alpha1", GARMIN_SOURCE),
    "ride": (GARMIN_SOURCE,),
}


class SecondThresholdService:
    """Read the local LT2 estimates per sport."""

    def __init__(
        self,
        manager: Any,
        profile_service: Any,
        lthr_resolver: Callable[[], Any],
        curve_records: Callable[[int], Sequence[Mapping[str, Any]]],
        today: Callable[[], date],
        zones: Callable[[], Any] | None = None,
        key_values: Any = None,
        lt1_estimate: Callable[[], Mapping[str, Any] | None] | None = None,
        threshold_values: Callable[[], Mapping[str, Any]] | None = None,
        threshold_change: Callable[[], ThresholdChange] | None = None,
    ) -> None:
        self._threshold_change = threshold_change
        # The LT1 estimate as shown and ``threshold_offers.threshold_values`` (#4135).
        self._lt1_estimate = lt1_estimate
        self._threshold_values = threshold_values
        self._zones = zones
        self._key_values = key_values
        self._manager = manager
        self._profile_service = profile_service
        self._lthr_resolver = lthr_resolver
        self._curve_records = curve_records
        self._today = today

    def estimates(self, days: int | None = None) -> dict[str, Any]:
        """``{"run": {"dfa_alpha1", "critical_speed"}, "ride": {"dfa_alpha1", "critical_power"}}``.

        ``days`` is one window for every method (#4518); without it each keeps
        its own: 60 days for DFA-a1 and the pace at its heart rate, 42 for CS/CP.
        """
        today = self._today()
        dfa_days = days or ESTIMATE_DAYS
        critical_days = days or CRITICAL_WINDOW_DAYS
        with self._manager.reader() as db:
            rows = activity_detail_store.dfa_series_results(
                db,
                since=today - timedelta(days=dfa_days - 1),
                until=today,
                sport=Sport.RUN,
            )
        dfa = dfa_second_threshold(
            [(row.day, row.result) for row in rows],
            today,
            first_threshold_bpm=self._first_threshold_bpm(),
            days=dfa_days,
        )
        records = [
            dict(row)
            for row in self._curve_records(
                max(LT1_DAYS, CRITICAL_WINDOW_DAYS, EFFORT_WINDOW_DAYS, days or 0)
            )
        ]
        if dfa["status"] == "ok":
            pace = output_at_heart_rate(
                records, "run", dfa["heart_rate_bpm"], today, days or LT1_DAYS
            )
            dfa["pace_seconds_per_km"] = None if pace is None else round(pace)
        first = (today - timedelta(days=critical_days - 1)).isoformat()
        window = [row for row in records if first <= str(row.get("date") or "")]
        fits = critical_power_speed(
            window, today, input_fingerprint="", window_days=critical_days
        )["fits"]
        return {
            "run": {
                "dfa_alpha1": dfa,
                "critical_speed": critical_second_threshold(fits, "run", critical_days),
            },
            "ride": {
                "dfa_alpha1": dict(RUNS_ONLY),
                "critical_power": critical_second_threshold(
                    fits, "ride", critical_days
                ),
            },
        }

    def garmin_values(self, sport: str) -> Mapping[str, Any]:
        """Garmin's LT2 values of a sport as shown: ``{value: {"value", "date"}}``."""
        return (self._values().get(GARMIN_SOURCE) or {}).get(sport) or {}

    def applied_values(
        self, sport: str
    ) -> dict[str, tuple[str | None, str | None, int | None]]:
        """Per LT2 value in effect today: its source, step test and shown number (#4518).

        A local configuration names its adopted estimate's method (and a step
        test's session), else its origin; one the athlete entered names none.
        Garmin's configuration, or with no configuration Garmin's own value
        that applies, is ``garmin``. Numbers as shown: bpm, s/km or W.
        """
        if self._zones is None:
            return {}
        configurations = self._zones().configurations()
        known = self.garmin_values(sport)
        applied = (self._values().get("in_effect") or {}).get(sport) or {}
        result: dict[str, tuple[str | None, str | None, int | None]] = {}
        main = "power" if sport == "ride" else "pace"
        for value in ("heart_rate", main):
            metric = _VALUES[value][1]
            current = effective_zone_configuration(
                configurations, metric, Sport(sport), day=self._today()
            )
            garmin = known.get(value)
            if current is not None:
                result[value] = _applied(current, value)
            elif garmin and applied.get(value) == garmin["value"]:
                result[value] = (GARMIN_SOURCE, None, garmin["value"])
        return result

    def _values(self) -> Mapping[str, Any]:
        """The LT2 values in effect and Garmin's (``threshold_values``), or none."""
        return {} if self._threshold_values is None else self._threshold_values()

    def offers(
        self, lt2_estimates: Mapping[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """The open LT1 and LT2 offers (#4135); ``lt2_estimates`` when already read."""
        dismissed: list[str] = []
        if self._key_values is not None:
            with self._manager.reader() as db:
                dismissed = _dismissed(self._key_values.get(db, DISMISSED_KEY))
        return open_offers(
            self.estimates() if lt2_estimates is None else lt2_estimates,
            None if self._lt1_estimate is None else self._lt1_estimate(),
            self._first_threshold_bpm(),
            self._values(),
            dismissed,
        )

    def dismiss_offer(self, payload: Mapping[str, Any]) -> list[dict[str, Any]]:
        """Dismiss one open offer for its exact value; returns the offers still open."""
        if self._key_values is None:
            raise AppError(503, "Die Angebote sind nicht verfügbar.")
        key = payload.get("key")
        if not isinstance(key, str) or key not in {
            offer["key"] for offer in self.offers()
        }:
            raise AppError(
                409,
                "Dieses Angebot liegt nicht mehr vor. Bitte die Anzeige aktualisieren.",
                reason="offer_unknown",
            )
        with self._manager.unit_of_work() as db:
            stored = _dismissed(self._key_values.get(db, DISMISSED_KEY))
            kept = [*stored, key][-MAX_DISMISSED:]
            self._key_values.set(db, DISMISSED_KEY, json.dumps(kept))
        return self.offers()

    def _shown_value(
        self, sport: str, source: str, value: str, field: str, days: int | None = None
    ) -> Mapping[str, Any]:
        """The estimate an adoption checks, or Garmin's LT2 value as offered (#4135)."""
        if source != GARMIN_SOURCE:
            return self.estimates(days)[sport][source]
        known = ((self._values().get(GARMIN_SOURCE) or {}).get(sport) or {}).get(value)
        return (
            {"status": "ok", field: known["value"]} if known else {"status": "unknown"}
        )

    def _first_threshold_bpm(self) -> float | None:
        """The stored LT1 heart rate of runs today, or None."""
        return stored_bpm(self._profile_service.get())

    def adopt(
        self,
        payload: Mapping[str, Any],
        step_test: Callable[[str], Mapping[str, Any] | None] | None = None,
    ) -> dict[str, Any]:
        """Adopt one shown value of a local estimate as the LT2 threshold in effect.

        ``payload``: ``sport``, ``source`` (``dfa_alpha1`` or ``step_test``; never
        critical speed or power, #4858), ``value`` (``heart_rate``, ``pace`` or
        ``power``) and ``shown`` (the number displayed, so a changed estimate is
        refused). A value more than 5 % from the one in effect needs
        ``confirm_deviation``; a value the athlete entered needs ``replace_local``.
        ``step_test`` takes the good LT2 of the run step test ``activity_id``
        (#3833), read by ``step_test``; it is stored with the origin ``dfa_alpha1``.
        ``garmin`` takes Garmin's LT2 value as its offer shows it (#4135) and stores
        it as a local value with the origin ``garmin``. ``window_weeks`` (6, 8 or
        12) checks ``shown`` against the estimate of that window, as the
        estimates view showed it (#4518). The result is
        ``{"threshold_receipt": ...}``, the threshold change's receipt.
        """
        if self._zones is None or self._threshold_change is None:
            raise AppError(503, "Die Zonen sind nicht verfügbar.")
        sport, source, value = (
            str(payload.get(key) or "") for key in ("sport", "source", "value")
        )
        tested = source == STEP_TEST_SOURCE and sport == "run" and value != "power"
        if (
            source not in _SOURCES.get(sport, ()) and not tested
        ) or value not in _VALUES:
            raise AppError(400, "Unbekannte Schätzung oder unbekannter Wert.")
        field, metric, label, unit = _VALUES[value]
        weeks = payload.get("window_weeks")
        days = None if weeks is None else window_days(weeks)
        estimate = (
            _step_test_value(payload, step_test)
            if tested
            else self._shown_value(sport, source, value, field, days)
        )
        number = _shown_number(payload, estimate, field)
        current = _checked_current(
            self._zones().configurations(),
            (metric, Sport(sport), self._today()),
            payload,
            label,
        )
        threshold = (
            1000 / number if metric is ZoneConfigurationMetric.PACE else float(number)
        )
        _check_deviation(current, threshold, payload, label, number, unit)
        basis = {
            key: estimate[key] for key in ("window_days", "sessions") if key in estimate
        }
        if tested:
            basis["activity_id"] = str(payload["activity_id"])
        with (
            self._profile_service.mutation_coordinator,
            self._manager.unit_of_work() as db,
        ):
            receipt = self._threshold_change().change(
                db,
                {sport: {_THRESHOLD_FIELDS[value]: number}},
                threshold_origin="dfa_alpha1" if tested else source,
                estimate={"method": source, **basis},
            )
        return {"threshold_receipt": receipt}


def store_garmin_in_effect(db: Any, zones: Any, reader: Any, today: date) -> list[str]:
    """Store Garmin's LT2 values in effect today as local values (#4135).

    Per sport and value the Garmin threshold every consumer applies today is
    saved as a local configuration with the origin ``garmin`` through the
    adoption's save path, stamped ``system:#4135`` in the change history. A
    local value in effect is left alone, a value without a Garmin threshold is
    skipped. Runs in the caller's transaction; returns the stored
    ``sport:value`` names.
    """
    configurations = zones.configurations()
    winners = read_export_thresholds(
        reader, db, as_of=today, configurations=configurations
    )
    stored: list[str] = []
    with change_history.collect_changes(GARMIN_STORE_SOURCE):
        for (sport, value), (kind, canonical) in LT2_KEYS.items():
            metric = _VALUES[value][1]
            current = effective_zone_configuration(
                configurations, metric, canonical, day=today
            )
            winner = winners.get((kind, canonical))
            if winner is None or not _garmin_in_effect(winner, current):
                continue
            zones.save_adopted(
                _adopted(current, sport, metric, winner.value.value, GARMIN_SOURCE)
            )
            stored.append(f"{sport}:{value}")
    return stored


def _garmin_in_effect(winner: Any, current: ZoneConfiguration | None) -> bool:
    """Garmin's value applies today and no local configuration holds the value."""
    local = current is not None and current.provenance.provider is None
    return winner.provenance.provider is ProviderId.GARMIN and not local


def _shown_number(
    payload: Mapping[str, Any], estimate: Mapping[str, Any], field: str
) -> Any:
    """The estimate's value as shown; refused when unknown or changed since."""
    number = estimate.get(field) if estimate.get("status") == "ok" else None
    if number is None:
        raise AppError(409, "Diese Schätzung liegt nicht vor.", reason="lt2_unknown")
    if payload.get("shown") != number:
        raise AppError(
            409,
            "Die Schätzung hat sich geändert. Bitte die Anzeige aktualisieren.",
            reason="lt2_changed",
        )
    return number


def _dismissed(text: str | None) -> list[str]:
    """The stored dismissed offer keys; unreadable text reads as none."""
    try:
        stored = json.loads(text) if text else []
    except ValueError:
        return []
    return (
        [key for key in stored if isinstance(key, str)]
        if isinstance(stored, list)
        else []
    )


def _step_test_value(
    payload: Mapping[str, Any],
    step_test: Callable[[str], Mapping[str, Any] | None] | None,
) -> Mapping[str, Any]:
    """The step test's LT2 when it is good, else an unknown value (#3833)."""
    activity_id = str(payload.get("activity_id") or "")
    tested = None if step_test is None or not activity_id else step_test(activity_id)
    value = (tested or {}).get("lt2") or {}
    return value if value.get("quality") == "good" else {"status": "unknown"}


def _checked_current(
    configurations: Sequence[ZoneConfiguration],
    target: tuple[ZoneConfigurationMetric, Sport, date],
    payload: Mapping[str, Any],
    label: str,
) -> ZoneConfiguration | None:
    """The configuration in effect, once a value entered there may be replaced.

    Without zones of that kind the standard zones in effect are kept (#4135).
    An own indoor HR set moves along with the LT2 HR (#4524): the same
    confirmation guards a value entered there.
    """
    metric, sport, today = target
    current = effective_zone_configuration(configurations, metric, sport, day=today)
    _check_replace(current, payload, label)
    if metric is ZoneConfigurationMetric.HEART_RATE:
        indoor = effective_zone_configuration(
            configurations, metric, sport, indoor=True, day=today
        )
        if indoor is not None and indoor.environment is Environment.INDOOR:
            _check_replace(indoor, payload, f"{label} Indoor")
    return current


def _applied(
    current: ZoneConfiguration, value: str
) -> tuple[str | None, str | None, int | None]:
    """A configuration's source, step-test session and shown number (#4518)."""
    number = None
    if current.threshold:
        shown = 1000 / current.threshold if value == "pace" else current.threshold
        number = round(shown)
    if current.provenance.provider is ProviderId.GARMIN:
        return GARMIN_SOURCE, None, number
    marks = dict(current.threshold_estimate or ())
    return (
        marks.get("method") or current.threshold_origin,
        marks.get("activity_id"),
        number,
    )


def _check_replace(
    current: ZoneConfiguration | None, payload: Mapping[str, Any], label: str
) -> None:
    """A value the athlete entered is replaced only when the request says so."""
    entered = (
        current is not None
        and current.provenance.provider is None
        and current.threshold_origin is None
    )
    if entered and payload.get("replace_local") is not True:
        raise AppError(
            409,
            f"{label}: ein selbst eingetragener Wert gilt. Zum Ersetzen bitte bestätigen.",
            reason="lt2_replace_local",
        )


def _check_deviation(
    current: ZoneConfiguration | None,
    threshold: float,
    payload: Mapping[str, Any],
    label: str,
    shown: float,
    unit: str,
) -> None:
    """More than 5 % from the value in effect needs the second confirmation (F9)."""
    if current is None or current.threshold is None or current.threshold <= 0:
        return
    share = abs(threshold - current.threshold) / current.threshold
    if share > CONFIRM_DEVIATION_SHARE and payload.get("confirm_deviation") is not True:
        raise AppError(
            409,
            f"{label} {shown:g} {unit} weicht {round(share * 100)} % vom geltenden Wert ab.",
            reason="lt2_deviation",
        )


def _adopted(
    current: ZoneConfiguration | None,
    sport: str,
    metric: ZoneConfigurationMetric,
    threshold: float,
    source: str,
) -> dict[str, Any]:
    """The local configuration: the new threshold with the limits in effect (T1).

    Without a configuration the standard zones in effect are kept: their
    percent of the threshold with the open top zone (#4135).
    """
    adopted: dict[str, Any] = {
        "sport": sport,
        "metric": metric.value,
        "environment": None,
        "threshold": round(threshold, 3),
        "maximum": None,
        "limits": None,
        "percent_limits": [*_STANDARD_LIMITS[metric], OPEN_ZONE_PERCENT],
        "threshold_origin": source,
    }
    if current is None:
        return adopted
    percent = current.percent_limits is not None
    garmin = current.provenance.provider is ProviderId.GARMIN or current.garmin_limits
    return {
        **adopted,
        # A local maximum leads the max HR (``_leading_value``): a provider's
        # stays with the source policy, the athlete's own is kept (#4161).
        "maximum": current.maximum if current.provenance.provider is None else None,
        "limits": None if percent else list(current.limits or ()),
        "percent_limits": list(current.percent_limits or ()) if percent else None,
        # Garmin's whole-bpm heart-rate limits keep their zone rounding, also
        # when copied on from a configuration that has it.
        "garmin_limits": (
            garmin and not percent and metric is ZoneConfigurationMetric.HEART_RATE
        ),
    }
