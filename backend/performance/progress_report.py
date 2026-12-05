"""Weekly progress projection per sport over 4 to 12 ISO weeks (read time only).

Descriptive aggregation of local records: no training model, no judgement. A
week without records or the running week is incomplete or unknown, never rest.
The 3-zone split approximates the polarized 3-zone model from the zone times a
provider recorded for each session (power first, else heart rate); it never
recalculates zones from current thresholds.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from typing import Any

from backend.activities.activity_summary import (
    ActivitySummary,
    stored_activity_key,
    summary_local_date,
)
from backend.activities.session_purpose import summary_is_commute
from backend.athlete.local_date import iso_date_prefix
from backend.athlete.measurements import number
from backend.canonical.activity_summary import summary_leading_duration_s
from backend.performance.comparable_sessions import MIN_PEERS, equal_effort_trend
from backend.performance.fitness_fatigue import SOURCE_LABEL, local_fitness_window
from backend.performance.load_coverage import load_coverage
from backend.performance.pace_at_hr import pace_at_heart_rate_trend
from backend.performance.session_rpe_load import period_load, session_load
from backend.performance.training_report import metric_sum, valid_zones
from backend.performance.zone_time_reads import LOCAL_MODEL, zone_model

METHOD = "weekly-progress-v2"
SPORT_BUCKETS = ("run", "ride", "strength")
# The stored band times hold Z1 low, Z2 moderate and Z3 high (#3915).
BANDS = ("low", "moderate", "high")
ZONE_MAPPING = (
    "3-zone model from the local band times: low up to LT1 (85 % of the "
    "threshold HR, 75 % of the FTP), moderate up to the threshold, high above it, "
    "for every sensor alike. Per session power, else heart rate; pace and "
    "provider zone times unused."
)
PROFILE_DURATIONS = (60, 300, 1200)
# Fitness (the ``ctl`` key) is the local curve (card M7), never Intervals.icu CTL.
LOCAL_FITNESS_SOURCE = SOURCE_LABEL


def _sport(summary: Mapping[str, Any]) -> str:
    return str(summary.get("sport") or "other")


def _band(zone_id: str) -> str | None:
    digits = zone_id[1:]
    index = int(digits) if digits.isdigit() else 0
    return BANDS[index - 1] if 1 <= index <= len(BANDS) else None


def intensity_3zone(sessions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    seconds = {"low": 0.0, "moderate": 0.0, "high": 0.0}
    sensors: set[str] = set()
    measured = 0
    for row in sessions:
        for sensor, key in (
            ("power", "power_band_times"),
            ("heart_rate", "heart_rate_band_times"),
        ):
            # Bands are only added up in the local zone model (#1743).
            if zone_model(row, key) != LOCAL_MODEL:
                continue
            bands = [
                (band, float(zone["secs"]))
                for zone in valid_zones(row.get(key))
                if (band := _band(str(zone["id"]))) is not None
            ]
            if bands:
                measured += 1
                sensors.add(sensor)
                for band, secs in bands:
                    seconds[band] += secs
                break
    return {
        "seconds": {k: round(v) for k, v in seconds.items()} if measured else None,
        "sensors": sorted(sensors),
        "measured_sessions": measured,
        "total_sessions": len(sessions),
    }


def _load(sessions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    result = metric_sum(sessions, "training_load")
    result["source"] = ", ".join(
        sorted(
            {
                str(label)
                for row in sessions
                if number(row.get("training_load")) is not None
                and (label := (row.get("sources") or {}).get("training_load"))
            }
        )
    )
    return result


def _rpe(
    sessions: Sequence[ActivitySummary],
    feedback: Mapping[str, Mapping[str, Any]],
    timezone: str,
) -> dict[str, Any]:
    # The session-RPE report's own aggregation keeps the athlete/provider counts.
    loads = [
        session_load(row, feedback.get(stored_activity_key(row)), timezone)
        for row in sessions
    ]
    return {**period_load(loads), "unit": "AU"}


def _plan(
    plan: Mapping[str, Any] | None, start: date, end: date, sport: str
) -> dict[str, Any]:
    if plan is None:
        return {"available": False}
    planned = [
        row
        for row in plan.get("training_calendar", [])
        if not row.get("is_completed_activity")
        and start.isoformat()
        <= iso_date_prefix(str(row.get("starts_at_local") or row.get("date") or ""))
        <= end.isoformat()
        and (sport == "all" or str(row.get("sport")) == sport)
    ]
    return {
        "available": True,
        "planned": len(planned),
        "completed": sum(
            bool(row.get("compliance", {}).get("actual_activity")) for row in planned
        ),
        "missed": sum(
            row.get("compliance", {}).get("status") == "missed" for row in planned
        ),
    }


def _bucket(
    sessions: Sequence[ActivitySummary],
    feedback: Mapping[str, Mapping[str, Any]],
    plan: Mapping[str, Any] | None,
    week: tuple[date, date],
    sport: str,
    timezone: str,
) -> dict[str, Any]:
    bucket = {
        "sessions": len(sessions),
        # Every week counts the time a session is shown with (#2317): the moving time, else the
        # elapsed time, strength the elapsed time first. The calendar header sums the same
        # time, so header and review agree (#4061).
        "duration_s": metric_sum(sessions, summary_leading_duration_s),
        "training_load": _load(sessions),
        "session_rpe_load": _rpe(sessions, feedback, timezone),
        "intensity_3zone": intensity_3zone(sessions),
        "plan": _plan(plan, week[0], week[1], sport),
    }
    # Commutes count in the volume above and are named separately.
    commutes = [row for row in sessions if summary_is_commute(row)]
    if commutes:
        bucket["commute_sessions"] = len(commutes)
        bucket["commute_duration_s"] = metric_sum(commutes, summary_leading_duration_s)
    return bucket


def _first_last(values: Mapping[Any, float]) -> dict[str, Any]:
    if not values:
        return {"status": "insufficient_data", "observations": 0}
    days = sorted(values)
    first, last = days[0], days[-1]
    return {
        "status": "ok" if first != last else "insufficient_data",
        "first": {"date": str(first), "value": values[first]},
        "last": {"date": str(last), "value": values[last]},
        "change": round(values[last] - values[first], 2) if first != last else None,
        "observations": len(values),
    }


# sport -> (record profile key, curve key, point value field, output unit)
_CURVES = {
    "ride": ("power_profile", "duration_curve", "watts", "watts"),
    "run": ("running_profile", "speed", "speed_mps", "speed_mps"),
}


_HALF_WORDS = {"earlier": "ersten", "later": "zweiten"}
_SESSION_WORDS = {"ride": ("Keine", "Fahrt"), "run": ("Kein", "Lauf")}
_ENVIRONMENT_WORDS = {"outdoor": "Outdoor", "indoor": "Indoor"}
_WINDOW_GAPS = {
    "insufficient_data": (
        "fewer_than_two_started_weeks",
        "Weniger als zwei begonnene Wochen",
    ),
    "outside_curve_window": (
        "outside_curve_window",
        "Zeitraum außerhalb der gespeicherten Kurven",
    ),
}


def _gap(code: str, label: str) -> dict[str, str]:
    """The machine code and short label of a block without a value (#4592)."""
    return {"code": code, "label": label}


def _window_status(status: str) -> dict[str, Any]:
    return {"status": status, "not_covered": _gap(*_WINDOW_GAPS[status])}


def _half_rows(
    records: Sequence[Mapping[str, Any]],
    halves: Mapping[str, tuple[date, date]],
    sport: str,
    environment: str,
) -> dict[str, list[Mapping[str, Any]]]:
    """The sessions of one sport and environment in each half."""
    return {
        name: [
            row
            for row in records
            if row.get("sport") == sport
            and row.get("environment") == environment
            and first.isoformat() <= str(row.get("date") or "") <= last.isoformat()
        ]
        for name, (first, last) in halves.items()
    }


def _no_session(
    sport: str, environment: str, rows: Mapping[str, Sequence[Any]]
) -> dict[str, str] | None:
    """Why a comparison has no session: none in the period or none in one half."""
    missing = [name for name, found in rows.items() if not found]
    if not missing:
        return None
    article, noun = _SESSION_WORDS[sport]
    what = f"{article} {_ENVIRONMENT_WORDS[environment]}-{noun}"
    code = f"no_{environment}_{sport}"
    if len(missing) == len(rows):
        return _gap(code, f"{what} im Zeitraum")
    return _gap(
        f"{code}_{missing[0]}_half",
        f"{what} in der {_HALF_WORDS[missing[0]]} Hälfte",
    )


def _mean_max_change(
    records: Sequence[Mapping[str, Any]], start: date, middle: date, end: date
) -> dict[str, Any]:
    """Best ride power and run speed per duration and environment: earlier versus later half.

    Indoor and outdoor sessions are compared separately, as in the power profile,
    so a change of environment never reads as a change of fitness.
    """
    halves = {"earlier": (start, middle - timedelta(days=1)), "later": (middle, end)}
    result: dict[str, Any] = {
        "method": "Best full-resolution stream value per duration and environment; later half minus earlier half.",
    }
    for sport, (profile_key, curve_key, field, unit) in _CURVES.items():
        result[sport] = {
            environment: _environment_change(
                records,
                halves,
                (profile_key, curve_key, field, unit),
                sport,
                environment,
            )
            for environment in ("outdoor", "indoor")
        }
    return result


def _best_values(
    rows: Sequence[Mapping[str, Any]],
    curve: tuple[str, str, str, str],
    sources: set[str],
) -> dict[int, float]:
    """Best value per profile duration over ``rows``; collects their stream sources."""
    profile_key, curve_key, field, _unit = curve
    best: dict[int, float] = {}
    for row in rows:
        profile = row[profile_key]
        if profile.get("source"):
            sources.add(str(profile["source"]))
        for point in profile.get(curve_key, []):
            value, seconds = number(point.get(field)), point.get("duration_seconds")
            if (
                value is not None
                and seconds in PROFILE_DURATIONS
                and value > best.get(seconds, -1.0)
            ):
                best[seconds] = value
    return best


def _environment_change(
    records: Sequence[Mapping[str, Any]],
    halves: Mapping[str, tuple[date, date]],
    curve: tuple[str, str, str, str],
    sport: str,
    environment: str,
) -> dict[str, Any]:
    profile_key, _curve_key, _field, unit = curve
    best: dict[str, dict[int, float]] = {}
    sources: set[str] = set()
    periods = {}
    found = _half_rows(records, halves, sport, environment)
    for name, (first, last) in halves.items():
        rows = found[name]
        usable = [
            row for row in rows if (row.get(profile_key) or {}).get("status") == "ok"
        ]
        periods[name] = {
            "start": first.isoformat(),
            "end": last.isoformat(),
            "records": len(rows),
            "usable_records": len(usable),
        }
        best[name] = _best_values(usable, curve, sources)
    durations = []
    for seconds in PROFILE_DURATIONS:
        early, late = best["earlier"].get(seconds), best["later"].get(seconds)
        durations.append(
            {
                "duration_seconds": seconds,
                f"earlier_{unit}": early,
                f"later_{unit}": late,
                f"change_{unit}": None
                if early is None or late is None
                else round(late - early, 3),
            }
        )
    # The reason comes first: a bounded read keeps the leading keys of a block.
    covered = any(item[f"change_{unit}"] is not None for item in durations)
    return {
        "unit": unit,
        **(
            {}
            if covered
            else {
                "not_covered": _no_session(sport, environment, found)
                or _curve_gap(profile_key, sport, environment, found, periods, best)
            }
        ),
        "source": ", ".join(sorted(sources)),
        "periods": periods,
        "durations": durations,
    }


def _curve_gap(
    profile_key: str,
    sport: str,
    environment: str,
    found: Mapping[str, Sequence[Mapping[str, Any]]],
    periods: Mapping[str, Mapping[str, Any]],
    best: Mapping[str, Mapping[int, float]],
) -> dict[str, str]:
    """Why sessions exist in both halves but give no change of the best value."""
    kind, noun = (
        ("power", "Leistung") if sport == "ride" else ("speed", "Geschwindigkeit")
    )
    unusable = next(
        (rows for name, rows in found.items() if not periods[name]["usable_records"]),
        None,
    )
    if unusable is not None:
        profiles = [row.get(profile_key) or {} for row in unusable]
        if not any(profiles):
            return _gap(f"no_{kind}_curve", f"Keine {noun}skurve gespeichert")
        # Outdoor runs count only flat windows, which need an altitude stream.
        no_reason = not any(profile.get("reason") for profile in profiles)
        if sport == "run" and environment == "outdoor" and no_reason:
            return _gap(
                "no_flat_speed_window",
                "Keine ebene Strecke mit Höhenprofil für einen Bestwert",
            )
        return _gap(f"no_{kind}_value", f"Kein {noun}swert in den gespeicherten Kurven")
    empty = next((name for name in found if not best[name]), None)
    if empty is not None:
        return _gap(
            f"no_best_value_{empty}_half",
            f"Kein Bestwert in der {_HALF_WORDS[empty]} Hälfte",
        )
    return _gap("no_common_duration", "Kein gemeinsamer Bestwert beider Hälften")


def _mean_max_window(
    records: Sequence[Mapping[str, Any]] | None,
    start: date,
    middle: date,
    end: date,
    weeks: int,
    sport: str,
) -> dict[str, Any]:
    if weeks < 2:
        return _window_status("insufficient_data")
    if records is None:
        return _window_status("outside_curve_window")
    result = _mean_max_change(records, start, middle, end)
    if sport != "all":
        result = {
            key: value
            for key, value in result.items()
            if key not in _CURVES or key == sport
        }
    return result


def _effort_sports(sport: str) -> tuple[str, ...]:
    """The sports the equal-effort trend covers for a report's sport filter."""
    if sport == "all":
        return ("run", "ride")
    return (sport,)


def _halves(start: date, weeks: int, effective_end: date) -> tuple[date, int]:
    """The later half's first day and the started weeks of a window.

    Split on the weeks that have started, so a window reaching past today keeps
    a non-empty later half.
    """
    started_weeks = min(weeks, (effective_end - start).days // 7 + 1)
    return start + timedelta(weeks=started_weeks // 2), started_weeks


def run_pace_trend(
    records: Sequence[Mapping[str, Any]] | None, start: date, weeks: int, today: date
) -> dict[str, Any]:
    """Pace at heart rate over a window's halves, as the progress review reads it."""
    effective_end = min(start + timedelta(days=7 * weeks - 1), today)
    middle, started_weeks = _halves(start, weeks, effective_end)
    return _curve_trend_window(
        pace_at_heart_rate_trend,
        _pace_gap,
        records,
        start,
        middle,
        effective_end,
        started_weeks,
    )


def _pace_gap(
    block: Mapping[str, Any], rows: Mapping[str, Sequence[Mapping[str, Any]]]
) -> dict[str, str]:
    """Why a run environment has no pace trend although it has sessions in both halves."""
    if not any(
        (row.get("pace_at_hr_profile") or {}).get("status") == "ok"
        for found in rows.values()
        for row in found
    ):
        return _gap("no_pace_curve", "Keine Pace-Kurve mit Herzfrequenz gespeichert")
    name = next((half for half in rows if not block[half]["sessions"]), "later")
    return _gap(
        f"no_pace_in_band_{name}_half",
        f"Keine gleichmäßige Pace im gemeinsamen Pulsbereich in der {_HALF_WORDS[name]} Hälfte",
    )


def _effort_gap(*_: object) -> dict[str, str]:
    return _gap(
        "too_few_steady_sessions",
        f"Weniger als {MIN_PEERS} gleichmäßige Einheiten pro Hälfte",
    )


def _curve_trend_window(
    trend: Callable[..., dict[str, Any]],
    gap: Callable[..., dict[str, str]],
    records: Sequence[Mapping[str, Any]] | None,
    start: date,
    middle: date,
    end: date,
    weeks: int,
    **options: Any,
) -> dict[str, Any]:
    """A session-curve trend of the window, or why there is none.

    Every environment block that has no value names why (#4592): no session in
    the period or a half, else the ``gap`` of the trend itself.
    """
    if weeks < 2:
        return _window_status("insufficient_data")
    if records is None:
        return _window_status("outside_curve_window")
    result = trend(records, start, middle, end, **options)
    halves = {"earlier": (start, middle - timedelta(days=1)), "later": (middle, end)}
    for sport, blocks in result.items():
        if sport not in _CURVES:
            continue
        for environment, block in blocks.items():
            if block.get("status") != "ok":
                rows = _half_rows(records, halves, sport, environment)
                # First key, so a bounded read keeps it.
                blocks[environment] = {
                    "not_covered": _no_session(sport, environment, rows)
                    or gap(block, rows),
                    **block,
                }
    return result


def _week_row(
    first: date,
    today: date,
    sport: str,
    timezone: str,
    eligible: Sequence[ActivitySummary],
    feedback: Mapping[str, Mapping[str, Any]],
    plan: Mapping[str, Any] | None,
) -> dict[str, Any]:
    last = first + timedelta(days=6)
    week: dict[str, Any] = {
        "week_start": first.isoformat(),
        "week_end": last.isoformat(),
    }
    if first > today:
        return {**week, "status": "future"}
    span = (first, min(last, today))
    running = last >= today
    sessions = [
        row
        for row in eligible
        if first.isoformat() <= summary_local_date(row, timezone) <= span[1].isoformat()
    ]
    if not sessions:
        status = (
            "incomplete_current_week_no_records" if running else "no_records_unknown"
        )
        return {**week, "status": status, "plan": _plan(plan, first, span[1], sport)}
    if sport != "all":
        groups = {sport: sessions}
    else:
        groups = {"all": sessions} | {
            name: [row for row in sessions if _sport(row) == name]
            for name in SPORT_BUCKETS
        }
    return {
        **week,
        "status": "incomplete_current_week" if running else "recorded",
        "sports": {
            name: _bucket(rows, feedback, plan, span, name, timezone)
            for name, rows in groups.items()
        },
    }


def weekly_progress(
    *,
    start: date,
    weeks: int,
    today: date,
    sport: str,
    timezone: str,
    activity_summaries: Sequence[ActivitySummary],
    session_feedback: Mapping[str, Mapping[str, Any]] | None = None,
    plan: Mapping[str, Any] | None = None,
    local_load_days: Mapping[str, float] | None = None,
    curve_records: Sequence[Mapping[str, Any]] | None = (),
    observed_at: str | None = None,
) -> dict[str, Any]:
    """``start`` is a Monday; ``sport`` is ``"all"`` or a canonical sport.

    ``local_load_days`` is the stored local load per day of the whole history,
    from which the fitness first and last values of the window are computed.
    """
    end = start + timedelta(days=7 * weeks - 1)
    effective_end = min(end, today)
    eligible = [
        row for row in activity_summaries if sport == "all" or _sport(row) == sport
    ]
    week_rows = [
        _week_row(
            start + timedelta(weeks=index),
            today,
            sport,
            timezone,
            eligible,
            session_feedback or {},
            plan,
        )
        for index in range(weeks)
    ]
    in_window = [
        row
        for row in activity_summaries
        if start.isoformat()
        <= summary_local_date(row, timezone)
        <= effective_end.isoformat()
    ]
    middle, started_weeks = _halves(start, weeks, effective_end)
    fitness = local_fitness_window(
        local_load_days,
        in_window,
        session_feedback,
        start=start,
        end=effective_end,
        today=today,
        synced_at=observed_at,
        timezone=timezone,
    )
    ctl = _first_last(
        {
            day["date"]: day["fitness"]
            for day in fitness["days"]
            if day["fitness"] is not None
        }
    )
    return {
        "method": METHOD,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "weeks": weeks,
        "timezone": timezone,
        "sport": sport,
        "effective_end": effective_end.isoformat(),
        "observed_at": observed_at,
        "zone_mapping": ZONE_MAPPING,
        "week_list": week_rows,
        "ctl": {
            **ctl,
            "source": LOCAL_FITNESS_SOURCE,
            "method_id": fitness["method_id"],
            "method_version": fitness["method_version"],
        },
        **(
            {
                "mean_max_power": _mean_max_window(
                    curve_records, start, middle, effective_end, started_weeks, sport
                )
            }
            if sport in {"all", "ride", "run"}
            else {}
        ),
        **(
            {"pace_at_heart_rate": run_pace_trend(curve_records, start, weeks, today)}
            if sport in {"all", "run"}
            else {}
        ),
        **(
            {
                "equal_effort": _curve_trend_window(
                    equal_effort_trend,
                    _effort_gap,
                    curve_records,
                    start,
                    middle,
                    effective_end,
                    started_weeks,
                    sports=_effort_sports(sport),
                )
            }
            if sport in {"all", "ride", "run"}
            else {}
        ),
        **load_coverage(in_window, start=start, end=effective_end, timezone=timezone),
        "coverage_note": "Aggregation of known local records. A week without records is unknown, not rest; the running week is incomplete. Missing loads, RPE and zone times stay unknown; AU, TSS-like load and zone seconds are never combined. No training model is applied.",
    }
