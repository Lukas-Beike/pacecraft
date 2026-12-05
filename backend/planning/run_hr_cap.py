"""What is wrong with the heart-rate cap of a Coach-written easy run unit.

A run unit whose set ``session_focus`` has a cap (``HR_CAP_PERCENT``) needs
``hr_cap``: a percent not above the effective cap (the default table, or the
athlete's measured first threshold), the exported lower bound that belongs to it
and the source of the cap; a cap whose origin is ``lt1`` follows the rule and is
right by construction (#4523). Only percentages are stored and checked: the bpm is
resolved from the threshold HR in effect on the unit's date wherever it is read
or exported, so a threshold change never makes a stored unit wrong. Each problem
names the value to write. Pure, no I/O.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final

from backend.activities.hr_cap import (
    HR_CAP_KEY,
    HR_CAP_PERCENT,
    LOW_PERCENT_KEY,
    ORIGIN_KEY,
    ORIGIN_LT1,
    PERCENT_KEY,
    SOURCE_DEFAULT,
    SOURCE_KEY,
    cap_percents,
    effective_caps,
    export_floor_percent,
    hr_cap,
    normalize_hr_cap,
    percent_text,
    resolve_bpm,
    stored_cap,
    without_origin,
)
from backend.canonical.first_threshold import (
    first_threshold_estimated,
)
from backend.canonical.planning_fields import SESSION_FOCUS
from backend.canonical.vocabulary import Sport
from backend.planning.sport import planned_sport_environment

MISSING: Final = "missing"
MALFORMED: Final = "malformed"
TOO_HIGH: Final = "too_high"
SOURCE_MISMATCH: Final = "source_mismatch"
LOW_MISMATCH: Final = "low_mismatch"
# A Coach or MCP row's bpm of its effective cap on the unit's date (#4286).
RESOLVED_BPM_KEY: Final = "hr_cap_resolved_bpm"


OUTDATED_CAPS_NOTE: Final = (
    "These planned run units still store a heart-rate cap of an older rule: a "
    "default above today's default, or a measured or estimated cap below "
    "today's cap. stored_bpm and current_bpm are both caps in bpm on the unit's "
    "date. A lower cap may be intentional (heat, a return after "
    "illness) or follow a threshold HR that moved: keep one the athlete chose. Offer the update to current_percent_lthr "
    "in a turn the athlete starts; never change them unasked."
)


def outdated_caps(
    units: Iterable[Mapping[str, Any]],
    first_threshold_pct: float | None = None,
    estimated: bool = False,
    lthr_for: Callable[[Mapping[str, Any]], float | None] = lambda unit: None,
) -> list[dict[str, Any]]:
    """Capped run units whose stored cap an older rule set.

    A default cap above today's default, or a measured or estimated cap below
    today's effective cap of the same source. Non-blocking: the guard re-checks
    only units the Coach writes, so such a unit keeps its cap until the athlete
    agrees. With ``lthr_for`` (the threshold HR on the unit's date) both caps
    also come in bpm (#4286).
    """
    percents, source = cap_percents(first_threshold_pct, estimated)
    found = []
    for unit in units:
        focus = capped_focus(unit)
        cap = None if focus is None else stored_cap(unit)
        # A cap that follows the LT1 rule is never outdated (#4523).
        if focus is None or cap is None or cap.get(ORIGIN_KEY) == ORIGIN_LT1:
            continue
        if cap[SOURCE_KEY] == SOURCE_DEFAULT:
            current = HR_CAP_PERCENT[focus]
            outdated = cap[PERCENT_KEY] > current
        else:
            current = percents[focus]
            outdated = cap[SOURCE_KEY] == source and cap[PERCENT_KEY] < current
        if not outdated:
            continue
        lthr = lthr_for(unit)
        bpm = {
            name: value
            for name, value in (
                ("stored_bpm", resolve_bpm(cap[PERCENT_KEY], lthr)),
                ("current_bpm", resolve_bpm(current, lthr)),
            )
            if value is not None
        }
        found.append(
            {
                "id": str(unit.get("local_id") or unit.get("id") or ""),
                "date": str(unit.get("date") or unit.get("starts_at_local") or "")[:10],
                "name": str(unit.get("name") or ""),
                "focus": focus,
                "stored_percent_lthr": cap[PERCENT_KEY],
                "stored_source": cap[SOURCE_KEY],
                "current_percent_lthr": current,
                **bpm,
            }
        )
    return found


def with_resolved_caps(
    units: Iterable[Any],
    cap_for: Callable[[Mapping[str, Any]], tuple[Any, float | None]],
) -> list[Any]:
    """Units whose run cap is the effective cap of their date (``cap_for``),
    without the server-only origin, with the bpm it resolves to as
    ``RESOLVED_BPM_KEY`` when a threshold HR is known (#4286, #4523)."""
    resolved = []
    for unit in units:
        capped = isinstance(unit, Mapping) and capped_focus(unit) is not None
        if not capped or stored_cap(unit) is None:
            resolved.append(unit)
            continue
        cap, lthr = cap_for(unit)
        bpm = None if cap is None else resolve_bpm(cap[PERCENT_KEY], lthr)
        resolved.append(
            {**unit, HR_CAP_KEY: without_origin(cap)}
            | ({} if bpm is None else {RESOLVED_BPM_KEY: bpm})
        )
    return resolved


def capped_focus(unit: Mapping[str, Any]) -> str | None:
    """The set focus of a run unit when its type has a cap, else None."""
    if planned_sport_environment(unit)[0] is not Sport.RUN:
        return None
    focus = str(unit.get(SESSION_FOCUS) or "").strip().casefold()
    return focus if focus in HR_CAP_PERCENT else None


def cap_problem(
    unit: Mapping[str, Any],
    first_threshold_pct: float | None = None,
    estimated: bool = False,
) -> dict[str, Any] | None:
    """The problem of one run unit's cap with the value to write, or None if right."""
    focus = capped_focus(unit)
    if focus is None:
        return None
    percents, source = cap_percents(first_threshold_pct, estimated)
    limit = percents[focus]
    base: dict[str, Any] = {
        "focus": focus,
        "limit_percent_lthr": limit,
        "cap_source": source,
        "expected": hr_cap(limit, source),
    }
    raw = unit.get(HR_CAP_KEY)
    if raw is None:
        return {**base, "reason": MISSING}
    try:
        cap = normalize_hr_cap(raw)
    except ValueError:
        return {**base, "reason": MALFORMED}
    if cap.get(ORIGIN_KEY) == ORIGIN_LT1:
        # It resolves to the rule of its date wherever it is read (#4523).
        return None
    if cap[PERCENT_KEY] > limit:
        return {**base, "reason": TOO_HIGH, "stored": cap}
    if cap[SOURCE_KEY] != source:
        return {**base, "reason": SOURCE_MISMATCH, "stored": cap}
    if cap[LOW_PERCENT_KEY] != export_floor_percent(cap[PERCENT_KEY]):
        return {
            **base,
            "reason": LOW_MISMATCH,
            "stored": cap,
            "expected": hr_cap(cap[PERCENT_KEY], source),
        }
    return None


def problems(
    units: Iterable[Mapping[str, Any]],
    first_threshold_pct: float | None = None,
    estimated: bool = False,
) -> list[tuple[Mapping[str, Any], dict[str, Any]]]:
    """Each capped run unit with a wrong cap, with its problem."""
    found = []
    for unit in units:
        problem = cap_problem(unit, first_threshold_pct, estimated)
        if problem is not None:
            found.append((unit, problem))
    return found


def message(problem: Mapping[str, Any]) -> str:
    """The text that tells the Coach what to write."""
    expected = problem["expected"]
    value = (
        f"{{percent_lthr: {percent_text(expected[PERCENT_KEY])}, "
        f"low_percent_lthr: {percent_text(expected[LOW_PERCENT_KEY])}, "
        f"source: {expected[SOURCE_KEY]}}}"
    )
    limit = percent_text(problem["limit_percent_lthr"])
    reason = {
        MISSING: "has no hr_cap",
        MALFORMED: "has a malformed hr_cap",
        TOO_HIGH: f"has an hr_cap above {limit} %",
        SOURCE_MISMATCH: f"has an hr_cap whose source is not {problem['cap_source']}",
        LOW_MISMATCH: "has an hr_cap whose lower bound does not belong to its percent",
    }[problem["reason"]]
    return (
        f"Run unit '{problem['focus']}' {reason}: write hr_cap {value} "
        f"(cap source {problem['cap_source']}). Percentages only; the bpm follows "
        "the athlete's current lactate threshold HR."
    )


def profile_run_caps(
    profile: Mapping[str, Any], percent: float | None
) -> dict[str, dict[str, Any]]:
    """The cap value to store per capped type for the athlete's profile.

    ``percent`` is its stored first threshold as percent of today's run
    threshold HR (``ProfileService.first_threshold_percent``).
    """
    return effective_caps(percent, first_threshold_estimated(profile))
