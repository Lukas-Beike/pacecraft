"""Read-time intensity, 3-zone time and load of planned run and ride workouts.

``estimate_workout`` parses Intervals.icu workout text with ``structured_steps``
and resolves each step's target (zone, percent, absolute watts/bpm/pace) against
the athlete's current thresholds. Nothing is persisted and nothing is invented:
a target, threshold or step that cannot be resolved leaves exactly the values
that depend on it as ``None`` and names the reason in ``unknown``. Every value is
derived (``SOURCE``). Callers pass only thresholds they consider current.

Definitions (intensity = fraction of the threshold, 1.0 = threshold):
- Power: % of FTP, watts / FTP. Pace: % of threshold speed, speed / threshold
  speed. Heart rate: % of LTHR, bpm / LTHR; % of max HR needs the max HR, and
  without an LTHR assumes ``LTHR_SHARE_OF_MAX_HR`` of it (named in the basis).
- Zone targets use the midpoint of the zone's limits (the lower bound for the
  open top zone); ranges and ramps use the mean of both ends.
- Unit intensity factor: normalized over steps (4th-power mean) when every step
  is power-targeted, else the quadratic mean. Load = hours x IF^2 x 100
  (TSS style; for pace/HR steps an rTSS/hrTSS-style analogue, not a provider TSS).
- Bands (``zone_settings.intensity_band``, #3915): low up to LT1 (85 % of
  LTHR, 75 % of FTP, 88 % of the threshold speed), high above the threshold,
  moderate between, as in the recorded progress report. The athlete's own LT1
  moves the split: heart rate by ``lt1_share``, run pace and ride power steps
  by ``lt1_output_share`` (#4526); each power or pace step names its
  ``lt1_basis``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from backend.activities.workout_text import WorkoutTextError, structured_steps
from backend.activities.zone_settings import (
    LT1_FIXED_SHARE,
    LT1_OWN_SESSIONS,
    LTHR_SHARE_OF_MAX_HR,
    ZoneSettings,
    intensity_band,
    percent_zone,
)
from backend.canonical.vocabulary import Sport

SOURCE = "derived"
METHOD = "workout-steps-v2"
BANDS = ("low", "moderate", "high")
_MILE_M = 1609.344
_NUMBER = r"\d++(?:\.\d++)?+"
_ZONE = re.compile(r"Z(\d++)(?:-Z(\d++))?+")
_PERCENT = re.compile(rf"({_NUMBER})%?(?:-({_NUMBER})%?)?")
_ABSOLUTE = re.compile(rf"({_NUMBER})(?:-({_NUMBER}))?(W|BPM)")
_PACE = re.compile(r"\b(\d{1,3}):([0-5]\d)")
_PACE_UNIT = re.compile(r"/(KM|MI)\b")
# The step kind an own LT1 output (``lt1_output_share``) applies to, per sport.
_OUTPUT_KIND = {Sport.RUN: "pace", Sport.RIDE: "power"}
# A power or pace step's LT1 basis by whether its split is the fixed share.
_LT1_BASIS = {True: LT1_FIXED_SHARE, False: LT1_OWN_SESSIONS}


@dataclass(frozen=True)
class StepEstimate:
    kind: str
    target: str
    duration_s: float | None
    distance_m: float | None
    intensity: float | None
    zone: int | None
    band: str | None
    basis: str | None
    unknown: str | None
    # Where the LT1 of a power or pace step's band comes from (#4526).
    lt1_basis: str | None = None


@dataclass(frozen=True)
class WorkoutEstimate:
    sport: str
    steps: tuple[StepEstimate, ...]
    duration_s: float | None
    distance_m: float | None
    band_seconds: dict[str, float] | None
    intensity_factor: float | None
    load: float | None
    load_basis: str | None
    unknown: tuple[str, ...]
    source: str = SOURCE
    method: str = METHOD
    # The thresholds' ``lt1_output_share``, for a unit band without steps.
    lt1_output_share: float | None = None


@dataclass(frozen=True)
class _Target:
    intensity: float | None = None
    speed_mps: float | None = None
    zone: int | None = None
    basis: str | None = None
    unknown: str | None = None


def _unknown(reason: str) -> _Target:
    return _Target(unknown=reason)


def _limits(kind: str, zones: ZoneSettings) -> tuple[float, ...]:
    return {
        "power": zones.power_limits,
        "pace": zones.pace_limits,
        "hr": zones.hr_limits,
    }[kind]


def _zone_target(match: re.Match[str], kind: str, zones: ZoneSettings) -> _Target:
    first = int(match[1])
    last = int(match[2] or match[1])
    limits = _limits(kind, zones)
    if not 1 <= first <= last <= len(limits) + 1:
        return _unknown("zone_out_of_range")
    low = limits[first - 2] if first > 1 else 0.0
    high = limits[last - 1] if last <= len(limits) else limits[-1]
    return _Target(
        intensity=(low + high) / 200,
        zone=int((first + last) / 2 + 0.5),
        basis="zone_midpoint",
    )


def _mean(match: re.Match[str]) -> float:
    return (float(match[1]) + float(match[2] or match[1])) / 2


def _percent_target(text: str, kind: str, thresholds: ZoneSettings) -> _Target | None:
    match = _PERCENT.fullmatch(text.split()[0]) if "%" in text else None
    if match is None:
        return None
    value = _mean(match) / 100
    if kind != "hr" or "LTHR" in text:
        label = {"power": "ftp", "pace": "threshold_pace", "hr": "lthr"}[kind]
        return _Target(intensity=value, basis=f"percent_of_{label}")
    return _percent_of_max_hr(value, thresholds)


def _percent_of_max_hr(value: float, zones: ZoneSettings) -> _Target:
    if not zones.max_hr:
        return _Target(unknown="missing_max_hr")
    if zones.lthr:
        return _Target(
            intensity=value * zones.max_hr / zones.lthr,
            basis="percent_of_max_hr",
        )
    return _Target(
        intensity=value / LTHR_SHARE_OF_MAX_HR,
        basis="percent_of_max_hr_assumed_lthr_share",
    )


def _absolute_target(text: str, kind: str, thresholds: ZoneSettings) -> _Target | None:
    match = _ABSOLUTE.fullmatch(text.split()[0])
    if match is None:
        return None
    value = _mean(match)
    threshold, label = (
        (thresholds.ftp, "ftp") if kind == "power" else (thresholds.lthr, "lthr")
    )
    if not threshold:
        return _unknown(f"missing_{label}")
    return _Target(intensity=value / threshold, basis=f"absolute_over_{label}")


def _pace_target(text: str, thresholds: ZoneSettings) -> _Target:
    unit = _PACE_UNIT.search(text)
    times = [int(m) * 60 + int(s) for m, s in _PACE.findall(text)]
    if unit is None or not times:
        return _unknown("pace_unit_unknown")
    metres = 1000.0 if unit[1] == "KM" else _MILE_M
    if not sum(times):
        return _unknown("invalid_pace")
    speed = metres / (sum(times) / len(times))
    reference = thresholds.threshold_pace
    if not reference:
        return _Target(speed_mps=speed, unknown="missing_threshold_pace")
    return _Target(
        intensity=speed / reference,
        speed_mps=speed,
        basis="absolute_over_threshold_pace",
    )


def _bare_run_target(text: str, kind: str, sport: Sport) -> bool:
    """Unsuffixed run targets parse as power but Intervals.icu may read pace."""
    return (
        sport is Sport.RUN
        and kind == "power"
        and not text.split()[0].endswith("W")
        and "FTP" not in text.split()[1:]
    )


def _resolve_target(
    step: Mapping[str, Any], thresholds: ZoneSettings, sport: Sport
) -> _Target:
    text, kind = str(step["target"]), str(step["kind"])
    if _bare_run_target(text, kind, sport):
        return _unknown("ambiguous_run_target")
    zone = _ZONE.fullmatch(text.split()[0])
    if zone:
        return _zone_target(zone, kind, thresholds)
    if ":" in text:
        return _pace_target(text, thresholds)
    resolved = _percent_target(text, kind, thresholds) or _absolute_target(
        text, kind, thresholds
    )
    return resolved or _unknown("unsupported_target")


def _pace_speed(
    step: Mapping[str, Any], target: _Target, thresholds: ZoneSettings
) -> float | None:
    if target.speed_mps:
        return target.speed_mps
    reference = thresholds.threshold_pace
    if step["kind"] == "pace" and target.intensity and reference:
        return target.intensity * reference
    return None


def _estimate_step(
    step: Mapping[str, Any], thresholds: ZoneSettings, sport: Sport
) -> StepEstimate:
    target = _resolve_target(step, thresholds, sport)
    speed = _pace_speed(step, target, thresholds)
    duration = step.get("duration")
    distance = step.get("distance")
    unknown = target.unknown
    if duration is None and distance is not None and speed:
        duration = distance / speed
    elif distance is None and duration is not None and speed:
        distance = duration * speed
    if duration is None:
        unknown = unknown or "missing_pace_for_distance_step"
    kind = str(step["kind"])
    zone = target.zone
    if zone is None and target.intensity is not None:
        zone = percent_zone(target.intensity * 100, _limits(kind, thresholds))
    own = {
        "hr": thresholds.lt1_share,
        _OUTPUT_KIND.get(sport, ""): thresholds.lt1_output_share,
    }.get(kind)
    band = (
        None
        if target.intensity is None
        else intensity_band(kind, target.intensity, own)
    )
    return StepEstimate(
        kind=kind,
        target=str(step["target"]),
        duration_s=duration,
        distance_m=distance,
        intensity=target.intensity,
        zone=zone,
        band=band,
        basis=target.basis,
        unknown=unknown,
        lt1_basis=None if band is None or kind == "hr" else _LT1_BASIS[own is None],
    )


def _all_known(steps: tuple[StepEstimate, ...], *fields: str) -> bool:
    return all(getattr(step, name) is not None for step in steps for name in fields)


def _unit_intensity(steps: tuple[StepEstimate, ...]) -> tuple[float, float, str]:
    """Intensity factor, hours and basis of steps with duration and intensity."""
    power = all(step.kind == "power" for step in steps)
    exponent = 4 if power else 2
    seconds = sum(step.duration_s or 0.0 for step in steps)
    mean = (
        sum(
            (step.duration_s or 0.0) * (step.intensity or 0.0) ** exponent
            for step in steps
        )
        / seconds
    )
    kinds = {step.kind for step in steps}
    basis = {
        "power": "normalized_power_over_ftp",
        "pace": "relative_pace_speed",
        "hr": "relative_lthr",
    }.get(next(iter(kinds)) if len(kinds) == 1 else "", "mixed_step_intensity")
    return mean ** (1 / exponent), seconds / 3600, basis


def _band_seconds(steps: tuple[StepEstimate, ...]) -> dict[str, float] | None:
    if not _all_known(steps, "duration_s", "band"):
        return None
    result = dict.fromkeys(BANDS, 0.0)
    for step in steps:
        result[str(step.band)] += step.duration_s or 0.0
    return result


def _sum_or_none(steps: tuple[StepEstimate, ...], name: str) -> float | None:
    if not steps or not _all_known(steps, name):
        return None
    return sum(getattr(step, name) for step in steps)


def _reasons(steps: tuple[StepEstimate, ...]) -> tuple[str, ...]:
    return tuple(sorted({step.unknown for step in steps if step.unknown}))


def _empty(
    sport: str,
    reason: str,
    duration_s: float | None = None,
    lt1_output_share: float | None = None,
) -> WorkoutEstimate:
    return WorkoutEstimate(
        sport=sport,
        steps=(),
        duration_s=duration_s,
        distance_m=None,
        band_seconds=None,
        intensity_factor=None,
        load=None,
        load_basis=None,
        unknown=(reason,),
        lt1_output_share=lt1_output_share,
    )


def estimate_workout(
    description: str,
    sport: Sport,
    thresholds: ZoneSettings,
    *,
    fallback_duration_s: float | None = None,
    heart_rate_load: Callable[[float, float], float | None] | None = None,
) -> WorkoutEstimate:
    """Estimate one planned workout; unknown inputs stay unknown, never raise.

    Only run and ride have evaluable steps. ``fallback_duration_s`` is the unit's
    own planned duration, used only when the steps cannot be parsed.
    ``heart_rate_load(seconds, bpm)`` scores a unit of heart-rate steps like a
    completed heart-rate session (M6 TRIMP, #3918); without its references the
    load stays unknown with ``missing_heart_rate_reference``.
    """
    if sport not in {Sport.RUN, Sport.RIDE}:
        return _empty(sport.value, "sport_without_step_targets", fallback_duration_s)
    try:
        parsed = structured_steps(description)
    except WorkoutTextError as error:
        return _empty(
            sport.value,
            error.reason,
            fallback_duration_s,
            thresholds.lt1_output_share,
        )
    steps = tuple(_estimate_step(step, thresholds, sport) for step in parsed)
    load = factor = basis = None
    reasons = _reasons(steps)
    if _all_known(steps, "duration_s", "intensity"):
        factor, hours, basis = _unit_intensity(steps)
        load = hours * factor**2 * 100
        if heart_rate_load is not None and all(step.kind == "hr" for step in steps):
            load, basis = _heart_rate_load(steps, thresholds, heart_rate_load)
            if load is None:
                reasons = tuple(sorted({*reasons, "missing_heart_rate_reference"}))
    return WorkoutEstimate(
        sport=sport.value,
        steps=steps,
        duration_s=_sum_or_none(steps, "duration_s"),
        distance_m=_sum_or_none(steps, "distance_m"),
        band_seconds=_band_seconds(steps),
        intensity_factor=factor,
        load=load,
        load_basis=basis,
        unknown=reasons,
        lt1_output_share=thresholds.lt1_output_share,
    )


def _heart_rate_load(
    steps: tuple[StepEstimate, ...],
    thresholds: ZoneSettings,
    score: Callable[[float, float], float | None],
) -> tuple[float | None, str | None]:
    """The M6 heart-rate load of heart-rate steps, or (None, None) without references."""
    if not thresholds.lthr:
        return None, None
    total = 0.0
    for step in steps:
        value = score(step.duration_s or 0.0, (step.intensity or 0.0) * thresholds.lthr)
        if value is None:
            return None, None
        total += value
    return total, "heart_rate_trimp"


# A single-value target (no range) is read as this share either side of it.
SINGLE_TARGET_SHARE = 0.025


@dataclass(frozen=True)
class TargetRange:
    """Absolute bounds of one planned step's target, or why there are none.

    ``metric`` is ``watts``, ``heartrate`` or ``speed`` (m/s); ``low`` and
    ``high`` are in W, bpm or m/s; ``high`` is ``math.inf`` for the open top
    zone. Ramps have no single range.
    """

    metric: str | None = None
    low: float | None = None
    high: float | None = None
    unknown: str | None = None


def step_target_range(
    step: Mapping[str, Any], thresholds: ZoneSettings, sport: Sport
) -> TargetRange:
    """Bounds of a parsed workout step's target from the athlete's thresholds."""
    if step.get("ramp"):
        return TargetRange(unknown="ramp")
    text, kind = str(step["target"]), str(step["kind"])
    target = _resolve_target(step, thresholds, sport)
    if ":" in text and kind == "pace":
        return _pace_range(text) or TargetRange(unknown="pace_unit_unknown")
    if target.unknown or target.intensity is None:
        return TargetRange(unknown=target.unknown or "unsupported_target")
    bounds = _fraction_bounds(text, kind, target.intensity, thresholds)
    reference = {
        "power": ("watts", thresholds.ftp),
        "hr": ("heartrate", hr_reference(thresholds)),
        "pace": ("speed", thresholds.threshold_pace),
    }[kind]
    metric, value = reference
    if not value:
        return TargetRange(unknown=f"missing_{kind}_threshold")
    return _widened(metric, bounds[0] * value, bounds[1] * value)


def _fraction_bounds(
    text: str, kind: str, intensity: float, zones: ZoneSettings
) -> tuple[float, float]:
    """Lower and upper bound as fractions of the threshold."""
    first = text.split()[0]
    zone = _ZONE.fullmatch(first)
    if zone:
        limits = _limits(kind, zones)
        low_zone, high_zone = int(zone[1]), int(zone[2] or zone[1])
        low = limits[low_zone - 2] / 100 if low_zone > 1 else 0.0
        # The top zone is open: it has no upper bound.
        high = limits[high_zone - 1] / 100 if high_zone <= len(limits) else math.inf
        return low, max(high, low)
    match = _PERCENT.fullmatch(first) or _ABSOLUTE.fullmatch(first)
    if match is None:
        return intensity, intensity
    mean = _mean(match)
    numbers = (float(match[1]), float(match[2] or match[1]))
    return (
        intensity * min(numbers) / mean,
        intensity * max(numbers) / mean,
    )


def hr_reference(zones: ZoneSettings) -> float | None:
    """The heart rate an HR intensity of 1.0 means: LTHR, else its assumed share."""
    if zones.lthr:
        return zones.lthr
    return zones.max_hr * LTHR_SHARE_OF_MAX_HR if zones.max_hr else None


def _pace_range(text: str) -> TargetRange | None:
    unit = _PACE_UNIT.search(text)
    times = [int(m) * 60 + int(s) for m, s in _PACE.findall(text)]
    if unit is None or not times or not all(times):
        return None
    metres = 1000.0 if unit[1] == "KM" else _MILE_M
    speeds = [metres / time for time in times]
    return _widened("speed", min(speeds), max(speeds))


def _widened(metric: str, low: float, high: float) -> TargetRange:
    if math.isfinite(high) and high - low <= 1e-9:
        low, high = low * (1 - SINGLE_TARGET_SHARE), high * (1 + SINGLE_TARGET_SHARE)
    return TargetRange(metric=metric, low=low, high=high)
