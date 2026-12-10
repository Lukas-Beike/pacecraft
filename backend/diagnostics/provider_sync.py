"""Diagnostic projection of the last sync and plan sync of each active provider."""

from __future__ import annotations

import re
from typing import Any, Final

from backend.canonical.vocabulary import GARMIN_ID, INTERVALS_ID, WAHOO_ID
from backend.sync.intervals_nutrition_push import last_ok_at
from backend.sync.jobs import last_completed_jobs

_INPUT_PROVIDERS: Final = (GARMIN_ID, WAHOO_ID)
_PLAN_PUSH: Final = "plan_push"
_WORD: Final = re.compile(r"[a-z][a-z0-9_]{0,39}")


def summarize_garmin_errors(entries: Any) -> dict[str, Any]:
    """The stored Garmin error entries of the last sync by source and by code,
    counts only: never the message text (#4735). A name outside the known
    word shape counts as ``other``."""
    by_source: dict[str, int] = {}
    by_code: dict[str, int] = {}
    kept = [entry for entry in entries or () if isinstance(entry, dict)]
    skipped = sum(1 for entry in kept if entry.get("skipped") is True)
    for entry in kept:
        source = _word(entry.get("source"))
        by_source[source] = by_source.get(source, 0) + 1
        code = _word(entry.get("error_code") or "unclassified")
        by_code[code] = by_code.get(code, 0) + 1
    return {
        "total": len(kept),
        # Sources the rate-limit wait held back without a request (#4760).
        "skipped": skipped,
        "by_source": by_source,
        "by_code": by_code,
    }


def _word(value: Any) -> str:
    text = str(value or "")
    return text if _WORD.fullmatch(text) else "other"


def summarize_provider_sync(db: Any) -> dict[str, dict[str, str | None]]:
    """Report timestamps only, never provider text.

    ``last_sync_at`` is the last successful refresh of Garmin and Wahoo. For
    Intervals.icu it is the last time the nutrition-totals push had no pending
    day (#4867), so a day without diary changes stays fresh and a stuck day
    does not. ``last_plan_sync_at`` is the last completed ``plan_push`` job of
    each provider.
    """
    refreshes = {
        row["provider"]: row["finished_at"]
        for row in db.execute(
            "SELECT provider, MAX(finished_at) AS finished_at "
            "FROM provider_refresh_history "
            "WHERE status IN ('success', 'partial') GROUP BY provider"
        ).fetchall()
    }
    pushes: dict[str, dict[str, str]] = {}
    for row in last_completed_jobs(db):
        pushes.setdefault(row["provider"], {})[row["type"]] = row["finished_at"]
    report: dict[str, dict[str, str | None]] = {}
    for provider in (*_INPUT_PROVIDERS, INTERVALS_ID):
        jobs = pushes.get(provider, {})
        report[provider] = {
            "last_sync_at": (
                refreshes.get(provider)
                if provider in _INPUT_PROVIDERS
                else last_ok_at(db)
            ),
            "last_plan_sync_at": jobs.get(_PLAN_PUSH),
        }
    return report
