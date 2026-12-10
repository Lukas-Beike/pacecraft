"""Map Garmin weigh-ins and daily summaries to canonical observations.

``map_garmin_health`` reads the collected Garmin snapshot: a mapping from section
name to payload, where a payload is one record (a dict) or a list of records.
Mapping is pure and never raises on malformed provider data. Each problem becomes
a ``MappingIssue`` that names the record index and the field only, never the
raw value.

Mapped sections and their canonical kinds:

* ``weight``: WEIGHT (kg) and BODY_FAT (%) of each weigh-in, in any of the shapes
  of ``garmin_weight_walk``. A weigh-in that yields a WEIGHT also yields the
  present, non-zero ``bodyWater`` (%), ``boneMass`` and ``muscleMass`` (kg, in the
  weight's unit), ``visceralFat`` and ``physiqueRating`` (Garmin's ratings),
  ``metabolicAge`` (years) and ``bmi`` (kg/m2) as BODY_WATER, BONE_MASS,
  MUSCLE_MASS, VISCERAL_FAT, PHYSIQUE_RATING, METABOLIC_AGE and BMI, on the
  weight's day and instant, with source record ids ``<kind>:<day>:<index>`` (#4799).
* ``daily_stats``: STEPS, FLOORS, DAILY_ENERGY_TOTAL, DAILY_ENERGY_ACTIVE and
  DAILY_ENERGY_RESTING (kcal, a provider total, never estimated when absent), with
  the aliases of ``backend.providers.garmin_fields``, and STRESS, Garmin's daily mean
  physiological stress on its 0 to 100 scale. Its hydration (HYDRATION_INTAKE,
  HYDRATION_GOAL, SWEAT_LOSS, HYDRATION_ACTIVITY_INTAKE in ml), intensity-minute
  (INTENSITY_MINUTES_MODERATE, _VIGOROUS, _GOAL in min) and whole-day pulse-ox
  blocks (DAYTIME_SPO2 mean and DAYTIME_SPO2_LOWEST, window ``daytime``) map from
  the SDK's flat names or the range endpoint's nested ones (#4798). A 0 or null is
  "not measured". ``jetLag`` is not mapped.

Every other section is ignored without an issue (#4866).

Time rule: observations are dated by ``calendarDate``; ``daily_stats`` uses the
collector's chain calendarDate, summaryDate, date. A weigh-in's day is the first
present of calendarDate, summaryDate, date, timestampGMT or timestamp. Epoch
milliseconds are read as a UTC date. A record with no date of its own inherits its
nearest dated ancestor's day. A present but unreadable ISO date is not inherited: a
record under it with no readable date of its own is reported as invalid. When the
record carries a timestamp (timestampGMT, timestamp, measurementDate or date),
``observed_at`` holds it as an aware datetime (UTC when naive), so consumers can
choose the latest value per day.

Alias precedence: the first present, non-empty name in each field's tuple wins.

Weight units: ``gram``/``grams``/``g`` are divided by 1000, ``kilogram``/
``kilograms``/``kg`` are kept, and any unit containing ``lb`` or ``pound`` is
converted from pounds. A record with no declared unit uses the magnitude guess:
values above 300 are grams. A declared unit is never reinterpreted, and an
unknown or non-text unit is reported as UNKNOWN_VALUE. Weight must lie in 30 to
300 kg and body fat in 2 to 70 percent. Body fat units: ``fraction`` and ``ratio``
are multiplied by 100, ``percent``, ``%`` or no unit are used as they are, and any
other unit is UNKNOWN_VALUE. Body fat percent is rounded to two decimals;
kilograms are kept as converted.

Source kinds: scale weight and body fat, steps and floors are DEVICE_MEASURED. A
weigh-in whose ``sourceType`` is ``MANUAL`` was typed in by the athlete:
PROVIDER_REPORTED, recorded by MANUAL. Garmin's calculations (daily energy) are
PROVIDER_REPORTED. The source record id is ``<section>:<calendarDate>``. Weight
records use ``weight:<day>:<record index>`` and body-fat records use
``body_fat:<day>:<record index>``, because one day can hold several weigh-ins and
a weigh-in and its body-fat value must not share an id.

Plausibility: a value must lie inside ``METRIC_BOUNDS``. Zero is rejected for every
metric except steps, floors, active energy and stress, where Garmin's 0 is a
measured value kept as reported.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, tzinfo
from typing import Final

from backend.canonical.local_time import local_date
from backend.canonical.mapping import (
    IssueReason,
    MappingIssue,
    MappingResult,
    coerce_comma_decimal_number,
    coerce_number,
)
from backend.canonical.records import (
    UNKNOWN_CONTEXT,
    MeasurementContext,
    MetricValue,
    Observation,
    Provenance,
)
from backend.canonical.validation import METRIC_BOUNDS
from backend.canonical.vocabulary import (
    MetricKind,
    ObservationAggregation,
    ProviderId,
    RecordingOrigin,
    SourceKind,
    Sport,
)
from backend.providers.garmin_fields import (
    GARMIN_ACTIVE_KCAL_ALIASES,
    GARMIN_BODY_FAT_ALIASES,
    GARMIN_DATE_ALIASES,
    GARMIN_DAYTIME_SPO2_ALIASES,
    GARMIN_DAYTIME_SPO2_LOWEST_ALIASES,
    GARMIN_FLOORS_ALIASES,
    GARMIN_HYDRATION_ACTIVITY_ALIASES,
    GARMIN_HYDRATION_GOAL_ALIASES,
    GARMIN_HYDRATION_INTAKE_ALIASES,
    GARMIN_INTENSITY_GOAL_ALIASES,
    GARMIN_MODERATE_MINUTES_ALIASES,
    GARMIN_RESTING_KCAL_ALIASES,
    GARMIN_STEPS_ALIASES,
    GARMIN_SWEAT_LOSS_ALIASES,
    GARMIN_TOTAL_KCAL_ALIASES,
    GARMIN_VIGOROUS_MINUTES_ALIASES,
    GARMIN_WEIGHT_UNIT_ALIASES,
    GARMIN_WELLNESS_END_MINUTE,
    flatten_daily_summary,
    wellness_end_minute,
)
from backend.providers.garmin_weight_walk import (
    BODY_FAT_SKIP_KEYS,
    READING_LIST_KEYS,
    WALK_DATE_KEYS,
    WEIGHT_SECTIONS,
    WEIGHT_SKIP_KEYS,
    alnum_key,
    walk_records,
    weight_payload,
)

# Version 12: HRV method, aggregation and window; stress, resting energy, Body
# Battery and the training sections; sleep sections project canonical sleep periods.
# Version 13: the stored performance history projects its dated values.
# Version 14: FTP history range records (``from``/``value``).
# Version 15: observations record their owning raw element, so re-projection
# retires the values a stored element no longer carries (schema version 21).
# Version 16: sleep periods are dated by the record's ``calendarDate``.
# Version 17: running threshold power is FTP for running, manual weigh-ins and the
# history weight are provider-reported, and readiness keeps the morning reading.
# Version 18: night SpO2, lowest SpO2, respiration rate and sleeping heart rate.
# Version 19: the Personal API's HRV ``status`` is a status code, and a Body
# Battery day keyed ``date`` (the SDK's own name) keeps its totals.
# Version 20: the watch heart-rate zones also project zone configurations
# (``garmin_zone_mapping``), dated by the day they were fetched.
# Version 21: one readiness alias order (``score`` first), gear
# ``maximumMeter`` beside ``maximumMeters``, and an endurance ``groupMap`` that
# is a mapping keyed by day or a list of dated entries.
# Version 23: maxmet sport objects are dated by their own ``calendarDate`` (the daily
# range leaves the row undated), so the stored range re-projects every day, today
# included, with its precise value (#2345).
# Version 24: a re-projection keeps the live ingest's value of a natural key two
# sections share (the later retrieval, then the outranking section), so rows an
# earlier re-projection flipped to the history section's value are repaired (#2782).
# Version 25: a day's readiness reading counts as scored only when its score is
# kept, and every reader dates the chosen reading and its level by the day the
# choice used, so a valid reading is no longer hidden or dropped (#2884).
# Version 26: a day summary also maps where its wellness data ends, in minutes
# after the day's local midnight (DAILY_WELLNESS_END, #3530).
# Version 27: only weigh-ins are weights (#3718): the performance-history copy and
# the out-of-window readings of a range answer map none, and each reading of a
# stored weight envelope gets its own walk budget, so older weigh-ins are kept.
# Version 28: the per-day history of the daily training status and the load
# balance maps each day's answer as its base section (#3729).
# Version 29: a weigh-in also maps its body water, bone and muscle mass, visceral
# fat, metabolic age, physique rating and BMI (#4799).
# Version 30: a day summary also maps its hydration, intensity-minute and
# whole-day pulse-ox blocks (#4798).
# Version 31: the hand-logged stress levels map as MANUAL_STRESS (#4801).
MAPPER_VERSION: Final = 31
GARMIN_LABEL: Final = "Garmin Connect"

_DATE_FIELD: Final = "calendarDate"
_DAY_TEXT_LENGTH: Final = 10  # "YYYY-MM-DD"
_DEVICE: Final = SourceKind.DEVICE_MEASURED
_PROVIDER: Final = SourceKind.PROVIDER_REPORTED
_WEIGHT_SOURCE_TYPE: Final = "sourceType"
_MANUAL_WEIGH_IN: Final = "MANUAL"
_GRAMS_PER_KILOGRAM: Final = 1000.0
_GRAM_GUESS_THRESHOLD: Final = 300.0
_KG_PER_POUND: Final = 0.45359237
_GRAM_UNITS: Final = frozenset({"gram", "grams", "g"})
_KILOGRAM_UNITS: Final = frozenset({"kilogram", "kilograms", "kg"})
_WEIGHT: Final = "weight"
# A weigh-in's other measures by their key; a mass key follows the weight's unit (#4799).
_COMPOSITION_KEYS: Final = (
    ("bodyWater", MetricKind.BODY_WATER, False),
    ("boneMass", MetricKind.BONE_MASS, True),
    ("muscleMass", MetricKind.MUSCLE_MASS, True),
    ("visceralFat", MetricKind.VISCERAL_FAT, False),
    ("metabolicAge", MetricKind.METABOLIC_AGE, False),
    ("physiqueRating", MetricKind.PHYSIQUE_RATING, False),
    ("bmi", MetricKind.BMI, False),
)
_WEIGHT_KEYS: Final = ("weightKg", "weight_kg", "weight")
_WEIGHT_UNIT_KEYS: Final = GARMIN_WEIGHT_UNIT_ALIASES
_WEIGHT_VALUE_KEYS: Final = ("weightKg", "weight_kg", "weight", "value")
_WEIGHT_MIN_KG: Final = 30.0
_WEIGHT_MAX_KG: Final = 300.0
_BODY_FAT_KEYS: Final = GARMIN_BODY_FAT_ALIASES
_BODY_FAT_UNIT_KEYS: Final = ("bodyFatUnit", "bodyFatUnitKey")
_BODY_FAT_INNER_UNIT_KEYS: Final = ("unitKey", "unit", "bodyFatUnit")
_BODY_FAT_VALUE_KEYS: Final = ("value", "val", "amount")
_BODY_FAT_MIN_PERCENT: Final = 2.0
_BODY_FAT_MAX_PERCENT: Final = 70.0
_WALK_TIMESTAMP_KEYS: Final = ("timestampGMT", "timestamp", "measurementDate", "date")
_EPOCH_MS_THRESHOLD: Final = 100_000_000_000
_TEXT_DATE: Final = re.compile(r"\d{4}-\d{2}-\d{2}")
_TEXT_DATETIME: Final = re.compile(r"\d{4}-\d{2}-\d{2}[T ].+")
# The legacy daily-stats reader's walk limits.
_DAILY_STATS_VISIT_LIMIT: Final = 2000
_DAILY_STATS_LIST_LIMIT: Final = 500
_LATEST_WEIGHT_KEYS: Final = frozenset({"latestWeight"})
_STRESS_ALIASES: Final = ("averageStressLevel",)
_DAYTIME_CONTEXT: Final = MeasurementContext(window="daytime")
_UNSET_WHEN_ZERO: Final = frozenset(
    {
        # The day summary's hydration, intensity-minute and daytime pulse-ox
        # blocks (#4798) report 0 when nothing was measured.
        MetricKind.HYDRATION_INTAKE,
        MetricKind.HYDRATION_GOAL,
        MetricKind.SWEAT_LOSS,
        MetricKind.HYDRATION_ACTIVITY_INTAKE,
        MetricKind.INTENSITY_MINUTES_MODERATE,
        MetricKind.INTENSITY_MINUTES_VIGOROUS,
        MetricKind.INTENSITY_MINUTES_GOAL,
        MetricKind.DAYTIME_SPO2,
        MetricKind.DAYTIME_SPO2_LOWEST,
    }
)
_DAILY_STATS: Final = "daily_stats"
# Counts that are real measurements at zero, such as a rest day without steps.
_ZERO_ALLOWED: Final = frozenset(
    {
        MetricKind.STEPS,
        MetricKind.FLOORS,
        MetricKind.DAILY_ENERGY_ACTIVE,
        MetricKind.STRESS,
    }
)


@dataclass(frozen=True, slots=True)
class _InvalidDay:
    """A date field that was present but unreadable.

    Nested weight records inherit it, as the legacy reader inherits its garbage
    day key, so they are not emitted under an outer record's day.
    """


_INVALID_DAY: Final = _InvalidDay()
type _Day = date | _InvalidDay | None


@dataclass(frozen=True, slots=True)
class _Field:
    """One numeric field. ``names`` are aliases in precedence order."""

    names: tuple[str, ...]
    kind: MetricKind
    source_kind: SourceKind
    sport: Sport | None = None
    whole: bool = False
    method: str | None = None
    aggregation: ObservationAggregation | None = None
    context: MeasurementContext = UNKNOWN_CONTEXT


@dataclass(frozen=True, slots=True)
class _Group:
    """Fields read from the record itself (``key`` None) or from a nested object."""

    key: str | None
    fields: tuple[_Field, ...]


@dataclass(frozen=True, slots=True)
class _Entry:
    """Where one record's observations come from."""

    ref: str
    day: date
    record_id: str
    observed_at: datetime | None = None


