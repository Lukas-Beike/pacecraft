"""Intensity, 3-zone time and load of a planned unit, derived at read time."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from typing import Any

from backend.activities.hr_cap import effective_cap
from backend.activities.workout_load import WorkoutEstimate, estimate_workout
from backend.activities.zone_settings import ZoneSettings
from backend.athlete.first_threshold_store import DatedFirstThresholds
from backend.athlete.local_date import iso_date_prefix
from backend.athlete.measurements import number
from backend.canonical.domain_records import ZoneConfiguration
from backend.canonical.records import Observation
from backend.canonical.vocabulary import (
    Environment,
    Sport,
)
from backend.performance.canonical_current import read_zone_thresholds
from backend.performance.canonical_inputs import resolve_reader
from backend.performance.session_zones import lt1_share_on
from backend.planning.sport import planned_sport_environment


def estimate_planned_unit(
    unit: Mapping[str, Any],
    thresholds: ZoneSettings,
    heart_rate_load: Callable[[float, float], float | None] | None = None,
) -> WorkoutEstimate:
    """Estimate a planned unit from its ``description`` workout text.

    The unit's own planned duration is only used when its steps cannot be parsed.
    ``heart_rate_load`` scores heart-rate steps like M6 (#3918).
    """
    seconds = number(unit.get("planned_duration_s"))
    minutes = number(unit.get("duration_minutes"))
    if seconds is None and minutes is not None:
        seconds = minutes * 60
    return estimate_workout(
        str(unit.get("description") or ""),
        planned_sport_environment(unit)[0],
        thresholds,
        fallback_duration_s=seconds,
        heart_rate_load=heart_rate_load,
    )


def resolve_thresholds(
    sport_thresholds: Sequence[Observation],
    zone_configurations: Sequence[ZoneConfiguration],
    sport: Sport,
    environment: Environment,
    day: date | None,
) -> ZoneSettings:
    """Thresholds and zone limits of a sport on ``day``, as the zones read them.

    ``ZoneSettings`` applies the one dated precedence (local configuration, Garmin
    watch zone set, then the source-policy winners ``sport_thresholds``); absolute
    pace targets and the pace limits share its one threshold running speed.
    """
    return ZoneSettings.from_configurations(
        zone_configurations,
        sport,
        environment,
        day,
        fallback=ZoneSettings.from_thresholds(sport_thresholds, sport),
    )


def unit_thresholds(
    unit: Mapping[str, Any],
    sport_thresholds: Sequence[Observation],
    zone_configurations: Sequence[ZoneConfiguration],
) -> ZoneSettings:
    """Current thresholds and zone limits of a unit's sport, as the plan profiles use.

    The threshold running speed comes from the same current thresholds; without
    it absolute pace targets stay unknown.
    """
    sport, environment = planned_sport_environment(unit)
    return resolve_thresholds(
        sport_thresholds, zone_configurations, sport, environment, _unit_day(unit)
    )


def _unit_day(unit: Mapping[str, Any]) -> date | None:
    try:
        return date.fromisoformat(
            iso_date_prefix(unit.get("date") or unit.get("starts_at_local") or "")
        )
    except ValueError:
        return None


def unit_cap(
    unit: Mapping[str, Any],
    lthr: float | None,
    first_thresholds: DatedFirstThresholds | None,
    today: date,
) -> dict[str, Any] | None:
    """The unit's ``effective_cap`` with ``lthr`` and the run LT1 of its day (#4523)."""
    day = _unit_day(unit) or today
    basis = (
        (None, False) if first_thresholds is None else first_thresholds.cap_basis(day)
    )
    return effective_cap(unit, lthr, *basis)


# The unit sport names whose threshold HR an LT1 share is taken of.
_SPORT_NAMES = {Sport.RUN: "Run", Sport.RIDE: "Ride"}


class PlannedUnitEstimator:
    """Estimate planned units with thresholds read once, on first use.

    ``heart_rate_references`` gives the plan checks' load thresholds, whose
    ``heart_rate_load`` scores heart-rate steps like M6, so the Coach's
    session report and the plan checks share one planned load (#3918).
    """

    def __init__(
        self,
        database_manager: Callable[[], Any],
        observation_reader: Callable[[], Any],
        zone_configurations: Callable[[], Sequence[ZoneConfiguration]],
        today: Callable[[], date] = date.today,
        first_thresholds: Callable[[], DatedFirstThresholds | None] = lambda: None,
        heart_rate_references: Callable[[], Any] | None = None,
    ) -> None:
        self._database_manager = database_manager
        # The LT1 of the unit's day and sport moves the heart-rate band split
        # (#3915, #4522); read once with the thresholds.
        self._first_thresholds = first_thresholds
        self._lt1: DatedFirstThresholds | None = None
        self._today = today
        self._observation_reader = observation_reader
        self._read_configurations = zone_configurations
        self._read_references = heart_rate_references
        self._references: Any = None
        self._inputs: (
            tuple[Sequence[Observation], Sequence[ZoneConfiguration]] | None
        ) = None

    def _read_inputs(
        self,
    ) -> tuple[Sequence[Observation], Sequence[ZoneConfiguration]]:
        with self._database_manager().reader() as db:
            thresholds = read_zone_thresholds(
                resolve_reader(self._observation_reader(), db),
                db,
                as_of=self._today(),
            )
        return thresholds, self._read_configurations()

    def __call__(self, unit: Mapping[str, Any]) -> WorkoutEstimate:
        settings = self.thresholds(unit)
        if self._read_references is None:
            return estimate_planned_unit(unit, settings)
        if self._references is None:
            self._references = self._read_references()
        return estimate_planned_unit(
            unit, settings, self._references.heart_rate_load(settings)
        )

    def hr_cap(self, unit: Mapping[str, Any]) -> dict[str, Any] | None:
        """The unit's effective cap on its day (``unit_cap``)."""
        lthr = self.thresholds(unit).lthr
        return unit_cap(unit, lthr, self._lt1, self._today())

    def thresholds(self, unit: Mapping[str, Any]) -> ZoneSettings:
        """The current thresholds of the unit's sport, as its estimate uses.

        The LT1 of the unit's day over that day's threshold HR is the LT1 share
        of the heart-rate bands (``lt1_share_on``, #3915, #4522).
        """
        if self._inputs is None:
            self._inputs = self._read_inputs()
            self._lt1 = self._first_thresholds()
        settings = unit_thresholds(unit, *self._inputs)
        if self._lt1 is None:
            return settings
        inputs = self._inputs
        share = lt1_share_on(
            self._lt1,
            planned_sport_environment(unit)[0],
            _unit_day(unit) or self._today(),
            lambda sport: (
                unit_thresholds({**unit, "sport": _SPORT_NAMES[sport]}, *inputs).lthr
            ),
        )
        return settings if share is None else replace(settings, lt1_share=share)
