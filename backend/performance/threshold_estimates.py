"""The LT1 and LT2 estimates of each sport over one window, side by side (#4518).

``read(weeks)`` assembles what the existing owners estimate from the athlete's
own sessions of the last 6, 8 or 12 weeks, one list per threshold and sport:
DFA-a1 (``FirstThresholdService``, ``SecondThresholdService``), the last good
run step test of the window, the pace or power of steady sessions at the LT1
heart rate (``pace_at_hr``), critical speed or power and Garmin's LT2. Each
row names the value in effect and carries the exact request bodies of the
adoption endpoints; nothing here writes, and no estimate is computed anew.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from typing import Any, Final

from backend.activities.zone_settings import LT1_OWN_SESSIONS
from backend.athlete.first_threshold_store import DatedFirstThresholds
from backend.canonical.first_threshold import ORIGIN_ESTIMATED
from backend.canonical.vocabulary import DfaQuality, Sport
from backend.performance.first_threshold_estimate import MIN_SESSIONS, window_days
from backend.performance.first_threshold_service import FirstThresholdService
from backend.performance.pace_at_hr import steady_output
from backend.performance.second_threshold_service import (
    STEP_TEST_SOURCE,
    SecondThresholdService,
)
from backend.performance.threshold_evidence import EFFORT_WINDOW_DAYS
from backend.performance.threshold_offers import GARMIN_SOURCE

# The window length read when a request names none.
DEFAULT_WEEKS: Final = 8
DFA: Final = "dfa_alpha1"
STEADY: Final = "steady_sessions"
# The value names of a row and the adoption's names of them, heart rate first.
_FIELDS: Final = {
    "heart_rate": "heart_rate_bpm",
    "pace": "pace_seconds_per_km",
    "power": "power_w",
}
# Each threshold's methods per sport, in the order shown.
_LT2_METHODS: Final = {
    "run": (GARMIN_SOURCE, DFA, "critical_speed", STEP_TEST_SOURCE),
    "ride": (GARMIN_SOURCE, "critical_power"),
}
NO_LT1: Final = "keine erste Schwelle bekannt"


def _row(
    method: str,
    status: str = "ok",
    *,
    reason: str | None = None,
    values: Mapping[str, Any] | None = None,
    sessions: int | None = None,
    first: str | None = None,
    last: str | None = None,
    quality: str | None = None,
    spread_pct: float | None = None,
    in_effect: bool = False,
    adopt: Sequence[Mapping[str, Any]] = (),
    **more: Any,
) -> dict[str, Any]:
    """One row of a list; ``more`` holds what only some methods have."""
    return {
        "method": method,
        "status": status,
        "reason": reason,
        "values": dict(values or {}),
        "sessions": sessions,
        "from": first,
        "to": last,
        "quality": quality,
        "spread_pct": spread_pct,
        "in_effect": in_effect,
        "adopt": [dict(item) for item in adopt],
        **{key: value for key, value in more.items() if value is not None},
    }


def _unknown(method: str, reason: str, **basis: Any) -> dict[str, Any]:
    return _row(method, "unknown", reason=reason, **basis)


def _good(value: object) -> bool:
    """A step-test value that is known and of good quality."""
    return (
        isinstance(value, Mapping)
        and value.get("status") == "ok"
        and value.get("quality") == DfaQuality.GOOD.value
    )


class ThresholdEstimates:
    """Read the estimates of one window per sport and threshold."""

    def __init__(
        self,
        first: FirstThresholdService,
        second: SecondThresholdService,
        curve_records: Callable[[int], Sequence[Mapping[str, Any]]],
        step_tests: Callable[[date, date], Sequence[Mapping[str, Any]]],
        lt1_dated: Callable[[], DatedFirstThresholds],
        lt1_values: Callable[[], Mapping[str, Mapping[str, Any]]],
        today: Callable[[], date],
    ) -> None:
        self._first = first
        self._second = second
        self._curve_records = curve_records
        self._step_tests = step_tests
        self._lt1_dated = lt1_dated
        self._lt1_values = lt1_values
        self._today = today

    def read(self, weeks: object) -> dict[str, Any]:
        """``{"weeks", "from", "to", "sports": {sport: {"lt1": [...], "lt2": [...]}}}``.

        ``weeks`` is 6, 8 or 12, else 400. Every method reads the same window of
        ``weeks`` weeks up to today; the step test is the last good one in it and
        Garmin's value is its current one.
        """
        days = window_days(weeks)
        today = self._today()
        start = today - timedelta(days=days - 1)
        lt2 = self._second.estimates(days)
        tests = self._step_tests(start, today)
        records = self._curve_records(max(days, EFFORT_WINDOW_DAYS))
        stored = self._lt1_dated().on(Sport.RUN, today)
        in_effect = self._lt1_values()
        run_lt1 = [
            self._dfa_lt1(self._first.estimate(days), stored, weeks),
            self._step_lt1(tests, stored),
            self._steady(records, "run", in_effect.get("run") or {}, today, days),
        ]
        ride_lt1 = [
            self._steady(records, "ride", in_effect.get("ride") or {}, today, days)
        ]
        return {
            "weeks": weeks,
            "from": start.isoformat(),
            "to": today.isoformat(),
            "sports": {
                "run": {
                    "lt1": run_lt1,
                    "lt2": self._lt2("run", lt2["run"], tests, weeks),
                },
                "ride": {
                    "lt1": ride_lt1,
                    "lt2": self._lt2("ride", lt2["ride"], tests, weeks),
                },
            },
        }

    @staticmethod
    def _dfa_lt1(
        view: Mapping[str, Any] | None, stored: Any, weeks: object
    ) -> dict[str, Any]:
        """The DFA-a1 LT1 as the profile read shows it, in bpm of today's LTHR."""
        if view is None:
            return _unknown(
                DFA, f"weniger als {MIN_SESSIONS} gute Läufe mit Brustgurt", sessions=0
            )
        if view["bpm"] is None:
            return _unknown(DFA, "ohne LSHF nicht in bpm", sessions=view["sessions"])
        return _row(
            DFA,
            values={"heart_rate_bpm": view["bpm"]},
            sessions=view["sessions"],
            first=view["from"],
            last=view["to"],
            quality=view["quality"],
            spread_pct=view["spread_pct"],
            in_effect=_stored_is(stored, DFA, view["bpm"]),
            adopt=[{"percent_lthr": view["percent_lthr"], "window_weeks": weeks}],
        )

    @staticmethod
    def _step_lt1(tests: Sequence[Mapping[str, Any]], stored: Any) -> dict[str, Any]:
        """The last good step test's LT1; else why the newest test gives none."""
        found = next((test for test in reversed(tests) if _good(test.get("lt1"))), None)
        if found is None:
            return _step_unknown(tests, "lt1")
        value = found["lt1"]
        return _row(
            STEP_TEST_SOURCE,
            values=_step_values(value),
            sessions=1,
            first=found["day"],
            last=found["day"],
            quality=value["quality"],
            in_effect=_stored_is(stored, STEP_TEST_SOURCE, value["heart_rate_bpm"])
            and _stored_activity(stored) == str(found["activity_id"]),
            adopt=[
                {
                    "step_test": str(found["activity_id"]),
                    "heart_rate_bpm": value["heart_rate_bpm"],
                }
            ],
        )

    @staticmethod
    def _steady(
        records: Sequence[Mapping[str, Any]],
        sport: str,
        shown: Mapping[str, Any],
        today: date,
        days: int,
    ) -> dict[str, Any]:
        """Pace (run) or power (ride) of steady sessions at the LT1 heart rate in effect."""
        bpm = shown.get("hr_bpm")
        if not bpm:
            return _unknown(STEADY, NO_LT1)
        found = steady_output(records, sport, bpm, today, days)
        if found is None:
            return _unknown(
                STEADY, f"weniger als {MIN_SESSIONS} gleichmäßige Einheiten"
            )
        number, sessions, first, last = found
        field, key, origin = (
            ("pace_seconds_per_km", "pace_seconds_per_km", "pace_origin")
            if sport == "run"
            else ("power_w", "watts", "power_origin")
        )
        return _row(
            STEADY,
            values={field: round(number)},
            sessions=sessions,
            first=first,
            last=last,
            in_effect=shown.get(origin) == LT1_OWN_SESSIONS
            and shown.get(key) == round(number),
        )

    def _lt2(
        self,
        sport: str,
        estimates: Mapping[str, Any],
        tests: Sequence[Mapping[str, Any]],
        weeks: object,
    ) -> list[dict[str, Any]]:
        """The LT2 rows of one sport in the order of ``_LT2_METHODS``."""
        applied = self._second.applied_values(sport)
        rows = []
        for method in _LT2_METHODS[sport]:
            if method == GARMIN_SOURCE:
                row = self._garmin(sport, weeks)
            elif method == STEP_TEST_SOURCE:
                row = _step_lt2(tests, weeks)
            else:
                row = _estimate_lt2(sport, method, estimates[method], weeks)
            if row is not None:
                rows.append(_with_effect(row, applied))
        return rows

    def _garmin(self, sport: str, weeks: object) -> dict[str, Any] | None:
        """Garmin's current LT2 values, or no row without any."""
        known = self._second.garmin_values(sport)
        values = {
            _FIELDS[value]: item["value"]
            for value in _FIELDS
            if (item := known.get(value))
        }
        if not values:
            return None
        # A value without a known day (#4135 allows it) is shown without one.
        day = max(
            (str(item["date"]) for item in known.values() if item.get("date")),
            default=None,
        )
        return _row(
            GARMIN_SOURCE,
            values=values,
            last=day,
            adopt=_lt2_adopt(sport, GARMIN_SOURCE, values, weeks),
        )