_MEAN: Final = ObservationAggregation.MEAN
_MINIMUM: Final = ObservationAggregation.MINIMUM

_GROUPED_SECTIONS: Final[Mapping[str, tuple[_Group, ...]]] = {
    _DAILY_STATS: (
        _Group(
            None,
            (
                _Field(GARMIN_STEPS_ALIASES, MetricKind.STEPS, _DEVICE, whole=True),
                _Field(GARMIN_FLOORS_ALIASES, MetricKind.FLOORS, _DEVICE, whole=True),
                _Field(
                    GARMIN_TOTAL_KCAL_ALIASES, MetricKind.DAILY_ENERGY_TOTAL, _PROVIDER
                ),
                _Field(
                    GARMIN_ACTIVE_KCAL_ALIASES,
                    MetricKind.DAILY_ENERGY_ACTIVE,
                    _PROVIDER,
                ),
                _Field(
                    (GARMIN_WELLNESS_END_MINUTE,),
                    MetricKind.DAILY_WELLNESS_END,
                    _PROVIDER,
                    whole=True,
                ),
                _Field(
                    GARMIN_RESTING_KCAL_ALIASES,
                    MetricKind.DAILY_ENERGY_RESTING,
                    _PROVIDER,
                    aggregation=ObservationAggregation.TOTAL,
                ),
                _Field(
                    _STRESS_ALIASES,
                    MetricKind.STRESS,
                    _PROVIDER,
                    aggregation=ObservationAggregation.MEAN,
                ),
                *(
                    _Field(names, kind, _PROVIDER, aggregation=aggregation)
                    for names, kind, aggregation in (
                        (
                            GARMIN_HYDRATION_INTAKE_ALIASES,
                            MetricKind.HYDRATION_INTAKE,
                            ObservationAggregation.TOTAL,
                        ),
                        (
                            GARMIN_HYDRATION_GOAL_ALIASES,
                            MetricKind.HYDRATION_GOAL,
                            None,
                        ),
                        (
                            GARMIN_SWEAT_LOSS_ALIASES,
                            MetricKind.SWEAT_LOSS,
                            ObservationAggregation.TOTAL,
                        ),
                        (
                            GARMIN_HYDRATION_ACTIVITY_ALIASES,
                            MetricKind.HYDRATION_ACTIVITY_INTAKE,
                            ObservationAggregation.TOTAL,
                        ),
                        (
                            GARMIN_MODERATE_MINUTES_ALIASES,
                            MetricKind.INTENSITY_MINUTES_MODERATE,
                            ObservationAggregation.TOTAL,
                        ),
                        (
                            GARMIN_VIGOROUS_MINUTES_ALIASES,
                            MetricKind.INTENSITY_MINUTES_VIGOROUS,
                            ObservationAggregation.TOTAL,
                        ),
                        (
                            GARMIN_INTENSITY_GOAL_ALIASES,
                            MetricKind.INTENSITY_MINUTES_GOAL,
                            None,
                        ),
                    )
                ),
                # The whole-day pulse ox covers another window than the night
                # values: its own kinds, never SPO2 / SPO2_LOWEST.
                _Field(
                    GARMIN_DAYTIME_SPO2_ALIASES,
                    MetricKind.DAYTIME_SPO2,
                    _DEVICE,
                    aggregation=_MEAN,
                    context=_DAYTIME_CONTEXT,
                ),
                _Field(
                    GARMIN_DAYTIME_SPO2_LOWEST_ALIASES,
                    MetricKind.DAYTIME_SPO2_LOWEST,
                    _DEVICE,
                    aggregation=_MINIMUM,
                    context=_DAYTIME_CONTEXT,
                ),
            ),
        ),
    ),
}


