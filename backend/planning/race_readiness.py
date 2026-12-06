"""Read-only race readiness of one competition (#4587).

One owner assembles what race preparation scatters over the race plan, the
season, the taper check, the race results and the predictions: the MCP ``race``
context pack builds from it, and the competition's readiness card reads the
same facts. Everything comes from the existing reads; the only arithmetic is a
comparison (a share, a reduction). The two kinds of prediction stay apart with
their own source label and are never combined into one number.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from typing import Any, Final

from backend.canonical.stored_sports import resolve_competition_sport
from backend.canonical.vocabulary import ProviderId
from backend.errors import AppError
from backend.planning import plan_checks
from backend.planning.changes import TRAINING_CHANGE_LIMIT
from backend.planning.race_plan import distance_km
from backend.planning.running_week import unit_day
from backend.planning.season import (
    PHASE_BOUNDARIES,
    TARGET_PRIORITIES,
    season_plan_summary,
)
from backend.providers.source_labels import SourceView, provider_label

# One local read tool: its name and arguments, its result.
ReadTool = Callable[[str, dict[str, Any]], dict[str, Any]]
_COMPETITION_KEYS: Final = (
    "id",
    "name",
    "event_date",
    "starts_at_local",
    "sport",
    "environment",
    "priority",
    "distance",
    "target",
    "planned_duration_s",
)
# The taper rule of the playbook: the final 14 days cut run and ride time by
# 40 to 60 % against the 14 days before (Bosquet 2007), for an A race.
TAPER_REDUCTION_PCT: Final = (40, 60)
# A past race is comparable when its distance is within this share of the target.
COMPARABLE_DISTANCE_SHARE: Final = 0.2
# Garmin's run predictions among the current performance metrics.
_GARMIN_PREDICTIONS: Final = (
    "run_5k_seconds",
    "run_10k_seconds",
    "run_half_marathon_seconds",
    "run_marathon_seconds",
)
# What a critical power or speed fit keeps for the readiness: no efforts,
# residuals or sensitivity fits.
_FIT_BULK: Final = frozenset({"efforts", "residuals", "sensitivity"})
_UNAVAILABLE: Final = {"status": "unavailable"}


def race_readiness(
    read: ReadTool,
    race_plan: Callable[[str], dict[str, Any] | None],
    race_results: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    today: date,
    competition_id: str | None = None,
) -> dict[str, Any]:
    """The readiness facts of the competition ``competition_id``; without one,
    of the next A race, else of the next event.

    ``read`` runs a local read tool (list_competitions, get_training_report,
    list_planned_workouts, list_recent_activities, read_coach_context);
    ``race_plan`` is the race plan read of one competition, with the stored
    race-day weather; ``race_results`` adds each past competition's result.
    A part that cannot be read is named ``unavailable``, never left out.
    """
    competitions = list(read("list_competitions", {}).get("competitions") or [])
    competition, selection = _select(competitions, today, competition_id)
    if competition is None:
        if competition_id is not None:
            raise AppError(
                404, "Der Wettkampf ist nicht bekannt.", reason="unknown_competition"
            )
        return {"status": "no_competition", "selection": None, "competition": None}
    plan = race_plan(str(competition.get("id"))) or {}
    sport = _sport(competition)
    day = plan_checks.competition_day(competition)
    return {
        "status": "ok",
        "selection": selection,
        "competition": {key: competition.get(key) for key in _COMPETITION_KEYS},
        "season": _season(competition, day, today),
        "race_plan": {k: v for k, v in plan.items() if k != "weather"} or _UNAVAILABLE,
        "race_weather": plan.get("weather") or _UNAVAILABLE,
        "longest_session": _longest_session(read, competition, plan),
        "taper": _taper(read, competition, day, today),
        "last_comparable_result": _last_result(
            race_results, competitions, competition, sport, today
        ),
        "predictions": {
            ProviderId.GARMIN.value: _garmin_predictions(read, sport),
            "critical_power_model": _critical_power(read, sport),
        },
    }


def _select(
    competitions: Sequence[dict[str, Any]], today: date, competition_id: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    if competition_id is not None:
        found = next(
            (c for c in competitions if str(c.get("id")) == competition_id), None
        )
        return found, "requested"
    upcoming = sorted(
        (
            (day, str(row.get("name") or ""), row)
            for row in competitions
            if (day := plan_checks.competition_day(row)) is not None and day >= today
        ),
        key=lambda item: item[:2],
    )
    for selection, is_target in (("next_target", True), ("next_event", False)):
        for _, _, row in upcoming:
            if not is_target or str(row.get("priority") or "B") in TARGET_PRIORITIES:
                return row, selection
    return None, None


def _sport(competition: Mapping[str, Any]) -> str | None:
    stored = resolve_competition_sport(
        competition.get("sport"), competition.get("environment")
    )
    return None if stored is None else stored.sport.value


def _season(
    competition: dict[str, Any], day: date | None, today: date
) -> dict[str, Any]:
    if day is None:
        return {"status": "no_date"}
    event = season_plan_summary(
        [{**competition, "event_date": day.isoformat()}], today
    )["events"][0]
    days = event["days_until"]
    return {
        "phase": event["phase"],
        "days_to_race": days,
        "weeks_to_go": days // 7 if days >= 0 else None,
        "rule": PHASE_BOUNDARIES,
    }


def _preparation(read: ReadTool, competition: dict[str, Any]) -> dict[str, Any] | None:
    """The competition's recorded preparation of the season read."""
    season = read("get_training_report", {"sections": ["season"]}).get("season")
    events = season.get("events") if isinstance(season, dict) else None
    event = next(
        (
            e
            for e in events or ()
            if isinstance(e, dict) and e.get("id") == competition.get("id")
        ),
        None,
    )
    preparation = event.get("preparation") if event else None
    return preparation if isinstance(preparation, dict) else None


