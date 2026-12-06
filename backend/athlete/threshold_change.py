"""One change of the athlete's thresholds per sport, valid from today (#4524).

A run has LT1 HR, LT2 HR and LT2 pace, a ride LT1 HR, LT2 HR and FTP. The
Schwellen editor (through the profile save) and later the Coach, MCP and an
adopted estimate (#4518) change them here, in the caller's transaction: the
caller holds the profile mutation coordinator, then the unit of work. LT1 goes
to the dated LT1 store, the LT2 values to the zone owner as local
configurations from today; there is no second store.

A new LT2 HR moves the heart-rate zones only where they are the athlete's own
percent of the threshold HR (none count as the standard percent zones);
Garmin's or bpm zones stay, and the receipt previews their limits scaled to the
new LT2 for an explicit "Übernehmen" (``adopt_zones``). An own local indoor set
of the sport moves along by the same rule (athlete, 2026-12-05). LT1 never
moves with LT2; the receipt asks to check it when its share leaves 75–95 % or
LT2 moved 3 bpm or more. A provider sync never comes here.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Mapping
from datetime import date
from itertools import pairwise
from typing import Any, Final, NamedTuple

from backend import change_history
from backend.athlete.first_threshold_store import (
    DatedFirstThresholds,
    FirstThreshold,
    FirstThresholdStore,
    estimate_pairs,
    share_hint,
)
from backend.athlete.zones import (
    EXPORT_NOTE,
    ZoneConfigurationService,
    local_configuration,
)
from backend.canonical.domain_records import THRESHOLD_ORIGINS, ZoneConfiguration
from backend.canonical.first_threshold import (
    FIRST_THRESHOLD_BOUNDS,
    ORIGIN_ESTIMATED,
    ORIGIN_MEASURED,
)
from backend.canonical.vocabulary import (
    Environment,
    ProviderId,
    Sport,
    ZoneConfigurationMetric,
    ZonePercentBasis,
)
from backend.db import canonical_domain_store
from backend.errors import AppError

HR = ZoneConfigurationMetric.HEART_RATE
LT1 = "lt1_hr"
LT2_HR = "lt2_hr"
LT2_PACE = "lt2_pace"
FTP = "ftp"
SPORT_FIELDS: Final = {
    Sport.RUN: (LT1, LT2_HR, LT2_PACE),
    Sport.RIDE: (LT1, LT2_HR, FTP),
}
_SPORT_NAMES: Final = {Sport.RUN: "Laufen", Sport.RIDE: "Rad"}
# Plausible entries: LT2 HR in bpm, LT2 pace in s/km, FTP in W.
_BOUNDS: Final = {
    LT2_HR: (80, 230, "Die LT2-Herzfrequenz muss zwischen 80 und 230 bpm liegen."),
    LT2_PACE: (150, 900, "Die LT2-Pace muss zwischen 2:30 und 15:00 min/km liegen."),
    FTP: (50, 1000, "Die FTP muss zwischen 50 und 1000 W liegen."),
}
# The consented export field of each changed value; LT1 is never exported.
_EXPORT_FIELD: Final = {LT2_HR: "threshold_hr", LT2_PACE: "threshold_pace", FTP: "ftp"}
# The zone metric that holds each LT2 value other than the heart rate.
_MAIN_METRIC: Final = {
    LT2_PACE: ZoneConfigurationMetric.PACE,
    FTP: ZoneConfigurationMetric.POWER,
}
# The open top zone of percent limits, as stored configurations end them.
OPEN_ZONE_PERCENT: Final = 999.0
# The LT1 share of LT2 outside which, or the LT2 move from which, the receipt
# asks to check LT1.
HINT_SHARE: Final = (75, 95)
HINT_MOVE_BPM: Final = 3
_STALE_PREVIEW = "Die Herzfrequenzzonen wurden inzwischen geändert."
_INVALID_BATCH = "Ungültige Änderungsliste."
_HR_ZONES = {None: "HF-Zonen", Environment.INDOOR: "Indoor-HF-Zonen"}

type Pairs = tuple[tuple[str, str], ...] | None


def threshold_span(
    lt1: DatedFirstThresholds,
    thresholds_on: Callable[[Sport, date], Any],
    start: date,
    end: date,
    configurations: Iterable[ZoneConfiguration] = (),
) -> dict[str, dict[str, Any]]:
    """Each sport's LT1 and LT2 values in effect on ``start`` and on ``end`` (#4674).

    The fields of ``SPORT_FIELDS`` as the Schwellen editor shows them: bpm,
    s/km or W, None when unknown. LT1 is the sport's own dated value; LT2 the
    thresholds ``thresholds_on`` resolves for that day (local configurations
    by their valid-from day, provider values as currently known).
    A value that differs carries ``changed_on``: the latest day after
    ``start`` up to ``end`` from which a value of that field took effect
    (the dated LT1, or a configuration of the field's metric, the sport's own
    or a sport-free one), ISO; None when the value did not change or no such
    day is known.
    """
    configurations = tuple(configurations)

    def span(sport: Sport, field: str) -> dict[str, Any]:
        first = _span_value(lt1, thresholds_on, sport, field, start)
        last = _span_value(lt1, thresholds_on, sport, field, end)
        moved = first is not None and last is not None and first != last
        return {
            "start": first,
            "end": last,
            "changed_on": (
                _span_changed_on(lt1, configurations, sport, field, (start, end))
                if moved
                else None
            ),
        }

    return {
        sport.value: {field: span(sport, field) for field in fields}
        for sport, fields in SPORT_FIELDS.items()
    }


def _span_value(
    lt1: DatedFirstThresholds,
    thresholds_on: Callable[[Sport, date], Any],
    sport: Sport,
    field: str,
    day: date,
) -> int | None:
    """One field's value in effect on ``day`` as the Schwellen editor shows it."""
    if field == LT1:
        found = lt1.on(sport, day)
        return None if found is None or found.bpm is None else round(found.bpm)
    resolved = thresholds_on(sport, day)
    value = {
        LT2_HR: getattr(resolved, "lthr", None),
        LT2_PACE: getattr(resolved, "threshold_pace", None),
        FTP: getattr(resolved, "ftp", None),
    }[field]
    if not value:
        return None
    return round(1000 / value) if field == LT2_PACE else round(value)