def _stored_is(stored: Any, method: str, bpm: object) -> bool:
    """The run LT1 in effect is that estimate's adopted value."""
    marks = dict(getattr(stored, "estimate", None) or ())
    return (
        stored is not None
        and stored.origin == ORIGIN_ESTIMATED
        and marks.get("method") == method
        and stored.bpm == bpm
    )


def _stored_activity(stored: Any) -> str:
    """The step test the stored LT1 was adopted from, or empty."""
    return str(dict(getattr(stored, "estimate", None) or ()).get("activity_id") or "")


def _step_values(value: Mapping[str, Any]) -> dict[str, Any]:
    """A step-test value's heart rate and, where known, its pace."""
    return {
        field: value[field]
        for field in ("heart_rate_bpm", "pace_seconds_per_km")
        if value.get(field) is not None
    }


def _step_unknown(tests: Sequence[Mapping[str, Any]], key: str) -> dict[str, Any]:
    """No good step test in the window: no test, or why the newest one gives none."""
    if not tests:
        return _unknown(STEP_TEST_SOURCE, "kein Stufentest im Fenster", sessions=0)
    newest = tests[-1]
    state = newest.get(key) or {}
    reason = (
        "nicht erreicht"
        if state.get("status") == "not_reached"
        else "keine gute Auswertung"
    )
    return _unknown(
        STEP_TEST_SOURCE,
        reason,
        sessions=1,
        first=newest["day"],
        last=newest["day"],
    )