_SECTION_ORDER: Final = (_WEIGHT, _DAILY_STATS)
# Public name for the canonical plan, which keeps one raw record per section.
GARMIN_HEALTH_SECTION_NAMES: Final = _SECTION_ORDER


def _named_value(
    record: Mapping[str, object], names: tuple[str, ...]
) -> tuple[str, object] | None:
    """Return the first present, non-empty alias with its name, or None."""
    for name in names:
        value = record.get(name)
        if value is not None and value != "":
            return name, value
    return None


def _first_value(record: Mapping[str, object], names: tuple[str, ...]) -> object | None:
    """Return the first present, non-empty alias, or None when none is present."""
    named = _named_value(record, names)
    return None if named is None else named[1]


def _parse_day(text: object) -> date | None:
    """Parse a strict ``YYYY-MM-DD`` calendar date, or return None."""
    if not isinstance(text, str) or len(text) != _DAY_TEXT_LENGTH:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _entry(
    name: str,
    ref: str,
    day: date,
    suffix: str | None = None,
    observed_at: datetime | None = None,
    *,
    index: int | None = None,
) -> _Entry:
    base = f"{name}:{day.isoformat()}"
    if index is not None:
        base = f"{base}:{index}"
    record_id = base if suffix is None else f"{base}:{suffix}"
    return _Entry(ref, day, record_id, observed_at)