def _span_changed_on(
    lt1: DatedFirstThresholds,
    configurations: tuple[ZoneConfiguration, ...],
    sport: Sport,
    field: str,
    days: tuple[date, date],
) -> str | None:
    """The latest day after the first of ``days`` up to the last from which a
    value of ``field`` took effect, ISO, or None."""
    start, end = days
    if field == LT1:
        found = lt1.on(sport, end)
        day = None if found is None else found.valid_from
        return day.isoformat() if day and start < day <= end else None
    metric = HR if field == LT2_HR else _MAIN_METRIC[field]
    taken = [
        item.valid_from
        for item in configurations
        if item.metric is metric
        and item.sport in (sport, None)
        and item.threshold is not None
        and item.valid_from is not None
        and start < item.valid_from <= end
    ]
    return max(taken).isoformat() if taken else None


class _SportResult(NamedTuple):
    parts: list[str]
    hint: str
    previews: list[dict[str, Any]]
    exported: list[str]


def _number(field: str, value: Any) -> float:
    if type(value) not in {int, float} or not math.isfinite(value):
        raise AppError(400, f"Ungültiger Schwellenwert: {field}.")
    number = float(value)
    if field in _BOUNDS:
        low, high, message = _BOUNDS[field]
        if not low <= number <= high:
            raise AppError(400, message)
    return number


def requested_thresholds(thresholds: Any) -> dict[Sport, dict[str, float | None]]:
    """The checked values per sport of a request; a null LT1 clears it."""
    if not isinstance(thresholds, Mapping):
        raise AppError(400, "Die Schwellen müssen ein Objekt sein.")
    requested: dict[Sport, dict[str, float | None]] = {}
    for name, values in thresholds.items():
        sport = next((item for item in SPORT_FIELDS if item.value == name), None)
        if sport is None or not isinstance(values, Mapping):
            raise AppError(400, "Schwellen gibt es nur für Laufen und Rad.")
        unknown = set(values) - set(SPORT_FIELDS[sport])
        if unknown:
            raise AppError(400, f"Unbekannter Schwellenwert: {min(unknown)}.")
        parsed = {
            field: None if value is None and field == LT1 else _number(field, value)
            for field, value in values.items()
        }
        if parsed:
            requested[sport] = parsed
    return requested


def preview_key(sport: str, environment: str | None) -> str:
    """Key-value key where a kept zone set waits for "Übernehmen": its change's
    after hash and the LT2 its limits belong to."""
    return f"threshold_zone_preview:{sport}:{environment or ''}"


def _bpm(value: float) -> str:
    return f"{round(value)}"


def _pace_text(seconds: float) -> str:
    whole = round(seconds)
    return f"{whole // 60}:{whole % 60:02d} /km"