def _share(part: Any, whole: Any) -> float | None:
    if not isinstance(part, int | float) or not isinstance(whole, int | float):
        return None
    return round(part / whole, 2) if whole > 0 else None


def _longest_session(
    read: ReadTool, competition: dict[str, Any], plan: Mapping[str, Any]
) -> dict[str, Any]:
    """The longest recent session of the race's sport against the race."""
    preparation = _preparation(read, competition)
    if preparation is None:
        return _UNAVAILABLE
    evidence = preparation.get("long_session_evidence") or {}
    target = preparation.get("target_context") or {}
    duration = plan.get("duration") or {}
    longest_s = evidence.get("duration_seconds")
    longest_m = evidence.get("distance_meters")
    return {
        "status": evidence.get("status"),
        "window": [preparation.get("window_start"), preparation.get("window_end")],
        "sport": preparation.get("sport"),
        "sessions": preparation.get("long_sessions"),
        "longest_duration_s": longest_s,
        "longest_distance_m": longest_m,
        "race_duration_s": duration.get("seconds"),
        "race_duration_source": duration.get("source"),
        "race_distance_m": target.get("distance_meters"),
        "duration_share": _share(longest_s, duration.get("seconds")),
        "distance_share": _share(longest_m, target.get("distance_meters")),
        "source": evidence.get("source"),
    }


def _taper(
    read: ReadTool, competition: dict[str, Any], day: date | None, today: date
) -> dict[str, Any]:
    """The final 14 days against the 14 before, run and ride time."""
    if day is None:
        return {"status": "no_date"}
    if day < today:
        return {"status": "race_passed"}
    days = plan_checks.TAPER_DAYS
    units = read("list_planned_workouts", {"limit": TRAINING_CHANGE_LIMIT}).get("local")
    first = day - timedelta(days=2 * days)
    completed = (
        read(
            "list_recent_activities",
            {"days": (today - first).days + 1, "limit": 500},
        ).get("activities")
        if first < today
        else None
    )
    units, completed = list(units or []), list(completed or [])
    previous, final = plan_checks.taper_volume(day, units, completed, today)
    window = (day - timedelta(days=days)).isoformat(), day.isoformat()
    planned = sum(window[0] <= unit_day(unit) < window[1] for unit in units)
    reduction = None if previous <= 0 else round((1 - final / previous) * 100, 1)
    low, high = TAPER_REDUCTION_PCT
    return {
        "status": "ok" if reduction is not None else "no_previous_volume",
        "window_days": days,
        "previous_minutes": round(previous / 60),
        "final_minutes": round(final / 60),
        "reduction_pct": reduction,
        "target_reduction_pct": [low, high],
        "position": None
        if reduction is None
        else ("below", "within", "above")[(reduction >= low) + (reduction > high)],
        "units_planned_in_final_window": planned,
        "rule_applies": str(competition.get("priority") or "B") in TARGET_PRIORITIES,
        "basis": "run and ride time, completed before today and planned from today",
    }


def _last_result(
    race_results: Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    competitions: list[dict[str, Any]],
    competition: dict[str, Any],
    sport: str | None,
    today: date,
) -> dict[str, Any]:
    """The newest earlier race of the same sport and about the same distance
    with a recorded result."""
    target = distance_km(competition.get("distance"))
    if sport is None or target is None:
        return {"status": "distance_or_sport_unknown"}
    day = plan_checks.competition_day(competition) or today
    try:
        rows = race_results(competitions)
    except AppError:
        return _UNAVAILABLE
    found = sorted(
        (
            (before, row)
            for row in rows
            if row.get("id") != competition.get("id")
            and isinstance(row.get("result"), dict)
            and _sport(row) == sport
            and (before := plan_checks.competition_day(row)) is not None
            and before < day
            and (other := distance_km(row.get("distance"))) is not None
            and abs(other - target) <= target * COMPARABLE_DISTANCE_SHARE
        ),
        key=lambda item: item[0],
    )
    if not found:
        return {"status": "none"}
    _, row = found[-1]
    return {
        "status": "ok",
        "competition": {
            key: row.get(key) for key in ("id", "name", "event_date", "distance")
        },
        "result": row["result"],
    }


def _garmin_predictions(read: ReadTool, sport: str | None) -> dict[str, Any]:
    """Garmin's run time predictions with their source and freshness."""
    if sport != "run":
        return {"status": "not_for_sport"}
    context = read("read_coach_context", {"sections": ["current_performance"]})
    performance = (context.get("context") or {}).get("current_performance") or {}
    metrics = performance.get("metrics") or {}
    return {
        "source": provider_label(ProviderId.GARMIN, SourceView.CURRENT_METRIC),
        "metrics": {key: metrics[key] for key in _GARMIN_PREDICTIONS if key in metrics},
    }


def _critical_power(read: ReadTool, sport: str | None) -> dict[str, Any]:
    """The experimental critical power or speed fits of the race's sport."""
    profiles = read("get_training_report", {"sections": ["power_profiles"]}).get(
        "power_profiles"
    )
    model = profiles.get("critical_power") if isinstance(profiles, dict) else None
    if not isinstance(model, dict):
        return _UNAVAILABLE
    return {
        "source": "model estimate (critical power and speed), experimental",
        "method": model.get("method"),
        "method_version": model.get("method_version"),
        "window_days": model.get("window_days"),
        "fits": [
            {key: value for key, value in fit.items() if key not in _FIT_BULK}
            for fit in model.get("fits") or ()
            if isinstance(fit, dict) and fit.get("sport") == sport
        ],
        "scope": model.get("scope"),
    }