def _iso_day(text: str) -> date | None:
    """Calendar date of a date or datetime string, read as the legacy reader does."""
    value = text.replace("Z", "+00:00").strip()
    try:
        if _TEXT_DATE.fullmatch(value):
            return date.fromisoformat(value)
        if _TEXT_DATETIME.fullmatch(value):
            return datetime.fromisoformat(value).date()
    except ValueError:
        return None
    return None


def _epoch_day(milliseconds: float) -> date | None:
    try:
        return datetime.fromtimestamp(float(milliseconds) / 1000, UTC).date()
    except OverflowError, OSError, ValueError:
        return None


def _raw_day(raw: object) -> _Day:
    """Day of one date field. None means the field gives no day and is inherited."""
    if isinstance(raw, int | float) and raw > _EPOCH_MS_THRESHOLD:
        return _epoch_day(raw)
    day = _iso_day(str(raw))
    return _INVALID_DAY if day is None else day


def _own_day(record: Mapping[str, object]) -> _Day:
    """Day of a record's own date field, or None when it gives none to inherit."""
    raw = _first_value(record, WALK_DATE_KEYS)
    return None if raw is None else _raw_day(raw)


def _observed_at(record: Mapping[str, object]) -> datetime | None:
    """Aware timestamp of a weight record, or None when it has none."""
    raw = _first_value(record, _WALK_TIMESTAMP_KEYS)
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int | float):
        scale = 1000 if raw > _EPOCH_MS_THRESHOLD else 1
        try:
            return datetime.fromtimestamp(float(raw) / scale, UTC)
        except OverflowError, OSError, ValueError:
            return None
    if isinstance(raw, str) and len(raw.strip()) > _DAY_TEXT_LENGTH:
        try:
            parsed = datetime.fromisoformat(raw.strip())
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


