"""A training block's nutrition by calendar week, up to 12 months (#4914).

The MCP client reviews a block from the app's own values: Verlauf's day rows
(``get_week_summary``) averaged per calendar week as its chart does, the
period's deficit card and own expenditure from the energy view's fit scale,
the Körper series' weight and body fat with their edge means, and the existing
7-day energy availability at each week's last day. No new method.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from typing import Any, Final

from backend.athlete.body_records import weight_trend
from backend.errors import AppError
from backend.nutrition.energy_balance import EnergyInputs
from backend.nutrition.energy_guard import energy_availability
from backend.nutrition.energy_inputs import resolve_body

# Verlauf's periods; 365 days give about 53 calendar weeks.
REVIEW_DAYS: Final = (28, 91, 182, 365)
_MEANS: Final = ("intake_kcal", "expenditure_kcal", "balance_kcal")
_MACROS: Final = ("carbs_g", "protein_g", "fat_g")
_BODY: Final = ("weight_kg", "body_fat_pct")


def validated_days(days: Any) -> int:
    """The period of a pack read (``weeks``, ``sources``): one of ``REVIEW_DAYS``."""
    if type(days) is not int or days not in REVIEW_DAYS:
        raise AppError(
            400, "days muss 28, 91, 182 oder 365 sein.", reason="invalid_pack_request"
        )
    return days


def week_start(day: date) -> date:
    """The Monday of ``day``: a Verlauf week is a calendar week (#3930)."""
    return day - timedelta(days=day.weekday())


def availability_weeks(
    inputs: EnergyInputs, first: date, last: date
) -> dict[str, dict[str, Any] | None]:
    """Each calendar week's 7-day energy availability, by week start: the
    energy view's own value at the week's last day up to ``last``, with the
    lean mass in effect that day (``resolve_body``)."""
    weights = {d: v.weight_kg for d, v in inputs.days.items() if v.weight_kg}
    trend = weight_trend(weights)
    result: dict[str, dict[str, Any] | None] = {}
    monday = week_start(first)
    while monday <= last:
        end = min(monday + timedelta(days=6), last)
        body = resolve_body(inputs, trend, end)
        result[monday.isoformat()] = energy_availability(
            inputs, body["lean_mass_kg"] if body else None, end
        )
        monday += timedelta(days=7)
    return result


def _mean(values: Sequence[float], digits: int) -> float | None:
    return round(statistics.fmean(values), digits) if values else None


def _week_row(
    days: Sequence[Mapping[str, Any]],
    body: Mapping[str, Mapping[str, float]],
    availability: dict[str, Any] | None,
) -> dict[str, Any]:
    """One calendar week: the means and day counts of Verlauf's chart, the
    macro means of the logged days, the week's mean weight and body fat and
    its energy availability."""
    row: dict[str, Any] = {
        "week_start": week_start(date.fromisoformat(days[0]["date"])).isoformat(),
        "first_day": days[0]["date"],
        "last_day": days[-1]["date"],
        "days": len(days),
        # The days the energy model counts (#4922).
        "counted_days": sum(
            1 for day in days if (day.get("day_status") or {}).get("counted")
        ),
    }
    for key in (*_MEANS, *_MACROS):
        values = [day[key] for day in days if day.get(key) is not None]
        row[key] = _mean(values, 0 if key in _MEANS else 1)
        if key in _MEANS:
            row[f"{key[:-5]}_days"] = len(values)
    for key in _BODY:
        values = [body[key][day["date"]] for day in days if day["date"] in body[key]]
        row[key] = _mean(values, 1)
        row[f"{key}_count"] = len(values)
    row["energy_availability"] = availability and {
        "kcal_per_kg_ffm": availability["kcal_per_kg_ffm"],
        "days": availability["days"],
        "below_30": availability["below"],
    }
    return row


def _streaks(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Runs of consecutive weeks under 30 kcal per kg fat-free mass."""
    runs: list[dict[str, Any]] = []
    previous = False
    for row in rows:
        below = bool((row["energy_availability"] or {}).get("below_30"))
        if below and previous:
            runs[-1]["last_week"] = row["week_start"]
            runs[-1]["weeks"] += 1
        elif below:
            runs.append(
                {
                    "first_week": row["week_start"],
                    "last_week": row["week_start"],
                    "weeks": 1,
                }
            )
        previous = below
    return runs


def _body_series(window: Mapping[str, Any]) -> dict[str, dict[str, float]]:
    """Each Körper series' values by ISO day."""
    return {
        key: {
            point["date"]: point["value"]
            for series in window["metrics"][key]
            for point in series["points"]
            if point["value"] is not None
        }
        for key in _BODY
    }


def weekly_review(
    summary: Mapping[str, Any],
    scale: Mapping[str, Any] | None,
    body_window: Mapping[str, Any],
    availability: Mapping[str, dict[str, Any] | None],
) -> dict[str, Any]:
    """The weekly rows of Verlauf's ``summary`` with the period's deficit card
    and own expenditure (``scale``, the fit scale of that period), the Körper
    window's edge means and the low-EA streaks. Pure."""
    weeks: dict[str, list[Mapping[str, Any]]] = {}
    for day in summary["days"]:
        key = week_start(date.fromisoformat(day["date"])).isoformat()
        weeks.setdefault(key, []).append(day)
    body = _body_series(body_window)
    rows = [_week_row(days, body, availability.get(key)) for key, days in weeks.items()]
    return {
        "values": "Fuelcraft's local values (own energy model, diary, body records)",
        "start": summary["start_date"],
        "end": summary["end_date"],
        "days": len(summary["days"]),
        "expenditure_source": summary["expenditure_source"],
        # The period's sum; a week row's balance_kcal is a mean per day.
        "balance_sum_kcal": summary["balance_kcal"],
        "balance_sum_days": summary["balance_days"],
        "own_kcal": scale.get("own_kcal") if scale else None,
        "own_band_kcal": scale.get("own_band_kcal") if scale else None,
        "deficit": scale.get("deficit") if scale else None,
        "body_edge_means": {
            "start": body_window["start"],
            "end": body_window["end"],
            **{key: body_window["metrics"][key][0]["edge_means"] for key in _BODY},
        },
        "low_ea_streaks": _streaks(rows),
        "anomalies": summary.get("anomalies", []),
        "weeks": rows,
    }


def read_weekly_review(
    days: Any,
    *,
    week_summary: Callable[[int], Mapping[str, Any]],
    energy_view: Callable[[str | None, str | None], Mapping[str, Any]],
    body_history: Callable[[int | None], Mapping[str, Any]],
    availability: Callable[[int], Mapping[str, dict[str, Any] | None]],
) -> dict[str, Any]:
    """The weekly review of the last ``days`` closed days from the app's reads."""
    days = validated_days(days)
    key = f"{days}d"
    summary = week_summary(days)
    view = energy_view(None, key)
    body = body_history(days if days > 91 else None)
    return weekly_review(
        summary,
        (view.get("fit_scale") or {}).get(key),
        body["windows"][key],
        availability(days),
    )