def _lt2_adopt(
    sport: str, source: str, values: Mapping[str, Any], weeks: object, **extra: Any
) -> list[dict[str, Any]]:
    """One ``POST /api/zones/lt2/adopt`` body per value, heart rate first."""
    return [
        {
            "sport": sport,
            "source": source,
            "value": value,
            "shown": values[field],
            "window_weeks": weeks,
            **extra,
        }
        for value, field in _FIELDS.items()
        if field in values
    ]


def _with_effect(
    row: dict[str, Any],
    applied: Mapping[str, tuple[str | None, str | None, int | None]],
) -> dict[str, Any]:
    """The row with only the values not in effect left to adopt (#4518 review).

    A value is in effect when the value in effect today comes from this
    method (a step test: this session) with the same shown number; the row is
    in effect when all its values are.
    """

    def in_effect(body: Mapping[str, Any]) -> bool:
        source, session, number = applied.get(str(body["value"]), (None, None, None))
        return (
            source == row["method"]
            and number == body["shown"]
            and session == body.get("activity_id")
        )

    left = [body for body in row["adopt"] if not in_effect(body)]
    return {**row, "adopt": left, "in_effect": bool(row["adopt"]) and not left}


def _step_lt2(tests: Sequence[Mapping[str, Any]], weeks: object) -> dict[str, Any]:
    """The last good step test's LT2 (runs only)."""
    found = next((test for test in reversed(tests) if _good(test.get("lt2"))), None)
    if found is None:
        return _step_unknown(tests, "lt2")
    value = found["lt2"]
    values = _step_values(value)
    return _row(
        STEP_TEST_SOURCE,
        values=values,
        sessions=1,
        first=found["day"],
        last=found["day"],
        quality=value["quality"],
        adopt=_lt2_adopt(
            "run",
            STEP_TEST_SOURCE,
            values,
            weeks,
            activity_id=str(found["activity_id"]),
        ),
    )


def _estimate_lt2(
    sport: str, source: str, estimate: Mapping[str, Any], weeks: object
) -> dict[str, Any]:
    """A local LT2 estimate (DFA-a1, CS or CP) as a row."""
    if estimate.get("status") != "ok":
        return _unknown(
            source, str(estimate.get("reason") or ""), sessions=estimate.get("sessions")
        )
    values = {
        field: estimate[field]
        for field in _FIELDS.values()
        if estimate.get(field) is not None
    }
    return _row(
        source,
        values=values,
        sessions=estimate.get("sessions"),
        first=estimate.get("from"),
        last=estimate.get("to"),
        quality=estimate.get("quality"),
        spread_pct=estimate.get("spread_pct"),
        adopt=_lt2_adopt(sport, source, values, weeks),
        durations_s=estimate.get("durations_s"),
        range=estimate.get("range"),
    )