def _decimal(value: object) -> float | None:
    """Finite number from a number or text, with a comma accepted as decimal."""
    return coerce_comma_decimal_number(value)


def _weight_number(value: object) -> float | None:
    """Finite weight number without losing precision during unit conversion."""
    return _decimal(value)


def _is_blank_unit(unit: object) -> bool:
    """True when no unit is declared: empty, falsy, or whitespace-only text."""
    return not unit or (isinstance(unit, str) and not unit.strip())


def _weight_kg(number: float, unit: object) -> float | None:
    """Kilograms for a weight in its declared unit, or None when the unit is unknown."""
    if _is_blank_unit(unit):
        return (
            number / _GRAMS_PER_KILOGRAM if number > _GRAM_GUESS_THRESHOLD else number
        )
    if not isinstance(unit, str):
        return None
    key = alnum_key(unit)
    if "lb" in key or "pound" in key:
        return number * _KG_PER_POUND
    if key in _GRAM_UNITS:
        return number / _GRAMS_PER_KILOGRAM
    if key in _KILOGRAM_UNITS:
        return number
    return None


def _body_fat_percent(number: float, unit: object) -> float | None:
    """Percent for a body-fat value in its declared unit, or None when unknown."""
    if _is_blank_unit(unit):
        return number
    if not isinstance(unit, str):
        return None
    key = alnum_key(unit)
    if "fraction" in key or "ratio" in key:
        return number * 100
    if "percent" in key or "%" in unit:
        return number
    return None


def _measure(
    record: Mapping[str, object],
    keys: tuple[str, ...],
    unit_keys: tuple[str, ...],
    inner_unit_keys: tuple[str, ...],
    inner_value_keys: tuple[str, ...],
) -> tuple[str, object, object] | None:
    """Return (field, raw value, unit) for one measure, unwrapping a nested object.

    The unit of a nested object takes precedence over the record's own unit, as in
    the legacy ``or`` chain. A nested object without a value yields None.
    """
    named = _named_value(record, keys)
    if named is None:
        return None
    field, raw = named
    unit = _first_value(record, unit_keys)
    if isinstance(raw, Mapping):
        inner = _named_value(raw, inner_value_keys)
        if inner is None:
            return None
        unit = _first_value(raw, inner_unit_keys) or unit
        field = f"{field}.{inner[0]}"
        raw = inner[1]
    return field, raw, unit


def _with_wellness_end(
    name: str, record: Mapping[str, object], day: date, zone: tzinfo
) -> Mapping[str, object]:
    """A day summary with its wellness end time as minutes after the day's
    local midnight in the profile's ``zone``, which the daily stats group maps
    (#3530)."""
    if name != _DAILY_STATS:
        return record
    minute = wellness_end_minute(record, day, zone)
    return record if minute is None else {**record, GARMIN_WELLNESS_END_MINUTE: minute}


def _field_value(field: _Field, number: float | None) -> float | None:
    """Return a grouped field's value as stored, or None when it is unset.

    Whole fields are rounded, and a 0 in a block that reports 0 for "not
    measured" is unset.
    """
    if number is None or (number == 0 and field.kind in _UNSET_WHEN_ZERO):
        return None
    return float(round(number)) if field.whole else number


