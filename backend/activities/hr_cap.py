"""Heart-rate caps of easy run units, stored as percent of the threshold HR.

A run unit of a capped type (``HR_CAP_PERCENT``) stores ``hr_cap``:
``{"percent_lthr": 84, "low_percent_lthr": 65, "source": "default"}``. Only
percentages are stored: the bpm is resolved wherever it is read, checked or
exported, from the lactate threshold HR in effect on the unit's date, so the
watch's own LTHR updates apply without editing a unit. The source says where the
percent comes from: the default table, the athlete's measured first threshold
(profile value ``first_threshold_hr`` in bpm, entered by the athlete, as percent
of today's threshold HR) or an estimated one the athlete adopted (same value,
profile origin ``estimated``). This module
is the only place that holds the cap values and the rules that derive the
measured and the exported ones; prompts, labels, checks and tests read it. Pure.

The optional ``origin`` says whether the cap follows the LT1 rule (``lt1``) or
was set by hand (``manual``, also when missing). ``effective_cap`` is the one
reader: an ``lt1`` cap is the rule of the unit's date, a manual one is clamped
to it (#4523).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any, Final

from backend.canonical.first_threshold import percent_of_lthr
from backend.canonical.planning_fields import HR_CAP

# Default upper limit in percent of the threshold HR by the unit's ``session_focus``.
# The athlete decides these values (easy and long 84 %, #3915: below the LT1
# stand-in of 85 %; endurance "Grundlage" lies below LT1 like easy, #4292);
# change them here only.
HR_CAP_PERCENT: Final[Mapping[str, float]] = {
    "recovery": 80.0,
    "easy": 84.0,
    "endurance": 84.0,
    "long": 84.0,
}
# With a measured or adopted first threshold: the easy, endurance and long cap is that
# threshold's percent of the threshold HR minus this margin (percentage points),
# and the recovery cap is the lower of its default and the easy cap minus the gap.
# The athlete decides no margin: the cap is LT1 itself (#4254, was 3 since #3915).
MEASURED_MARGIN_PCT: Final = 0.0
RECOVERY_BELOW_EASY_PCT: Final = 7.0
# The lower bound of the exported range, in percent of the threshold HR, never
# above the cap minus the gap (percentage points): a wide range so that only the
# cap alerts the athlete on the watch.
EXPORT_FLOOR_PERCENT: Final = 65.0
EXPORT_FLOOR_BELOW_CAP_PCT: Final = 15.0
SOURCE_DEFAULT: Final = "default"
SOURCE_MEASURED: Final = "measured"
SOURCE_ESTIMATED: Final = "estimated"
SOURCES: Final = (SOURCE_DEFAULT, SOURCE_MEASURED, SOURCE_ESTIMATED)
_SOURCE_LABELS: Final = {
    SOURCE_DEFAULT: "Standard",
    SOURCE_MEASURED: "gemessen",
    SOURCE_ESTIMATED: "geschätzt",
}
HR_CAP_KEY: Final = HR_CAP
PERCENT_KEY: Final = "percent_lthr"
LOW_PERCENT_KEY: Final = "low_percent_lthr"
SOURCE_KEY: Final = "source"
ORIGIN_KEY: Final = "origin"
ORIGIN_LT1: Final = "lt1"
ORIGIN_MANUAL: Final = "manual"
LTHR_LABEL: Final = "LSHF"
# Bounds that keep a stored percent plausible.
_PERCENT_BOUNDS: Final = (20.0, 120.0)


def _floor_tenth(value: float) -> float:
    return math.floor(value * 10 + 1e-9) / 10


def export_floor_percent(cap_percent: float) -> float:
    """The lower bound of the exported range in percent of the threshold HR."""
    return _floor_tenth(
        min(EXPORT_FLOOR_PERCENT, cap_percent - EXPORT_FLOOR_BELOW_CAP_PCT)
    )


def cap_percents(
    first_threshold_pct: float | None, estimated: bool = False
) -> tuple[dict[str, float], str]:
    """The cap percent per capped type and its source.

    ``first_threshold_pct`` is the athlete's first threshold as percent of the
    threshold HR on its measurement date; ``estimated`` says it is an adopted
    estimate, not a measurement. Without one, or when it gives an implausible
    cap, the default table applies.
    """
    if first_threshold_pct is not None:
        easy = _floor_tenth(first_threshold_pct - MEASURED_MARGIN_PCT)
        recovery = min(
            HR_CAP_PERCENT["recovery"], _floor_tenth(easy - RECOVERY_BELOW_EASY_PCT)
        )
        floor_ok = (
            export_floor_percent(recovery) >= _PERCENT_BOUNDS[0]
            and export_floor_percent(easy) >= _PERCENT_BOUNDS[0]
        )
        if floor_ok and recovery >= _PERCENT_BOUNDS[0] and easy <= 100.0:
            return {
                focus: recovery if focus == "recovery" else easy
                for focus in HR_CAP_PERCENT
            }, SOURCE_ESTIMATED if estimated else SOURCE_MEASURED
    return dict(HR_CAP_PERCENT), SOURCE_DEFAULT


def hr_cap(percent: float, source: str = SOURCE_DEFAULT) -> dict[str, Any]:
    """The cap value to store for a cap percent: percentages and the source only."""
    return {
        PERCENT_KEY: percent,
        LOW_PERCENT_KEY: export_floor_percent(percent),
        SOURCE_KEY: source,
    }


def effective_caps(
    first_threshold_pct: float | None, estimated: bool = False
) -> dict[str, dict[str, Any]]:
    """The cap value to store for each capped type; it follows the LT1 rule."""
    percents, source = cap_percents(first_threshold_pct, estimated)
    return {
        focus: {**hr_cap(percent, source), ORIGIN_KEY: ORIGIN_LT1}
        for focus, percent in percents.items()
    }


def rule_cap(
    focus: str, lthr: float | None, lt1: float | None, estimated: bool = False
) -> dict[str, Any]:
    """The cap the LT1 rule gives ``focus`` for the LT1 and threshold HR of one day.

    The same arithmetic as ``cap_percents``: the LT1 as percent of ``lthr``;
    without both, or with an implausible share, the default table.
    """
    share = percent_of_lthr(lt1, lthr) if lt1 and lthr else None
    percents, source = cap_percents(share, estimated)
    return hr_cap(percents[focus], source)


def rule_cap_bpm(
    focus: str, lthr: float | None, lt1: float | None, estimated: bool = False
) -> int | None:
    """The bpm of ``rule_cap`` for that day's threshold HR; None without one."""
    if not lthr or lthr <= 0:
        return None
    return resolve_bpm(rule_cap(focus, lthr, lt1, estimated)[PERCENT_KEY], lthr)