def scaled_limits(
    limits: tuple[float, ...] | list[float],
    old: float | None,
    new: float,
    maximum: float | None,
) -> list[float] | None:
    """Absolute HR limits scaled by ``new``/``old`` LT2 to whole bpm; the top
    bound becomes the maximum HR, or stays without one. None when the result
    is not strictly ascending or lies above the maximum HR."""
    if not old or old <= 0 or not limits:
        return None
    body = [float(round(limit * new / old)) for limit in limits[:-1]]
    scaled = [*body, float(maximum or limits[-1])]
    if any(later <= earlier for earlier, later in pairwise(scaled)):
        return None
    if maximum and scaled[-1] > maximum:
        return None
    return scaled


def _frozen_bpm(
    configuration: ZoneConfiguration, maximum: float | None
) -> list[float] | None:
    """A provider's percent limits in bpm through its own basis, an open top at
    the maximum HR; None when the basis is not known or the result is no
    ascending zone list. A %max or reserve limit is never read as threshold."""
    basis = configuration.percent_basis
    top, resting = configuration.maximum, configuration.resting
    percents = configuration.percent_limits or ()
    if basis is ZonePercentBasis.RESERVE:
        if resting is None or top is None:
            return None
        values = [resting + (top - resting) * percent / 100 for percent in percents]
    else:
        reference = (
            configuration.threshold if basis is ZonePercentBasis.THRESHOLD else top
        )
        if not reference:
            return None
        values = [reference * percent / 100 for percent in percents]
    frozen = [float(round(value)) for value in values]
    ceiling = maximum or top
    if frozen and ceiling and frozen[-1] > ceiling:
        frozen[-1] = float(round(ceiling))
    if not frozen or any(later <= earlier for earlier, later in pairwise(frozen)):
        return None
    return frozen


def _base(
    sport: Sport,
    metric: ZoneConfigurationMetric,
    environment: Environment | None,
    threshold: float,
    today: date,
    marks: tuple[str | None, Pairs],
) -> dict[str, Any]:
    """A local configuration of ``metric`` from today with its origin marks."""
    origin, pairs = marks
    return {
        "sport": sport.value,
        "metric": metric.value,
        "environment": None if environment is None else environment.value,
        "valid_from": today.isoformat(),
        "threshold": round(threshold, 3),
        "maximum": None,
        "limits": None,
        "percent_limits": None,
        "threshold_origin": origin,
        "threshold_estimate": None if pairs is None else dict(pairs),
    }


def _kept_limits(
    standard: tuple[float, ...],
    current: ZoneConfiguration | None,
    base: dict[str, Any],
) -> dict[str, Any]:
    """The new threshold with the limits in effect: a percent of the threshold,
    absolute limits as they are, or without one the standard zones with the
    open top zone. An own HR maximum stays and the top percent follows it."""
    if current is None or (
        current.percent_limits is not None
        and current.percent_basis is not ZonePercentBasis.THRESHOLD
    ):
        return {**base, "percent_limits": [*standard, OPEN_ZONE_PERCENT]}
    if current.percent_limits is None:
        return {**base, "limits": list(current.limits or ())}
    percents = list(current.percent_limits)
    own = current.provenance.provider is None and base["metric"] == HR.value
    top = current.maximum if own else None
    if top:
        percents[-1] = math.floor(top / base["threshold"] * 1000) / 10
    return {**base, "percent_limits": percents, "maximum": top}


def _heart_rate_payload(
    standard: tuple[float, ...],
    current: ZoneConfiguration | None,
    base: dict[str, Any],
    maximum: float | None,
) -> tuple[dict[str, Any], bool]:
    """The local HR configuration for the new LT2, and whether its limits are
    kept in bpm (own bpm, Garmin's or another provider's) rather than rescaled."""
    local = current is not None and current.provenance.provider is None
    if current is None or (local and current.percent_limits is not None):
        return _kept_limits(standard, current, base), False
    if local:
        own = {"maximum": current.maximum, "garmin_limits": current.garmin_limits}
        return {**base, **own, "limits": list(current.limits or ())}, True
    if current.percent_limits is None:
        garmin = current.provenance.provider is ProviderId.GARMIN
        return {
            **base,
            "limits": list(current.limits or ()),
            "garmin_limits": garmin,
        }, True
    frozen = _frozen_bpm(current, maximum)
    if frozen is None:
        return _kept_limits(standard, None, base), False
    return {**base, "limits": frozen}, True


def _check_pair(lt1: float | None, lthr: float | None, maximum: float | None) -> None:
    """The final LT1 lies below LT2, and LT2 below the maximum HR."""
    if lt1 is not None and lthr and lt1 >= lthr:
        raise AppError(
            400, f"Die erste Schwelle muss unter der LSHF ({lthr:.0f} bpm) liegen."
        )
    if lthr and maximum and lthr >= maximum:
        raise AppError(
            400,
            "Die LSHF muss unter der maximalen Herzfrequenz "
            f"({maximum:.0f} bpm) liegen.",
        )