def _within_bounds(kind: MetricKind, number: float) -> bool:
    lower, upper = METRIC_BOUNDS[kind]
    if kind in _ZERO_ALLOWED:
        # Garmin's 0 is a measured value here; the legacy readers keep it.
        return lower <= number <= upper
    return 0 < number and lower <= number <= upper


def _daily_stats_records(payload: object) -> object:
    """Replace undated wrappers by their dated records, as the legacy daily reader.

    A dated record, or an undated one without dated records inside, stays as it is,
    so its issues keep their reference.
    """
    if isinstance(payload, Mapping):
        return _dated_descendants(payload) or payload
    if not isinstance(payload, list):
        return payload
    records: list[object] = []
    for item in payload:
        nested = _dated_descendants(item) if isinstance(item, Mapping) else []
        records.extend(nested or [item])
    return records


def _dated_descendants(record: Mapping[str, object]) -> list[Mapping[str, object]]:
    """Dated mappings inside an undated record, in document order; [] if dated."""
    if _named_value(record, GARMIN_DATE_ALIASES) is not None:
        return []
    found: list[Mapping[str, object]] = []
    stack: list[object] = list(reversed(list(record.values())))
    visited = 0
    while stack and visited < _DAILY_STATS_VISIT_LIMIT:
        item = stack.pop()
        visited += 1
        if isinstance(item, Mapping):
            if _named_value(item, GARMIN_DATE_ALIASES) is not None:
                found.append(item)
            else:
                stack.extend(reversed(list(item.values())))
        elif isinstance(item, list):
            stack.extend(reversed(item[:_DAILY_STATS_LIST_LIMIT]))
    return found


class _WeightWalk:
    """Searches a weight payload for weight or body-fat records, as the legacy reader.

    Each record the shared walk yields is a candidate. Traversal order, the depth,
    visit and list limits, and the skipped min, max and delta keys come from
    ``garmin_weight_walk``, the walk of the retired legacy reader. A weight record
    takes the index of the list item it sits under, when there is one, which keeps
    the legacy reader's order for latest-per-day selection.
    """

    def __init__(self, mapping: _HealthMapping, *, body_fat: bool) -> None:
        self._mapping = mapping
        self._body_fat = body_fat
        self._skip = BODY_FAT_SKIP_KEYS if body_fat else WEIGHT_SKIP_KEYS

    def run(self, payload: object) -> None:
        for walked in walk_records(
            payload,
            skip_keys=self._skip,
            resolve_day=_own_day,
            marker_keys=_LATEST_WEIGHT_KEYS,
            list_keys=READING_LIST_KEYS,
        ):
            if self._body_fat:
                self._body_fat_candidate(walked.record, walked.day, walked.ordinal)
            else:
                index = (
                    walked.ordinal if walked.list_index is None else walked.list_index
                )
                self._weight_candidate(walked.record, walked.day, index, walked.marked)

    def _weight_candidate(
        self,
        record: Mapping[str, object],
        day: _Day,
        index: int,
        default_gram: bool,
    ) -> None:
        measure = _measure(
            record,
            _WEIGHT_KEYS,
            _WEIGHT_UNIT_KEYS,
            _WEIGHT_UNIT_KEYS,
            _WEIGHT_VALUE_KEYS,
        )
        ref = f"{_WEIGHT}[{index}]"
        if measure is None:
            # A weight object with no value still reports a bad date on its record.
            if _named_value(record, _WEIGHT_KEYS) is not None:
                self._record_day(day, ref, report=True)
            return
        field, raw, unit = measure
        if not unit and (default_gram or "." in field):
            unit = "gram"
        record_day = self._record_day(day, ref, report=True)
        if record_day is None:
            return
        number = _weight_number(raw)
        if number is None:
            self._mapping.issue(ref, field, IssueReason.INVALID_NUMBER)
            return
        kilograms = _weight_kg(number, unit)
        if kilograms is None:
            self._mapping.issue(ref, field, IssueReason.UNKNOWN_VALUE)
            return
        if not _WEIGHT_MIN_KG <= kilograms <= _WEIGHT_MAX_KG:
            self._mapping.issue(ref, field, IssueReason.OUT_OF_RANGE)
            return
        self._emit(
            record,
            record_day,
            index,
            ref,
            field,
            MetricKind.WEIGHT,
            kilograms,
        )
        self._composition(record, record_day, index, ref, unit)

    def _composition(
        self,
        record: Mapping[str, object],
        day: date,
        index: int,
        ref: str,
        unit: object,
    ) -> None:
        """The weigh-in's body water, bone and muscle mass, visceral fat,
        metabolic age, physique rating and BMI; an unset or zero value is no
        measure (#4799)."""
        for key, kind, mass in _COMPOSITION_KEYS:
            raw = record.get(key)
            if raw is None or raw == "" or raw == 0:
                continue
            number = _decimal(raw)
            if number is not None and mass:
                number = _weight_kg(number, unit)
            if number is None:
                self._mapping.issue(ref, key, IssueReason.INVALID_NUMBER)
            elif number:
                self._emit(record, day, index, ref, key, kind, round(number, 3))

    def _body_fat_candidate(
        self, record: Mapping[str, object], day: _Day, index: int
    ) -> None:
        measure = _measure(
            record,
            _BODY_FAT_KEYS,
            _BODY_FAT_UNIT_KEYS,
            _BODY_FAT_INNER_UNIT_KEYS,
            _BODY_FAT_VALUE_KEYS,
        )
        if measure is None:
            return
        ref = f"{_WEIGHT}[{index}]"
        field, raw, unit = measure
        # A record that also carries a weight reports its date problems once,
        # through the weight walk.
        report = _named_value(record, _WEIGHT_KEYS) is None
        record_day = self._record_day(day, ref, report=report)
        if record_day is None:
            return
        number = _decimal(raw)
        if number is None:
            self._mapping.issue(ref, field, IssueReason.INVALID_NUMBER)
            return
        percent = _body_fat_percent(number, unit)
        if percent is None:
            self._mapping.issue(ref, field, IssueReason.UNKNOWN_VALUE)
            return
        if not _BODY_FAT_MIN_PERCENT <= percent <= _BODY_FAT_MAX_PERCENT:
            self._mapping.issue(ref, field, IssueReason.OUT_OF_RANGE)
            return
        self._emit(
            record,
            record_day,
            index,
            ref,
            field,
            MetricKind.BODY_FAT,
            round(percent, 2),
        )

    def _record_day(self, day: _Day, ref: str, *, report: bool) -> date | None:
        if isinstance(day, date):
            return day
        if report:
            reason = IssueReason.MISSING if day is None else IssueReason.INVALID_TYPE
            self._mapping.issue(ref, _DATE_FIELD, reason)
        return None

    def _emit(
        self,
        record: Mapping[str, object],
        day: date,
        index: int,
        ref: str,
        field: str,
        kind: MetricKind,
        number: float,
    ) -> None:
        prefix = _WEIGHT if kind is MetricKind.WEIGHT else kind.value
        entry = _entry(prefix, ref, day, str(index), observed_at=_observed_at(record))
        if _manual_weigh_in(record):
            self._mapping.emit(
                entry,
                kind,
                number,
                field,
                _PROVIDER,
                recorded_by=RecordingOrigin.MANUAL,
            )
        else:
            self._mapping.emit(entry, kind, number, field, _DEVICE)