def without_origin(cap: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The cap's values without its origin: what a provider receives."""
    if cap is None:
        return None
    return {key: value for key, value in cap.items() if key != ORIGIN_KEY}


def without_cap_origins(value: Any) -> Any:
    """``value`` with the origin of every ``hr_cap`` in it dropped: a Coach or
    MCP client never sets it, the server derives it (#4523)."""
    if isinstance(value, list):
        return [without_cap_origins(item) for item in value]
    if not isinstance(value, Mapping):
        return value
    return {
        key: without_origin(item)
        if key == HR_CAP_KEY and isinstance(item, Mapping)
        else without_cap_origins(item)
        for key, item in value.items()
    }


def effective_cap(
    unit: Mapping[str, Any],
    lthr: float | None,
    lt1: float | None = None,
    estimated: bool = False,
) -> dict[str, Any] | None:
    """The cap every reader uses for ``unit`` with the LTHR and LT1 of its date.

    An ``lt1`` cap is the rule of that day (recovery follows the easy cap); a
    manual one keeps its percent, clamped to a real LT1's rule with its lower
    bound kept below. Without a plausible LT1 a manual cap is not clamped: the
    default table is no LT1, and an older rule's cap stays for the athlete to
    update (outdated_caps). Without a known threshold HR the stored cap stays.
    """
    cap = stored_cap(unit)
    if cap is None or not lthr or lthr <= 0:
        return cap
    focus = str(unit.get("session_focus") or "").strip().casefold()
    rule = rule_cap(focus, lthr, lt1, estimated)
    if cap.get(ORIGIN_KEY) == ORIGIN_LT1:
        return {**rule, ORIGIN_KEY: ORIGIN_LT1}
    if rule[SOURCE_KEY] == SOURCE_DEFAULT:
        return cap
    limit = rule[PERCENT_KEY]
    if cap[PERCENT_KEY] <= limit:
        return cap
    low = min(cap[LOW_PERCENT_KEY], export_floor_percent(limit))
    return {**cap, PERCENT_KEY: limit, LOW_PERCENT_KEY: low}


def with_origin(
    unit: Mapping[str, Any],
    lthr: float | None,
    lt1: float | None = None,
    estimated: bool = False,
) -> dict[str, Any] | None:
    """The unit's stored cap with an origin: a stored one is kept, else ``lt1``
    when it equals the rule of its date exactly, else ``manual``."""
    cap = stored_cap(unit)
    if cap is None or ORIGIN_KEY in cap:
        return cap
    focus = str(unit.get("session_focus") or "").strip().casefold()
    follows = cap == rule_cap(focus, lthr, lt1, estimated)
    return {**cap, ORIGIN_KEY: ORIGIN_LT1 if follows else ORIGIN_MANUAL}


def resolve_bpm(percent: float, lthr: float | None) -> int | None:
    """The bpm of ``percent`` of ``lthr``, rounded half up; None without a threshold HR."""
    if not lthr or lthr <= 0:
        return None
    return math.floor(percent * lthr / 100 + 0.5)


def resolved_range(
    cap: Mapping[str, Any], lthr: float | None
) -> tuple[int, int] | None:
    """The cap's (low, high) in bpm for ``lthr``, or None when no threshold HR is known."""
    high = resolve_bpm(cap[PERCENT_KEY], lthr)
    low = resolve_bpm(cap[LOW_PERCENT_KEY], lthr)
    return None if high is None or low is None else (low, high)


def percent_text(percent: float) -> str:
    return f"{percent:g}"


def normalize_hr_cap(value: object) -> dict[str, Any]:
    """The stored cap of a request value; ``ValueError`` when it is malformed."""
    keys = {PERCENT_KEY, LOW_PERCENT_KEY, SOURCE_KEY}
    if not isinstance(value, Mapping) or set(value) - {ORIGIN_KEY} != keys:
        raise ValueError("hr_cap needs percent_lthr, low_percent_lthr and source")
    origin = value.get(ORIGIN_KEY)
    if origin not in (None, ORIGIN_LT1, ORIGIN_MANUAL):
        raise ValueError("hr_cap origin is lt1 or manual")
    percent, low, source = (
        value[PERCENT_KEY],
        value[LOW_PERCENT_KEY],
        value[SOURCE_KEY],
    )
    for number in (percent, low):
        if (
            isinstance(number, bool)
            or not isinstance(number, int | float)
            or not math.isfinite(number)
            or not _PERCENT_BOUNDS[0] <= number <= _PERCENT_BOUNDS[1]
        ):
            raise ValueError("hr_cap needs plausible percentages")
    if low >= percent or source not in SOURCES:
        raise ValueError("hr_cap needs a lower bound below the cap and a known source")
    return {
        PERCENT_KEY: float(percent),
        LOW_PERCENT_KEY: float(low),
        SOURCE_KEY: source,
        **({} if origin is None else {ORIGIN_KEY: origin}),
    }


def stored_cap(unit: Mapping[str, Any]) -> dict[str, Any] | None:
    """The valid cap stored on a unit payload, or None (a malformed one counts as none)."""
    value = unit.get(HR_CAP_KEY)
    focus = str(unit.get("session_focus") or "").strip().casefold()
    if value is None or focus not in HR_CAP_PERCENT:
        # A cap left over from another focus does not apply.
        return None
    try:
        return normalize_hr_cap(value)
    except ValueError:
        return None


def cap_label(cap: Mapping[str, Any], lthr: float | None = None) -> str:
    """The card text: percent first, then the currently resolved bpm, then the source.

    For example ``≤ 87 % LSHF · 142 bpm · Standard``; without a known threshold
    HR only the percent is shown.
    """
    bpm = resolve_bpm(cap[PERCENT_KEY], lthr)
    parts = [f"≤ {percent_text(float(cap[PERCENT_KEY]))} % {LTHR_LABEL}"]
    if bpm is not None:
        parts.append(f"{bpm} bpm")
    parts.append(_SOURCE_LABELS[cap[SOURCE_KEY]])
    return " · ".join(parts)


def cap_rule_text(
    percents: Mapping[str, float], source: str, lt1_stored: bool = False
) -> str:
    """The rule that gave ``percents`` (from ``cap_percents``), with its numbers (#4255)."""
    if source == SOURCE_DEFAULT:
        why = (
            "stored LT1 gives no cap (no run LTHR or implausible)"
            if lt1_stored
            else "no measured or adopted LT1"
        )
        return f"{why}: default {cap_table_text()} {LTHR_LABEL}"
    margin = f" - {percent_text(MEASURED_MARGIN_PCT)}" if MEASURED_MARGIN_PCT else ""
    return (
        f"easy, endurance, long ≤ LT1 % {LTHR_LABEL}{margin} = {percent_text(percents['easy'])} %; "
        f"recovery ≤ min({percent_text(HR_CAP_PERCENT['recovery'])}, easy - "
        f"{percent_text(RECOVERY_BELOW_EASY_PCT)}) = {percent_text(percents['recovery'])} %"
    )


def cap_table_text() -> str:
    """The default caps of all capped types in one line, derived from the table."""
    return ", ".join(
        f"{focus} ≤{percent_text(percent)} %"
        for focus, percent in HR_CAP_PERCENT.items()
    )
