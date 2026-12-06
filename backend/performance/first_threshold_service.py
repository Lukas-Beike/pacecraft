"""The athlete's first threshold estimate (DFA-a1) and its explicit adoption.

The estimate is derived from the stored per-session results of chest-strap RR
intervals; it is never stored on its own. The athlete adopts it with an
explicit action, which stores it in bpm (#3915) with the origin ``estimated``
and its method and window as the run LT1 valid from today, through the threshold
change use case (#4518): the same receipt and one undo batch as the Schwellen
editor. A measured value is replaced only when that request says so. The Coach
adopts it on the athlete's own request through the same path (#3956).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, timedelta
from typing import Any

from backend.athlete.threshold_change import ThresholdChange
from backend.canonical.first_threshold import (
    ORIGIN_ESTIMATED,
    ORIGIN_MEASURED,
    first_threshold_bpm,
    first_threshold_origin,
    first_threshold_percent,
    stored_bpm,
)
from backend.canonical.vocabulary import DfaQuality, Sport
from backend.db import activity_detail_store
from backend.errors import AppError
from backend.performance.first_threshold_estimate import (
    ESTIMATE_DAYS,
    FirstThresholdEstimate,
    SessionThreshold,
    estimate_view,
    first_threshold_estimate,
    window_days,
)

type LthrResolver = Callable[[date | None], float | None]


class FirstThresholdService:
    """Read the athlete-level estimate and adopt it on the athlete's request."""

    def __init__(
        self,
        manager: Any,
        profile_service: Any,
        lthr_resolver: Callable[[], LthrResolver],
        today: Callable[[], date],
        threshold_change: Callable[[], ThresholdChange],
    ) -> None:
        self._threshold_change = threshold_change
        self._manager = manager
        self._profile_service = profile_service
        self._lthr_resolver = lthr_resolver
        self._today = today

    def _estimate(
        self, days: int = ESTIMATE_DAYS
    ) -> tuple[FirstThresholdEstimate | None, LthrResolver]:
        today = self._today()
        with self._manager.reader() as db:
            rows = activity_detail_store.first_threshold_results(
                db,
                since=today - timedelta(days=days - 1),
                until=today,
                sport=Sport.RUN,
            )
        resolver = self._lthr_resolver()
        sessions = [
            SessionThreshold(row.day, estimate, quality)
            for row in rows
            if (estimate := row.result.estimate_bpm) is not None
            and (quality := row.result.quality) is not None
        ]
        return (
            first_threshold_estimate(sessions, lambda day: resolver(day), today, days),
            resolver,
        )

    def estimate(self, days: int = ESTIMATE_DAYS) -> dict[str, Any] | None:
        """The estimate of the last ``days`` as shown to the athlete and the Coach, or None."""
        estimate, resolver = self._estimate(days)
        return estimate_view(estimate, resolver(None))

    def adopt(
        self, payload: object, step_test: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        """Store the shown estimate as the first threshold, with the origin estimated.

        With ``step_test`` (a session id) the value is that step test's good LT1
        (#3833), passed in already read as ``step_test`` so the detail read stays
        outside the writer lease; ``heart_rate_bpm`` is the shown value. An estimate
        shown for the window ``window_weeks`` (6, 8 or 12) is checked against that
        window; without it the 60 days of the profile read apply (#4518).
        """
        if not isinstance(payload, dict):
            raise AppError(400, "Die Anfrage muss ein Objekt sein.")
        # The shown value is checked and stored under one profile lease.
        with (
            self._profile_service.mutation_coordinator,
            self._manager.unit_of_work() as db,
        ):
            return self._adopt(db, payload, step_test)

    def _adopt(
        self, db: Any, payload: dict[str, Any], step_test: Mapping[str, Any] | None
    ) -> dict[str, Any]:
        weeks = payload.get("window_weeks")
        days = ESTIMATE_DAYS if weeks is None else window_days(weeks)
        estimate, resolver = self._estimate(days)
        if payload.get("step_test") is not None:
            bpm = _step_test_bpm(payload, step_test)
            method: dict[str, Any] = {
                "method": "step_test",
                "activity_id": str(payload["step_test"]),
            }
        elif estimate is None:
            raise AppError(409, "Es liegt keine Schätzung der ersten Schwelle vor.")
        elif (
            first_threshold_percent(payload.get("percent_lthr"))
            != estimate.percent_lthr
        ):
            raise AppError(
                409, "Die Schätzung hat sich geändert. Bitte die Anzeige aktualisieren."
            )
        else:
            bpm = _estimate_bpm(estimate.percent_lthr, resolver(None))
            method = {
                "method": "dfa_alpha1",
                "window_days": days,
                "sessions": estimate.sessions,
            }
        profile = self._profile_service.get_from_db(db)
        origin = first_threshold_origin(profile)
        view = estimate_view(estimate, resolver(None))
        if origin == ORIGIN_ESTIMATED and stored_bpm(profile) == bpm:
            # Already stored: no profile write and no history entry.
            return {
                "profile": profile,
                "first_threshold_estimate": view,
                "adopted": False,
            }
        if origin == ORIGIN_MEASURED and payload.get("replace_measured") is not True:
            raise AppError(
                409,
                "Ein gemessener Wert ist gespeichert. Zum Ersetzen bitte bestätigen.",
            )
        receipt = self._threshold_change().change(
            db,
            {Sport.RUN.value: {"lt1_hr": bpm}},
            lt1_origin=ORIGIN_ESTIMATED,
            estimate=method,
        )
        return {
            "profile": self._profile_service.get_from_db(db),
            "first_threshold_estimate": view,
            "adopted": True,
            "threshold_receipt": receipt,
        }


def _estimate_bpm(percent: float, run_lthr: float | None) -> float:
    """The estimate's percent of LTHR in bpm of today's run threshold HR (#3915)."""
    bpm = None if not run_lthr else first_threshold_bpm(round(percent * run_lthr / 100))
    if bpm is None:
        raise AppError(409, "Ohne LSHF lässt sich der Wert nicht speichern.")
    return bpm


def _step_test_bpm(
    payload: Mapping[str, Any], tested: Mapping[str, Any] | None
) -> float:
    """The step test's good LT1 heart rate (#3833), stored in bpm (#3915)."""
    value = (tested or {}).get("lt1") or {}
    if value.get("status") != "ok" or value.get("quality") != DfaQuality.GOOD.value:
        raise AppError(
            409, "Dieser Stufentest liefert keinen guten Wert der ersten Schwelle."
        )
    if payload.get("heart_rate_bpm") != value.get("heart_rate_bpm"):
        raise AppError(
            409, "Die Schätzung hat sich geändert. Bitte die Anzeige aktualisieren."
        )
    bpm = first_threshold_bpm(value.get("heart_rate_bpm"))
    if bpm is None:
        raise AppError(409, "Der Wert der ersten Schwelle ist nicht plausibel.")
    return bpm