def _manual_weigh_in(record: Mapping[str, object]) -> bool:
    source = record.get(_WEIGHT_SOURCE_TYPE)
    return isinstance(source, str) and source.upper() == _MANUAL_WEIGH_IN


class _HealthMapping:
    """Collects the observations and issues of one ``map_garmin_health`` call."""

    def __init__(self, zone: tzinfo, retrieved_at: datetime) -> None:
        self._zone = zone
        self._retrieved_at = retrieved_at
        self._sync_day = local_date(retrieved_at, zone)
        self.observations: list[Observation] = []
        self.issues: list[MappingIssue] = []

    def map_sections(self, sections: object) -> None:
        if not isinstance(sections, Mapping):
            self.issue(None, "sections", IssueReason.INVALID_TYPE)
            return
        for name in _SECTION_ORDER:
            if name == _WEIGHT:
                self._map_weight(sections)
            elif name in sections:
                self._map_section(name, sections[name])

    def _map_section(self, name: str, payload: object) -> None:
        if payload is None:
            return
        groups = _GROUPED_SECTIONS[name]
        self._map_grouped(name, _daily_stats_records(payload), groups)

    def _map_grouped(
        self, name: str, payload: object, groups: tuple[_Group, ...]
    ) -> None:
        for ref, record, index in self._records(name, payload):
            record = flatten_daily_summary(record)
            # The collector's own date chain: calendarDate, summaryDate, date.
            day = self._record_day(record, ref, date_keys=GARMIN_DATE_ALIASES)
            if day is not None:
                record = _with_wellness_end(name, record, day, self._zone)
                for group in groups:
                    self._map_group(name, record, group, ref, day, index=index)

    def _map_weight(self, sections: Mapping[str, object]) -> None:
        payload = self._weight_records(weight_payload(sections))
        _WeightWalk(self, body_fat=False).run(payload)
        _WeightWalk(self, body_fat=True).run(payload)

    def _weight_records(self, payload: object) -> object:
        """Drop scalar weight entries with an issue; the walk reads the rest."""
        if isinstance(payload, list):
            kept: list[object] = []
            for index, item in enumerate(payload):
                if isinstance(item, Mapping | list):
                    kept.append(item)
                elif item:
                    self.issue(f"{_WEIGHT}[{index}]", _WEIGHT, IssueReason.INVALID_TYPE)
            return kept
        if payload and not isinstance(payload, Mapping):
            self.issue(None, _WEIGHT, IssueReason.INVALID_TYPE)
            return None
        return payload

    def _map_group(
        self,
        name: str,
        record: Mapping[str, object],
        group: _Group,
        ref: str,
        day: date,
        *,
        index: int | None = None,
    ) -> None:
        source: object = record if group.key is None else record.get(group.key)
        if source is None:
            return
        if not isinstance(source, Mapping):
            self.issue(ref, group.key or name, IssueReason.INVALID_TYPE)
            return
        entry = _entry(name, ref, day, group.key, index=index)
        for field in group.fields:
            number = _field_value(field, self._number(source, field.names, ref))
            if number is not None:
                self.emit(
                    entry,
                    field.kind,
                    number,
                    field.names[0],
                    field.source_kind,
                    field.sport,
                    method=field.method,
                    aggregation=field.aggregation,
                    context=field.context,
                )

    def _records(
        self, name: str, payload: object, *, report: bool = True
    ) -> list[tuple[str, Mapping[str, object], int | None]]:
        """Return the mapping records of a section; ``report`` adds type issues.

        A second pass over a section already walked passes ``report=False``, so
        one malformed element counts once.
        """
        items: object = [payload] if isinstance(payload, Mapping) else payload
        if not isinstance(items, list):
            if report:
                self.issue(None, name, IssueReason.INVALID_TYPE)
            return []
        rows: list[tuple[str, Mapping[str, object], int | None]] = []
        for index, item in enumerate(items):
            ref = f"{name}[{index}]"
            if isinstance(item, Mapping):
                rows.append((ref, item, index if isinstance(payload, list) else None))
            elif report:
                self.issue(ref, name, IssueReason.INVALID_TYPE)
        return rows

    def _record_day(
        self,
        record: Mapping[str, object],
        ref: str,
        *,
        date_keys: tuple[str, ...] = (_DATE_FIELD,),
    ) -> date | None:
        named = _named_value(record, date_keys)
        if named is None:
            self.issue(ref, date_keys[0], IssueReason.MISSING)
            return None
        day = _parse_day(named[1])
        if day is None:
            self.issue(ref, named[0], IssueReason.INVALID_TYPE)
        return day

    def _number(
        self, record: Mapping[str, object], names: tuple[str, ...], ref: str
    ) -> float | None:
        raw = _first_value(record, names)
        if raw is None:
            return None
        number = coerce_number(raw)
        if number is None:
            self.issue(ref, names[0], IssueReason.INVALID_NUMBER)
        return number

    def emit(
        self,
        entry: _Entry,
        kind: MetricKind,
        number: float,
        field: str,
        source_kind: SourceKind,
        sport: Sport | None = None,
        *,
        method: str | None = None,
        aggregation: ObservationAggregation | None = None,
        context: MeasurementContext = UNKNOWN_CONTEXT,
        recorded_by: RecordingOrigin = RecordingOrigin.GARMIN,
    ) -> None:
        if not _within_bounds(kind, number):
            self.issue(entry.ref, field, IssueReason.OUT_OF_RANGE)
            return
        provenance = Provenance(
            provider=ProviderId.GARMIN,
            source_kind=source_kind,
            source_record_id=entry.record_id,
            recorded_by=recorded_by,
            retrieved_at=self._retrieved_at,
            label=GARMIN_LABEL,
            context=context,
        )
        self.observations.append(
            Observation(
                kind=kind,
                value=MetricValue(number, kind.unit),
                observed_on=entry.day,
                observed_at=entry.observed_at,
                provenance=provenance,
                sport=sport,
                method=method,
                aggregation=aggregation,
            )
        )

    def issue(self, record_ref: str | None, field: str, reason: IssueReason) -> None:
        self.issues.append(MappingIssue(record_ref, field, reason))


def weigh_in_days(sections: Mapping[str, object], retrieved_at: datetime) -> set[str]:
    """The ISO days of the weigh-ins in ``sections``' weight answer (#3718)."""
    return {
        o.observed_on.isoformat()
        for o in map_garmin_health(
            {name: sections[name] for name in WEIGHT_SECTIONS if name in sections},
            zone=UTC,
            retrieved_at=retrieved_at,
        ).records
        if o.kind is MetricKind.WEIGHT
    }


def map_garmin_health(
    sections: object, *, zone: tzinfo, retrieved_at: datetime
) -> MappingResult[Observation]:
    """Map the Garmin health sections of one snapshot to observations.

    ``zone`` is the athlete's zone, used to date ``running_threshold`` by the sync
    day. ``retrieved_at`` must be timezone-aware; a naive value is a programming
    error and raises ValueError. A non-mapping ``sections`` value yields an empty
    result with one INVALID_TYPE issue.
    """
    if retrieved_at.utcoffset() is None:
        raise ValueError("retrieved_at must be timezone-aware")
    mapping = _HealthMapping(zone, retrieved_at)
    mapping.map_sections(sections)
    return MappingResult(
        records=tuple(mapping.observations), issues=tuple(mapping.issues)
    )
