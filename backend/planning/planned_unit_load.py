"""Intensity, 3-zone time and load of a planned unit, derived at read time."""

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from functools import partial
from typing import Any, Final

from backend.activities.hr_cap import effective_cap
from backend.activities.workout_load import WorkoutEstimate, estimate_workout
from backend.activities.zone_settings import (
    LT1_OWN_SESSIONS,
    ZoneSettings,
    own_lt1_share,
)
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
from backend.performance.context import lt1_inputs
from backend.performance.current_metrics import first_thresholds
from backend.performance.pace_at_hr import LT1_DAYS, output_at_heart_rate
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


def own_output_share(
    sport: Sport,
    day: date,
    lt1: DatedFirstThresholds,
    zones: Mapping[Sport, ZoneSettings],
    records: Sequence[Mapping[str, Any]],
) -> float | None:
    """The own LT1 pace (run) or power (ride) of ``day`` as a share of its LT2 (#4526).

    ``first_thresholds`` with the LT1 heart rate of ``day`` and the sessions up
    to it, as the LT1 history chart dates them; ``zones`` are the run and ride
    thresholds of the unit's day. None without an own value or with an
    implausible share (``own_lt1_share``): the fixed share applies.
    """
    run, ride = zones[Sport.RUN], zones[Sport.RIDE]
    pace = run.threshold_pace
    metrics = {
        "run_threshold_hr_bpm": {"value": run.lthr},
        "bike_threshold_hr_bpm": {"value": ride.lthr},
        "run_threshold_pace_seconds_per_km": {"value": 1000 / pace if pace else None},
        "cycling_ftp_watts": {"value": ride.ftp},
    }
    bpm, origin, own_ride = lt1_inputs(lt1, day)
    values = first_thresholds(
        metrics,
        bpm,
        origin,
        partial(output_at_heart_rate, records, today=day),
        own_ride,
    )
    if sport is Sport.RUN:
        found = values.get("run", {})
        if found.get("pace_origin") == LT1_OWN_SESSIONS:
            return own_lt1_share(1000 / found["pace_seconds_per_km"], pace)
    if sport is Sport.RIDE:
        found = values.get("ride", {})
        if found.get("power_origin") == LT1_OWN_SESSIONS:
            return own_lt1_share(found["watts"], ride.ftp)
    return None


# The unit sport names whose threshold HR an LT1 share is taken of.
_SPORT_NAMES = {Sport.RUN: "Run", Sport.RIDE: "Ride"}
# The longest session window the own LT1 output reads, the longest curve
# window: an older planned unit keeps the fixed share (#4526).
OWN_OUTPUT_MAX_DAYS: Final = 90
_LOGGER = logging.getLogger("intervals_coach")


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
        session_records: Callable[[int], Sequence[Mapping[str, Any]]] | None = None,
    ) -> None:
        self._database_manager = database_manager
        # The session records of the last ``days`` with their curves: the own LT1
        # pace and power move the power and pace band split (#4526).
        self._session_records = session_records
        self._records: tuple[int, Sequence[Mapping[str, Any]]] | None = None
        self._shares: dict[tuple[Sport, date], float | None] = {}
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
        output = self.output_share(planned_sport_environment(unit)[0], _unit_day(unit))
        if output is not None:
            settings = replace(settings, lt1_output_share=output)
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
        of the heart-rate bands (``lt1_share_on``, #3915, #4522). The own LT1
        pace or power is no part of it: only the estimate reads sessions.
        """
        settings = unit_thresholds(unit, *self._read_once())
        sport, environment = planned_sport_environment(unit)
        share = self.lt1_share(sport, environment, _unit_day(unit))
        return settings if share is None else replace(settings, lt1_share=share)

    def lt1_share(
        self, sport: Sport, environment: Environment, day: date | None
    ) -> float | None:
        """The LT1 share of the heart-rate bands of ``sport`` on ``day``.

        The one source of the distribution and the plan checks (#4578): the
        LT1 of the day over that day's threshold HR (``lt1_share_on``).
        """
        inputs = self._read_once()
        if self._lt1 is None:
            return None
        return lt1_share_on(
            self._lt1,
            sport,
            day or self._today(),
            lambda of: resolve_thresholds(*inputs, of, environment, day).lthr,
        )

    def _read_once(
        self,
    ) -> tuple[Sequence[Observation], Sequence[ZoneConfiguration]]:
        if self._inputs is None:
            self._inputs = self._read_inputs()
            self._lt1 = self._first_thresholds()
        return self._inputs

    def output_share(self, sport: Sport, day: date | None) -> float | None:
        """The own LT1 pace or power share of a planned unit on ``day`` (#4526).

        Only with ``session_records`` (the plan checks, brief and distribution):
        the sessions dated up to that day, a future day's up to today. The
        outdoor sessions against the outdoor thresholds of ``day``, else the
        indoor ones against the indoor thresholds, so a share never mixes an
        outdoor value with an indoor threshold. A unit more than
        ``OWN_OUTPUT_MAX_DAYS`` back, a failed read or no own value: None,
        the fixed share.
        """
        if self._session_records is None or sport not in _SPORT_NAMES:
            return None
        today = self._today()
        day = day or today
        dated = min(day, today)
        days = LT1_DAYS + (today - dated).days
        if days > OWN_OUTPUT_MAX_DAYS:
            return None
        key = (sport, day)
        if key not in self._shares:
            inputs = self._read_once()
            records = self._records_since(days)
            share = None
            for environment in ("outdoor", "indoor"):
                zones = {
                    of: unit_thresholds(
                        {
                            "sport": name,
                            "environment": environment,
                            "date": day.isoformat(),
                        },
                        *inputs,
                    )
                    for of, name in _SPORT_NAMES.items()
                }
                share = own_output_share(
                    sport,
                    dated,
                    self._lt1 or DatedFirstThresholds(),
                    zones,
                    [row for row in records if row.get("environment") == environment],
                )
                if share is not None:
                    break
            self._shares[key] = share
        return self._shares[key]

    def _records_since(self, days: int) -> Sequence[Mapping[str, Any]]:
        """The session records of the last ``days``, read again only for more
        days; a failed read reads as none (the fixed share), logged by class."""
        if self._records is None or self._records[0] < days:
            try:
                rows = self._session_records(days) if self._session_records else ()
            except Exception as exc:  # noqa: BLE001 - the fixed share applies
                _LOGGER.warning(
                    "Own LT1 sessions not read",
                    extra={
                        "event": "own_lt1_sessions_unread",
                        "context": {"error_class": type(exc).__name__},
                    },
                )
                rows = ()
            self._records = (days, rows)
        return self._records[1]
