"""How much of a window's training carries a local load (issue #4588).

A session without a local load adds nothing to the fitness curve (M7). Strength
sessions often have none: unrated, or the athlete's TSS per AU not yet
calibrated (card M6 v4). ``load_coverage`` names those sessions with the reason
the last local-load pass stored (``load_gap`` of the summary, see
``backend.performance.local_tss.strength_gaps``) and the share of the window's
duration that has no load, so a consumer can say the curve is understated.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Any, Final

from backend.canonical.activity_summary import (
    summary_leading_duration_s,
    summary_local_date,
)
from backend.performance.fitness_fatigue import has_load
from backend.performance.local_tss import NO_TSS_SPORTS, SESSION_RPE_SPORTS

# A note is due when more than this share of the loadable duration has no load.
UNLOADED_DURATION_SHARE_THRESHOLD: Final = 0.2
RECENT_DAYS: Final = 7
# A strength session without load and without a stored reason: the last pass has
# not covered it yet, or the store rejected its value.
REASON_NO_STORED_LOAD: Final = "no_stored_load"
_NO_LOAD_BY_DESIGN: Final = frozenset(sport.value for sport in NO_TSS_SPORTS)
_STRENGTH: Final = frozenset(sport.value for sport in SESSION_RPE_SPORTS)


def _in_window(
    summaries: Sequence[Mapping[str, Any]], start: date, end: date, timezone: str
) -> list[Mapping[str, Any]]:
    return [
        summary
        for summary in summaries
        if start.isoformat() <= summary_local_date(summary, timezone) <= end.isoformat()
    ]


def strength_load_coverage(
    summaries: Sequence[Mapping[str, Any]], timezone: str, *, list_missing: bool = True
) -> dict[str, Any]:
    """The strength sessions of ``summaries`` with a local load and why the rest have none.

    ``missing`` (unless ``list_missing`` is off) lists each session newest first
    with its ``reason`` code; an uncalibrated one also has the calibration
    ``pairs`` found, the ``required_pairs`` and its ``rpe``.
    """
    strength = [row for row in summaries if row.get("sport") in _STRENGTH]
    missing = [
        {
            "session_id": row.get("id"),
            "date": summary_local_date(row, timezone),
            "reason": REASON_NO_STORED_LOAD,
            **(row.get("load_gap") or {}),
        }
        for row in strength
        if not has_load(row)
    ]
    missing.sort(key=lambda item: (item["date"], str(item["session_id"])), reverse=True)
    return {
        "sessions": len(strength),
        "with_load": len(strength) - len(missing),
        **({"missing": missing} if list_missing else {}),
        "reason_counts": dict(
            sorted(Counter(item["reason"] for item in missing).items())
        ),
    }


def _unloaded_share(summaries: Sequence[Mapping[str, Any]]) -> float | None:
    """The duration share of sessions without a load; yoga and ski have none by design."""
    total = unloaded = 0.0
    for row in summaries:
        seconds = summary_leading_duration_s(row)
        if seconds is None or row.get("sport") in _NO_LOAD_BY_DESIGN:
            continue
        total += seconds
        unloaded += 0.0 if has_load(row) else seconds
    return round(unloaded / total, 3) if total else None


def load_coverage(
    summaries: Sequence[Mapping[str, Any]],
    *,
    start: date,
    end: date,
    timezone: str,
    list_missing: bool = True,
) -> dict[str, Any]:
    """Strength load coverage of ``start``..``end`` and its unloaded duration shares.

    ``list_missing`` off keeps the coverage to its counts (the Coach context).

    Only what applies is present: ``strength_load_coverage`` with a strength
    session in the window, ``unloaded_duration_share`` with some duration
    without a load. It gives the share over the last ``RECENT_DAYS`` days and,
    for a longer window, over the window (``None`` without a session) and
    ``above_threshold``, set when either exceeds
    ``UNLOADED_DURATION_SHARE_THRESHOLD``.
    """
    window = _in_window(summaries, start, end, timezone)
    recent = _in_window(
        window, max(start, end - timedelta(days=RECENT_DAYS - 1)), end, timezone
    )
    strength = strength_load_coverage(window, timezone, list_missing=list_missing)
    shares = {"last_7d": _unloaded_share(recent)}
    # A window of up to a week is its own last week.
    if (end - start).days >= RECENT_DAYS:
        shares["window"] = _unloaded_share(window)
    return {
        **({"strength_load_coverage": strength} if strength["sessions"] else {}),
        **(
            {
                "unloaded_duration_share": {
                    **shares,
                    "above_threshold": any(
                        share is not None and share > UNLOADED_DURATION_SHARE_THRESHOLD
                        for share in shares.values()
                    ),
                }
            }
            if any(shares.values())
            else {}
        ),
    }
