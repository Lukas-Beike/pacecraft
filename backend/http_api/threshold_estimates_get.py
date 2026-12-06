"""Authenticated GET route of the LT1 and LT2 estimates over one window (#4518)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.http_api.route_table import Access, Route, RouteRequest
from backend.performance.threshold_estimates import ThresholdEstimates

DEFAULT_WEEKS = 8


class ThresholdEstimatesGetRoutes:
    """Read what the athlete's own sessions say about LT1 and LT2; nothing is stored."""

    def __init__(self, estimates: Callable[[], ThresholdEstimates]) -> None:
        self._estimates = estimates

    def routes(self) -> list[Route]:
        return [
            Route(
                "GET",
                "/api/thresholds/estimates",
                Access.SESSION,
                self._read,
                heavy=True,
            )
        ]

    def _read(self, handler: Any, request: RouteRequest) -> None:
        """The LT1 and LT2 estimates of each sport over one window.

        Request: query `weeks` (optional): 6, 8 (default) or 12; no body.

        Response: 200 with `weeks`, `from` and `to` (the window's first and last
        day) and `sports` (`run`, `ride`), each with `lt1` and `lt2`: a list of
        rows `method` (`dfa_alpha1`, `step_test`, `steady_sessions`,
        `critical_speed`, `critical_power`, `garmin`), `status` (`ok`, `unknown`),
        `reason` (null when ok), `values` (`heart_rate_bpm`,
        `pace_seconds_per_km`, `power_w`; only the known ones), `sessions`,
        `from` and `to` (the sessions the value rests on, null where it has none),
        `quality` (`good`, `low`, null), `spread_pct`, `in_effect` (the value in
        effect comes from this method) and `adopt`, the exact request bodies: for
        `lt1` `{"percent_lthr", "window_weeks"}` or `{"step_test",
        "heart_rate_bpm"}` of `POST /api/profile/first-threshold/adopt`, for `lt2`
        `{"sport", "source", "value", "shown", "window_weeks"}` (with
        `activity_id` for a step test) of `POST /api/zones/lt2/adopt`, one per
        value. Critical speed and power also carry `durations_s` (the best-effort
        durations), DFA-α1 LT2 `range`. Every method reads the same window; the
        step test is the last good one in it, Garmin's value its current one.
        Nothing is stored.

        Errors: 400 "Das Fenster muss 6, 8 oder 12 Wochen lang sein." for another
        `weeks`.
        """
        given = request.query.get("weeks")
        try:
            weeks = int(given[0]) if given else DEFAULT_WEEKS
        except ValueError:
            weeks = 0
        handler.send_json(200, self._estimates().read(weeks))