def lt1_hint(lt1: float | None, old: float | None, new: float) -> str:
    """'LT1 bleibt X bpm, jetzt Y % der LT2 – prüfen?' when the share leaves
    75–95 % or LT2 moved 3 bpm or more; empty otherwise."""
    if not lt1 or not new:
        return ""
    share = round(lt1 / new * 100)
    low, high = HINT_SHARE
    moved = old is not None and abs(new - old) >= HINT_MOVE_BPM
    if low <= share <= high and not moved:
        return ""
    return f"LT1 bleibt {_bpm(lt1)} bpm, jetzt {share} % der LT2 – prüfen?"


def _changed(
    values: Mapping[str, float | None],
    current: Mapping[str, float | None],
    lt1: FirstThreshold | None,
    lt1_origin: str,
    other_source: Callable[[str], bool] = lambda _field: False,
) -> dict[str, float | None]:
    """The values that differ from those in effect. An LT1 of the same bpm with
    another origin is a change too: an adopted estimate confirmed by hand; so
    is an adopted LT2 value that ``other_source`` holds from another source."""

    def differs(field: str, value: float | None) -> bool:
        known = current[field]
        if value is None or known is None:
            return (value is None) != (known is None)
        other_origin = field == LT1 and lt1 is not None and lt1.origin != lt1_origin
        return round(value) != round(known) or other_origin or other_source(field)

    return {field: value for field, value in values.items() if differs(field, value)}


def _own_indoor(
    zones: ZoneConfigurationService, db: Any, sport: Sport
) -> ZoneConfiguration | None:
    """The sport's own local indoor HR configuration in effect, else None."""
    current = zones.effective_on(db, HR, sport, indoor=True)
    if (
        current is None
        or current.environment is not Environment.INDOOR
        or current.provenance.provider is not None
    ):
        return None
    return current


def _scaled_threshold(own: float, old: float | None, new: float) -> float:
    """An own indoor LT2 moved along, keeping its relation to the general one."""
    return float(round(own * new / old)) if old else new


def _preview_text(
    environment: Environment | None, limits: list[float], scaled: list[float]
) -> str:
    steps = ", ".join(
        f"Z{index + 1} ≤ {_bpm(before)} → {_bpm(after)}"
        for index, (before, after) in enumerate(zip(limits, scaled, strict=True))
        if round(before) != round(after)
    )
    return f"{_HR_ZONES[environment]} bleiben: {steps}"


def _rescaled_text(rescaled: list[Environment | None]) -> list[str]:
    if len(rescaled) == 2:
        return ["HF-Zonen (auch Indoor) angepasst"]
    return [f"{_HR_ZONES[rescaled[0]]} angepasst"] if rescaled else []


def _batch(value: Any) -> list[dict[str, str]]:
    """The earlier undo batch a receipt holds, its reference fields only."""
    if value is None:
        return []
    fields = change_history.UNDO_REFERENCE_FIELDS
    if not isinstance(value, list) or len(value) > 400:
        raise AppError(400, _INVALID_BATCH)
    if not all(
        isinstance(item, Mapping)
        and all(isinstance(item.get(field), str) for field in fields)
        for item in value
    ):
        raise AppError(400, _INVALID_BATCH)
    return [{field: item[field] for field in fields} for item in value]


class ThresholdChange:
    """Change LT1 and LT2 values of run and ride from today in one transaction.

    ``thresholds_on(sport, day)`` gives the resolved thresholds in effect
    (``lthr``, ``max_hr``, ``ftp``, ``threshold_pace`` in m/s);
    ``easy_cap_bpm(lthr, lt1, estimated)`` the run easy cap in bpm the LT1 rule
    gives; ``stale_runs(db)`` the run units at Garmin whose pushed steps resolve
    differently now; ``export_fields(db)`` the consented Intervals.icu export
    fields, empty when the export is not configured; ``on_change`` the zone
    owner's follow-up (local load and export request), run once after a commit.
    """

    def __init__(
        self,
        database_manager: Any,
        key_values: Any,
        *,
        zones: Callable[[], ZoneConfigurationService],
        first_thresholds: Callable[[], FirstThresholdStore],
        thresholds_on: Callable[[Sport, date], Any],
        today: Callable[[], date],
        easy_cap_bpm: Callable[[float | None, float | None, bool], int | None],
        stale_runs: Callable[[Any], set[str]],
        export_fields: Callable[[Any], frozenset[str]],
        on_change: Callable[[], None],
    ) -> None:
        self._export_fields = export_fields
        self._on_change = on_change
        self._database_manager = database_manager
        self._key_values = key_values
        self._zones = zones
        self._first_thresholds = first_thresholds
        self._thresholds_on = thresholds_on
        self._today = today
        self._easy_cap_bpm = easy_cap_bpm
        self._stale_runs = stale_runs

    def change(
        self,
        db: Any,
        thresholds: Any,
        *,
        lt1_origin: str = ORIGIN_MEASURED,
        threshold_origin: str | None = None,
        estimate: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Store the changed values of ``thresholds`` from today; the receipt.

        ``thresholds``: ``{"run": {"lt1_hr", "lt2_hr", "lt2_pace"}, "ride":
        {"lt1_hr", "lt2_hr", "ftp"}}``, each optional (bpm, s/km, W); a null
        ``lt1_hr`` clears the LT1. ``lt1_origin`` (measured or estimated) and
        ``threshold_origin`` (None by hand, or an adopted estimate's source)
        name where the values come from; ``estimate`` an adopted estimate's
        method and session window. The receipt holds ``changes`` (one undo
        batch), ``text``, ``hints`` and ``previews`` (zones kept until
        "Übernehmen").
        """
        requested = requested_thresholds(thresholds)
        if lt1_origin not in (ORIGIN_MEASURED, ORIGIN_ESTIMATED):
            raise AppError(400, "Unbekannte Herkunft der ersten Schwelle.")
        if threshold_origin is not None and threshold_origin not in THRESHOLD_ORIGINS:
            raise AppError(400, "Unbekannte Herkunft der Schwelle.")
        marks = (threshold_origin, estimate_pairs(estimate))
        runs = Sport.RUN in requested
        runs_before = self._stale_runs(db) if runs else set()
        zones = self._zones()
        results: dict[Sport, _SportResult] = {}
        with change_history.collect_own_changes() as changes:
            for sport, values in requested.items():
                found = self._sport_change(db, zones, sport, values, lt1_origin, marks)
                if found is not None:
                    results[sport] = found
            stale = len(self._stale_runs(db) - runs_before) if runs else 0
        if changes:
            # One run of the zone owner's follow-up after the commit: the local
            # load and the export request.
            self._database_manager.after_commit(self._on_change)
        return self._receipt(
            changes, results, stale, self._export_fields(db), len(requested) > 1
        )

    @staticmethod
    def _receipt(
        changes: list[dict[str, Any]],
        results: Mapping[Sport, _SportResult],
        stale: int,
        consented: frozenset[str],
        both: bool,
    ) -> dict[str, Any]:
        texts = [
            (f"{_SPORT_NAMES[sport]}: " if both else "") + " · ".join(result.parts)
            for sport, result in results.items()
        ]
        if texts and stale:
            texts.append(
                f"{stale} übertragene Einheit{'' if stale == 1 else 'en'} veraltet"
            )
        if any(
            _EXPORT_FIELD[field] in consented
            for result in results.values()
            for field in result.exported
        ):
            texts.append(EXPORT_NOTE)
        return {
            "changes": changes,
            "text": " · ".join(texts),
            "hints": [result.hint for result in results.values() if result.hint],
            "previews": [
                preview for result in results.values() for preview in result.previews
            ],
        }

    def _sport_change(
        self,
        db: Any,
        zones: ZoneConfigurationService,
        sport: Sport,
        values: Mapping[str, float | None],
        lt1_origin: str,
        marks: tuple[str | None, Pairs],
    ) -> _SportResult | None:
        store = self._first_thresholds()
        resolved = self._thresholds_on(sport, self._today())
        lt1 = store.dated(db).on(sport, self._today())
        pace = getattr(resolved, "threshold_pace", None)
        current = {
            LT1: None if lt1 is None else lt1.bpm,
            LT2_HR: getattr(resolved, "lthr", None),
            LT2_PACE: 1000 / pace if pace else None,
            FTP: getattr(resolved, "ftp", None),
        }
        origin = marks[0]

        def other_source(field: str) -> bool:
            """An adopted LT2 value held in effect but not as that local estimate."""
            if origin is None or field == LT1:
                return False
            metric = HR if field == LT2_HR else _MAIN_METRIC[field]
            held = zones.effective_on(db, metric, sport, indoor=False)
            return (
                held is None
                or held.provenance.provider is not None
                or held.threshold_origin != origin
            )

        changed = _changed(values, current, lt1, lt1_origin, other_source)
        if not changed:
            return None
        maximum = getattr(resolved, "max_hr", None)
        if LT2_HR in changed:
            self._check_final(
                db,
                zones,
                sport,
                (changed.get(LT1, current[LT1]), LT1 in changed),
                (current[LT2_HR], changed[LT2_HR], maximum),
            )
        parts, hint, previews = self._write_heart_rate_thresholds(
            db, (zones, store, sport), (current, changed, maximum), lt1_origin, marks
        )
        parts.extend(self._write_main(db, zones, sport, changed, marks))
        if sport is Sport.RUN and {LT1, LT2_HR} & set(changed):
            estimated = lt1_origin == ORIGIN_ESTIMATED if LT1 in changed else None
            lthrs = (current[LT2_HR], changed.get(LT2_HR, current[LT2_HR]))
            new_lt1 = changed.get(LT1, current[LT1])
            parts.extend(self._cap_text(lt1, lthrs, new_lt1, estimated))
        return _SportResult(
            parts,
            hint,
            previews,
            [field for field in changed if field in _EXPORT_FIELD],
        )

    def _write_heart_rate_thresholds(
        self,
        db: Any,
        owners: tuple[ZoneConfigurationService, FirstThresholdStore, Sport],
        values: tuple[
            Mapping[str, float | None], Mapping[str, float | None], float | None
        ],
        lt1_origin: str,
        marks: tuple[str | None, Pairs],
    ) -> tuple[list[str], str, list[dict[str, Any]]]:
        """Store a changed LT1 and LT2 HR; the receipt parts, the LT1 hint and
        the previews of kept zones.

        LT1 goes first when it stays below the LT2 in effect, else LT2, so each
        write passes its own check against the other.
        """
        zones, store, sport = owners
        current, changed, maximum = values
        lthr = current[LT2_HR]
        new_lt1 = changed.get(LT1, current[LT1])
        new_lthr = changed.get(LT2_HR)
        lt1_first = LT1 in changed and (new_lt1 is None or not lthr or new_lt1 < lthr)
        hint = ""
        if lt1_first:
            hint = self._write_lt1(db, store, sport, new_lt1, lt1_origin, marks[1])
        parts: list[str] = []
        previews: list[dict[str, Any]] = []
        if new_lthr is not None:
            moved, previews = self._write_heart_rate(
                db, zones, sport, (lthr, new_lthr, maximum), marks
            )
            parts = [f"LT2 {_bpm(new_lthr)} bpm", *moved]
            if LT1 not in changed:
                hint = lt1_hint(current[LT1], lthr, new_lthr)
        if LT1 in changed and not lt1_first:
            hint = self._write_lt1(db, store, sport, new_lt1, lt1_origin, marks[1])
        if LT1 in changed and new_lthr is not None:
            # Both moved: the hint belongs to the final pair, not to the LT2
            # in effect while the first of them was written.
            hint = "" if new_lt1 is None else share_hint(new_lt1, new_lthr)
        if LT1 in changed:
            parts.insert(0, f"LT1 {_bpm(new_lt1)} bpm" if new_lt1 else "LT1 entfernt")
        return parts, hint, previews

    def _check_final(
        self,
        db: Any,
        zones: ZoneConfigurationService,
        sport: Sport,
        lt1: tuple[float | None, bool],
        lt2: tuple[float | None, float | None, float | None],
    ) -> None:
        """Check the final values once before any write: LT2 below the maximum
        HR, LT1 below LT2 when both change, and LT1 below every threshold HR
        about to be written, an own indoor one scaled along included."""
        final_lt1, lt1_changed = lt1
        old, new, maximum = lt2
        if new is None:
            return
        _check_pair(final_lt1 if lt1_changed else None, new, maximum)
        indoor = _own_indoor(zones, db, sport)
        written = [new]
        if indoor is not None and indoor.threshold:
            written.append(_scaled_threshold(indoor.threshold, old, new))
        if final_lt1 is not None and final_lt1 >= min(written):
            raise AppError(
                400,
                f"Die LSHF muss über der ersten Schwelle ({final_lt1:.0f} bpm) liegen.",
            )

    def _write_lt1(
        self,
        db: Any,
        store: FirstThresholdStore,
        sport: Sport,
        bpm: float | None,
        origin: str,
        pairs: Pairs,
    ) -> str:
        """Store the LT1 from today; the store's hint when the value is unusual."""
        low, high = FIRST_THRESHOLD_BOUNDS
        if bpm is not None and not low <= bpm <= high:
            raise AppError(
                400, f"Die erste Schwelle muss zwischen {low} und {high} bpm liegen."
            )
        saved = store.save_in_transaction(
            db,
            sport,
            None if bpm is None else float(round(bpm)),
            origin,
            estimate=pairs if origin == ORIGIN_ESTIMATED else None,
            notify=False,
        )
        return str(saved["hint"])

    def _write_main(
        self,
        db: Any,
        zones: ZoneConfigurationService,
        sport: Sport,
        changed: Mapping[str, float | None],
        marks: tuple[str | None, Pairs],
    ) -> list[str]:
        """Store a changed LT2 pace or FTP with the zones in effect kept."""
        parts = []
        for field, metric in _MAIN_METRIC.items():
            value = changed.get(field)
            if value is None:
                continue
            threshold = 1000 / value if field == LT2_PACE else value
            base = _base(sport, metric, None, threshold, self._today(), marks)
            current = zones.effective_on(db, metric, sport, indoor=False)
            payload = _kept_limits(zones.default_limits(metric), current, base)
            zones.save_in_transaction(db, local_configuration(payload))
            parts.append(
                f"LT2 {_pace_text(value)}"
                if field == LT2_PACE
                else f"FTP {round(value)} W"
            )
        return parts

    def _cap_text(
        self,
        lt1: FirstThreshold | None,
        lthrs: tuple[float | None, float | None],
        new_lt1: float | None,
        estimated: bool | None,
    ) -> list[str]:
        """'Deckel bleibt X bpm' or 'Deckel a → b bpm' of the run easy cap;
        ``estimated`` None keeps the LT1 in effect's origin."""
        was_estimated = lt1 is not None and lt1.origin == ORIGIN_ESTIMATED
        before = self._easy_cap_bpm(
            lthrs[0], None if lt1 is None else lt1.bpm, was_estimated
        )
        after = self._easy_cap_bpm(
            lthrs[1], new_lt1, was_estimated if estimated is None else estimated
        )
        if before is None or after is None:
            return []
        if before == after:
            return [f"Deckel bleibt {before} bpm"]
        return [f"Deckel {before} → {after} bpm"]

    def _write_heart_rate(
        self,
        db: Any,
        zones: ZoneConfigurationService,
        sport: Sport,
        lt2: tuple[float | None, float, float | None],
        marks: tuple[str | None, Pairs],
    ) -> tuple[list[str], list[dict[str, Any]]]:
        """Store the new LT2 HR in the sport's HR zones and its own indoor ones;
        the receipt parts of rescaled zones and the previews of kept ones."""
        rescaled: list[Environment | None] = []
        previews: list[dict[str, Any]] = []
        for environment in (None, Environment.INDOOR):
            current = (
                zones.effective_on(db, HR, sport, indoor=False)
                if environment is None
                else _own_indoor(zones, db, sport)
            )
            if environment is not None and current is None:
                continue
            kept, preview = self._write_zones(
                db, zones, sport, (environment, current), lt2, marks
            )
            if not kept:
                rescaled.append(environment)
            elif preview is not None:
                previews.append(preview)
        return _rescaled_text(rescaled), previews

    def _write_zones(
        self,
        db: Any,
        zones: ZoneConfigurationService,
        sport: Sport,
        found: tuple[Environment | None, ZoneConfiguration | None],
        lt2: tuple[float | None, float, float | None],
        marks: tuple[str | None, Pairs],
    ) -> tuple[bool, dict[str, Any] | None]:
        """Store one HR configuration; whether its limits were kept, and their
        preview with the new LT2 (None when nothing would change)."""
        environment, current = found
        old, new, maximum = lt2
        reference, threshold, top = old, new, maximum
        if environment is not None and current is not None and current.threshold:
            # An own indoor LT2 keeps its relation to the general one.
            reference = current.threshold
            threshold = _scaled_threshold(current.threshold, old, new)
            top = current.maximum or maximum
            if marks[0] is not None:
                # Moved along with an adopted estimate, its value is not that
                # estimate: it keeps its own origin marks (#4518).
                marks = (current.threshold_origin, current.threshold_estimate)
        base = _base(sport, HR, environment, threshold, self._today(), marks)
        standard = zones.default_limits(HR)
        payload, kept = _heart_rate_payload(standard, current, base, maximum)
        change = zones.save_in_transaction(db, local_configuration(payload))
        if not kept:
            return False, None
        limits = payload["limits"]
        scaled = scaled_limits(limits, reference, threshold, top)
        if change is None or scaled is None or scaled == list(limits):
            return True, None
        name = None if environment is None else environment.value
        self._key_values.set(
            db,
            preview_key(sport.value, name),
            json.dumps({"after_hash": change["after_hash"], "from": reference}),
        )
        return True, {
            "sport": sport.value,
            "environment": name,
            "expected_after_hash": change["after_hash"],
            "text": _preview_text(environment, limits, scaled),
        }

    def adopt_zones(self, db: Any, payload: Any) -> dict[str, Any]:
        """Take the previewed HR limits of one sport and environment over.

        ``payload``: ``sport``, ``environment`` (null or ``indoor``),
        ``expected_after_hash`` (the preview's) and ``changes`` (the receipt's
        undo batch so far). The limits are computed here again from the kept
        configuration; the receipt's ``changes`` are the batch with this change.
        """
        if not isinstance(payload, Mapping):
            raise AppError(400, "Die Zonenübernahme muss ein Objekt sein.")
        sport = next(
            (item for item in SPORT_FIELDS if item.value == payload.get("sport")), None
        )
        environment = payload.get("environment")
        if sport is None or environment not in (None, Environment.INDOOR.value):
            raise AppError(400, "Unbekannte Sportart oder Umgebung.")
        earlier = _batch(payload.get("changes"))
        key = preview_key(sport.value, environment)
        zones = self._zones()
        current, reference = self._previewed(
            db, zones, sport, key, str(payload.get("expected_after_hash") or "")
        )
        limits = self._scaled(sport, current, reference)
        if limits is None:
            raise AppError(409, _STALE_PREVIEW)
        threshold = current.threshold or 0.0
        marks = (current.threshold_origin, current.threshold_estimate)
        base = _base(sport, HR, current.environment, threshold, self._today(), marks)
        own = {"maximum": current.maximum, "garmin_limits": current.garmin_limits}
        with change_history.collect_own_changes() as changes:
            zones.save_in_transaction(
                db, local_configuration({**base, **own, "limits": limits})
            )
        self._key_values.delete(db, key)
        self._database_manager.after_commit(self._on_change)
        return {
            "changes": [*earlier, *changes],
            "text": f"{_HR_ZONES[current.environment]} angepasst",
        }

    def pending_previews(self) -> list[dict[str, Any]]:
        """The kept zone sets still waiting for "Übernehmen", as a receipt's
        ``previews`` name them: recomputed from the stored state exactly as
        ``adopt_zones`` does, and only while that state is valid (#4525). A
        change over MCP leaves its preview here for Zonen & Schwellen."""
        zones = self._zones()
        previews = []
        with self._database_manager.reader() as db:
            for sport in SPORT_FIELDS:
                for environment in (None, Environment.INDOOR.value):
                    key = preview_key(sport.value, environment)
                    try:
                        stored = json.loads(self._key_values.get(db, key) or "{}")
                        current, reference = self._previewed(
                            db, zones, sport, key, str(stored.get("after_hash") or "")
                        )
                    except ValueError, AttributeError, AppError:
                        continue
                    kept = list(current.limits or ())
                    limits = self._scaled(sport, current, reference)
                    if limits is None or limits == kept:
                        continue
                    previews.append(
                        {
                            "sport": sport.value,
                            "environment": environment,
                            "expected_after_hash": stored["after_hash"],
                            "text": _preview_text(current.environment, kept, limits),
                        }
                    )
        return previews

    def _scaled(
        self, sport: Sport, current: ZoneConfiguration, reference: float
    ) -> list[float] | None:
        """The kept limits of ``current`` scaled to its LT2, the top bound at
        the maximum HR."""
        resolved = self._thresholds_on(sport, self._today())
        maximum = current.maximum or getattr(resolved, "max_hr", None)
        return scaled_limits(
            current.limits or (), reference, current.threshold or 0.0, maximum
        )

    def _previewed(
        self,
        db: Any,
        zones: ZoneConfigurationService,
        sport: Sport,
        key: str,
        expected: str,
    ) -> tuple[ZoneConfiguration, float]:
        """The kept configuration of today the preview ``key`` belongs to, and
        the LT2 its limits were set for; 409 once anything changed since."""
        try:
            stored = json.loads(self._key_values.get(db, key) or "{}")
        except ValueError:
            stored = {}
        indoor = key.endswith(Environment.INDOOR.value)
        current = zones.effective_on(db, HR, sport, indoor=indoor)
        if (
            not expected
            or not isinstance(stored, dict)
            or stored.get("after_hash") != expected
            or current is None
            or current.provenance.provider is not None
            or (current.environment is Environment.INDOOR) != indoor
            or current.valid_from != self._today()
            or current.limits is None
        ):
            raise AppError(409, _STALE_PREVIEW)
        _, projection = zones.current(
            db, canonical_domain_store.zone_configuration_key(current)
        )
        if change_history.audit_hash(projection) != expected:
            raise AppError(409, _STALE_PREVIEW)
        return current, float(stored.get("from") or 0)
