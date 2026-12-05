"""Local LT2 estimates (#3273): DFA-a1 at 0.5 and critical speed or power.

The DFA series are built so their crossing is known by design: alpha1 falls by
0.0125 per bpm from 0.75 at 150 bpm, so it reaches 0.5 at exactly 170 bpm. The
critical speed and power cases take their expected values from the M4 card's
reference cases (CS 4 m/s, CP 250 W).
"""

import unittest
from datetime import date, timedelta
from typing import Any
from unittest.mock import ANY, MagicMock, Mock

from canonical_domain_support import provenance, zone_configuration
from performance_day_support import StubReader
from support import dispatch_route

from backend.activities.zone_settings import (
    HR_ZONE_LIMITS,
    PACE_ZONE_LIMITS,
    POWER_ZONE_LIMITS,
    ZoneSettings,
    effective_zone_configuration,
)
from backend.athlete.first_threshold_store import FirstThresholdStore
from backend.athlete.threshold_change import ThresholdChange
from backend.athlete.zones import ZoneConfigurationService, local_configuration
from backend.canonical.activity_detail import ActivityDfaAlpha1, DfaWindow
from backend.canonical.first_threshold import ORIGIN_MEASURED
from backend.canonical.vocabulary import (
    DfaQuality,
    Environment,
    MetricKind,
    ProviderId,
    Sport,
    ZoneConfigurationMetric,
)
from backend.coach.context import CoachStructuredContextService
from backend.db import canonical_domain_store
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError
from backend.http_api.athlete_get import AthleteGetRoutes
from backend.http_api.route_table import Access
from backend.http_api.second_threshold_post import (
    ADOPT_PATH,
    DISMISS_OFFER_PATH,
    SecondThresholdPostRoutes,
)
from backend.performance import second_threshold_estimate as lt2
from backend.performance.canonical_current import read_export_thresholds
from backend.performance.second_threshold_service import (
    SecondThresholdService,
)
from backend.performance.threshold_offers import open_offers, threshold_values
from backend.sync.canonical_table_reader import CanonicalTableReader
from backend.sync.garmin_threshold_store import STATE_KEY as GARMIN_STORE_STATE_KEY
from backend.sync.garmin_threshold_store import (
    GarminThresholdStore,
    summarize_garmin_threshold_store,
)
from tests.test_current_thresholds import ZoneSource, _obs
from tests.test_first_threshold_estimate import add_run, open_database
from tests.test_threshold_change import (
    GARMIN_LIMITS,
    garmin_hr,
    local,
    local_hr,
    open_change,
    provider_zones,
)
from tests.test_threshold_change import (
    TODAY as CHANGE_DAY,
)

TODAY = date(2026, 11, 16)


def series(low=150.0, high=180.0, step=0.5, *, start=0.0, stride=30.0):
    """Windows whose alpha1 reaches 0.5 at 170 bpm by design."""
    windows, rate, clock = [], low, start
    while rate <= high:
        windows.append(
            DfaWindow(
                start_s=clock,
                heart_rate_bpm=rate,
                alpha1=round(0.75 - (rate - 150.0) * 0.0125, 4),
                artifact_share=0.0,
            )
        )
        rate += step
        clock += stride
    return tuple(windows)


def stored(windows, *, method=3, estimate=150.0, share=0.01):
    return ActivityDfaAlpha1(
        estimate_bpm=estimate,
        windows=max(len(windows), 1),
        artifact_share=share,
        quality=None if estimate is None else DfaQuality.GOOD,
        method=method,
        series=windows,
    )


class SessionCrossingTests(unittest.TestCase):
    def test_the_crossing_is_the_heart_rate_where_alpha1_reaches_one_half(self) -> None:
        found = lt2.session_second_threshold(stored(series()), TODAY)
        assert found is not None
        self.assertAlmostEqual(found.bpm, 170.0, delta=0.1)
        self.assertIs(found.quality, DfaQuality.GOOD)

    def test_easy_windows_above_075_do_not_move_the_crossing(self) -> None:
        # A long easy cool-down with alpha1 1.2 would pull one line over all windows.
        hard = series()
        easy = tuple(
            DfaWindow(
                start_s=hard[-1].start_s + 30.0 * (i + 1),
                heart_rate_bpm=120.0 + i * 0.2,
                alpha1=1.2,
                artifact_share=0.0,
            )
            for i in range(60)
        )
        found = lt2.session_second_threshold(stored(hard + easy), TODAY)
        assert found is not None
        self.assertAlmostEqual(found.bpm, 170.0, delta=0.1)

    def test_a_row_without_the_series_is_not_evaluated(self) -> None:
        self.assertIsNone(lt2.session_second_threshold(stored((), method=2), TODAY))

    def test_windows_that_never_reach_040_give_no_crossing(self) -> None:
        # Up to 166 bpm alpha1 stays at 0.55 or above.
        self.assertIsNone(
            lt2.session_second_threshold(stored(series(high=166.0)), TODAY)
        )

    def test_a_crossing_below_the_runs_own_first_threshold_is_refused(self) -> None:
        self.assertIsNone(
            lt2.session_second_threshold(stored(series(), estimate=172.0), TODAY)
        )

    def test_low_alpha1_only_in_the_last_quarter_is_drift(self) -> None:
        # The run holds 150 to 168 bpm for its first 75 %, then drifts past 170.
        windows = list(series(high=168.0))
        end = windows[-1].start_s / 0.75
        windows += [
            DfaWindow(
                start_s=end - 30.0 * i,
                heart_rate_bpm=171.0 + i,
                alpha1=0.48 - i * 0.02,
                artifact_share=0.0,
            )
            for i in range(4)
        ]
        self.assertIsNone(lt2.session_second_threshold(stored(tuple(windows)), TODAY))
        # A step test is hard at its end by design (#3833): the drift rule is off.
        windows += [
            DfaWindow(
                start_s=end - 30.0 * i,
                heart_rate_bpm=171.0 + i,
                alpha1=0.48 - i * 0.02,
                artifact_share=0.0,
            )
            for i in range(4, 6)
        ]
        self.assertIsNone(lt2.session_second_threshold(stored(tuple(windows)), TODAY))
        found = lt2.session_second_threshold(
            stored(tuple(windows)), TODAY, late_drift=False
        )
        assert found is not None
        self.assertAlmostEqual(found.bpm, 170.0, delta=1.0)

    def test_artifacts_lower_the_quality(self) -> None:
        found = lt2.session_second_threshold(stored(series(), share=0.04), TODAY)
        assert found is not None
        self.assertIs(found.quality, DfaQuality.LOW)


class AthleteLevelTests(unittest.TestCase):
    def runs(self, count, *, start=1):
        return [
            (TODAY - timedelta(days=start + i), stored(series())) for i in range(count)
        ]

    def test_three_good_runs_give_their_median_in_bpm(self) -> None:
        result = lt2.dfa_second_threshold(self.runs(3), TODAY)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["heart_rate_bpm"], 170)
        self.assertEqual(result["sessions"], 3)
        self.assertEqual(result["quality"], "low")  # five runs make it good
        self.assertEqual(
            lt2.dfa_second_threshold(self.runs(5), TODAY)["quality"], "good"
        )

    def test_two_runs_are_unknown_and_name_runs_not_yet_evaluated(self) -> None:
        older = [(TODAY - timedelta(days=9), stored((), method=2))]
        result = lt2.dfa_second_threshold(self.runs(2) + older, TODAY)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(
            result["reason"],
            "nur 2 von 3 nötigen harten Läufen, in denen DFA-α1 mit guter Qualität "
            "unter 0,5 fällt (3 Läufe mit Brustgurt in 60 Tagen, 1 noch nicht ausgewertet)",
        )
        self.assertNotIn("heart_rate_bpm", result)

    def test_chest_strap_runs_that_stay_above_one_half_are_counted_but_do_not_qualify(
        self,
    ) -> None:
        # #4134: many chest-strap runs, none hard enough; the reason says so.
        easy = [
            (TODAY - timedelta(days=1 + i), stored(series(high=165.0)))
            for i in range(4)
        ]
        result = lt2.dfa_second_threshold(easy, TODAY)
        self.assertEqual(
            result["reason"],
            "nur 0 von 3 nötigen harten Läufen, in denen DFA-α1 mit guter Qualität "
            "unter 0,5 fällt (4 Läufe mit Brustgurt in 60 Tagen)",
        )
        self.assertEqual(result["sessions"], 0)
        self.assertIn(
            "(1 Lauf mit Brustgurt in 60 Tagen)",
            lt2.dfa_second_threshold(easy[:1], TODAY)["reason"],
        )

    def test_runs_outside_60_days_do_not_count(self) -> None:
        result = lt2.dfa_second_threshold(self.runs(3, start=58), TODAY)
        self.assertEqual(result["status"], "unknown")

    def test_a_median_not_above_the_first_threshold_is_unknown(self) -> None:
        result = lt2.dfa_second_threshold(
            self.runs(3), TODAY, first_threshold_bpm=171.0
        )
        self.assertEqual(result["status"], "unknown")

    def test_the_dfa_value_carries_the_cited_limits_of_agreement(self) -> None:
        # #3920 C7: Rogers et al. 2021 (R76), -24 to +16 bpm; unknown values carry none.
        result = lt2.dfa_second_threshold(self.runs(3), TODAY)
        self.assertEqual(result["range"]["heart_rate_bpm"], [-24, 16])
        self.assertIn("R76", result["range"]["basis"])
        self.assertNotIn("range", lt2.dfa_second_threshold(self.runs(2), TODAY))


def fit(sport, environment, value, *, residual=0.01, loo=()):
    key = "cs_mps" if sport == "run" else "cp_watts"
    return {
        "sport": sport,
        "environment": environment,
        "status": "ok",
        key: value,
        "efforts": [{"duration_seconds": s} for s in (180, 420, 720)],
        "residuals": [{"duration_seconds": 180, "relative": residual}],
        "sensitivity": {"leave_one_out": [{key: item} for item in loo]},
    }


class CriticalTests(unittest.TestCase):
    def test_critical_speed_is_shown_as_pace(self) -> None:
        # 4 m/s is 250 s per km.
        result = lt2.critical_second_threshold(
            [fit("run", "outdoor", 4.0, loo=(4.05,))], "run"
        )
        self.assertEqual(result["pace_seconds_per_km"], 250)
        self.assertEqual(result["quality"], "good")
        self.assertEqual(result["window_days"], 42)
        self.assertNotIn("heart_rate_bpm", result)
        # No verified source states a CP/CS range (#3920 C7): none is shown.
        self.assertNotIn("range", result)

    def test_rides_take_the_outdoor_fit_before_the_indoor_one(self) -> None:
        fits = [fit("ride", "indoor", 240.0), fit("ride", "outdoor", 250.0)]
        self.assertEqual(lt2.critical_second_threshold(fits, "ride")["power_w"], 250)

    def test_quality_needs_close_efforts_and_a_stable_leave_one_out(self) -> None:
        for kwargs in ({"residual": 0.016}, {"loo": (258.0,)}):
            with self.subTest(**kwargs):
                result = lt2.critical_second_threshold(
                    [fit("ride", "outdoor", 250.0, **kwargs)], "ride"
                )
                self.assertEqual(result["quality"], "low")

    def test_a_withheld_fit_is_unknown_with_its_reason(self) -> None:
        withheld = {
            "sport": "run",
            "environment": "outdoor",
            "status": "insufficient_data",
            "reason": "Keine unabhängigen 3, 7, 12-Minuten-Belastungen in 42 Tagen.",
        }
        result = lt2.critical_second_threshold([withheld], "run")
        self.assertEqual(
            result, {"status": "unknown", "reason": withheld["reason"], "sessions": 0}
        )


class ServiceTests(unittest.TestCase):
    manager: object
    counter: int

    def setUp(self) -> None:
        open_database(self)

    def service(self, records=(), first_threshold_hr=None, lthr=160.0):
        profile = Mock()
        profile.get.return_value = (
            {}
            if first_threshold_hr is None
            else {"first_threshold_hr": first_threshold_hr}
        )
        return SecondThresholdService(
            self.manager,
            profile,
            lambda: lambda _day: lthr,
            lambda _days: list(records),
            lambda: TODAY,
        )

    def test_stored_series_give_the_dfa_value_and_rides_name_runs_only(self) -> None:
        for days in (2, 5, 9):
            add_run(self, days, stored(series()))
        result = self.service().estimates()
        self.assertEqual(result["run"]["dfa_alpha1"]["heart_rate_bpm"], 170)
        # No steady runs near 170 bpm: the pace stays unknown, the pulse shows.
        self.assertIsNone(result["run"]["dfa_alpha1"]["pace_seconds_per_km"])
        self.assertEqual(result["ride"]["dfa_alpha1"]["reason"], "nur aus Läufen")
        self.assertEqual(result["run"]["critical_speed"]["status"], "unknown")
        self.assertIn("42 Tagen", result["run"]["critical_speed"]["reason"])
        self.assertEqual(set(result["ride"]), {"dfa_alpha1", "critical_power"})

    def test_the_shared_90_day_read_leaves_the_estimates_unchanged(self) -> None:
        # #3920: the curve records are read for 90 days, the one window the
        # performance context shares; rows older than 42 days stay out of the fit.
        days = []
        old = (TODAY - timedelta(days=75)).isoformat()
        points = [
            {
                "duration_seconds": seconds,
                "watts": watts,
                "start_seconds": 0.0,
                "coverage": 1.0,
                "status": "ok",
            }
            for seconds, watts in (
                (180, 330.0),
                (420, 290.0),
                (720, 275.0),
                (1200, 262.0),
            )
        ]
        row = {
            "sport": "ride",
            "environment": "outdoor",
            "date": old,
            "activity_id": "old",
            "power_profile": {"status": "ok", "duration_curve": points},
        }
        profile = Mock()
        profile.get.return_value = {}

        def estimates(records):
            return SecondThresholdService(
                self.manager,
                profile,
                lambda: lambda _day: 160.0,
                lambda window: days.append(window) or list(records),
                lambda: TODAY,
            ).estimates()

        self.assertEqual(estimates([row]), estimates([]))
        self.assertEqual(days, [90, 90])
        self.assertEqual(
            estimates([row])["ride"]["critical_power"]["status"], "unknown"
        )

    def test_a_session_uses_its_series_record_and_old_rows_are_not_evaluated(
        self,
    ) -> None:
        shared = add_run(self, 3, stored((), method=2, estimate=150.0))
        add_run(self, 3, stored(series()), provider="wahoo", session=shared)
        add_run(self, 4, stored((), method=2, estimate=151.0))
        result = self.service().estimates()["run"]["dfa_alpha1"]
        self.assertEqual(
            result["reason"],
            "nur 1 von 3 nötigen harten Läufen, in denen DFA-α1 mit guter Qualität "
            "unter 0,5 fällt (2 Läufe mit Brustgurt in 60 Tagen, 1 noch nicht ausgewertet)",
        )

    def test_the_stored_first_threshold_bounds_the_value(self) -> None:
        for days in (2, 5, 9):
            add_run(self, days, stored(series()))
        # A stored 171 bpm lies above the 170 bpm crossing (#3915: stored in bpm).
        result = self.service(first_threshold_hr="171", lthr=180.0).estimates()
        self.assertEqual(result["run"]["dfa_alpha1"]["status"], "unknown")


ESTIMATES = {"run": {"dfa_alpha1": {"status": "unknown", "reason": "x", "sessions": 0}}}


class VisibilityTests(unittest.TestCase):
    def read_profile(self, service):
        handler, profile, competitions = Mock(), Mock(), Mock()
        profile.get.return_value = {}
        competitions.list.return_value = []
        routes = AthleteGetRoutes(
            Mock,
            lambda: profile,
            lambda: competitions,
            Mock,
            Mock,
            Mock(),
            second_threshold_service=service,
        )
        self.assertTrue(dispatch_route(routes, handler, "/api/profile"))
        return handler.send_json.call_args.args[1]

    def test_the_profile_read_carries_the_estimates_and_survives_a_failure(
        self,
    ) -> None:
        service = Mock()
        service.estimates.return_value = ESTIMATES
        self.assertEqual(self.read_profile(lambda: service)["lt2_estimates"], ESTIMATES)
        service.estimates.side_effect = RuntimeError("synthetic failure")
        self.assertIsNone(self.read_profile(lambda: service)["lt2_estimates"])

    def test_the_coach_sees_the_estimates_and_a_failure_leaves_them_out(self) -> None:
        performance = Mock()
        performance.current_performance.return_value = {"ftp": 260}

        def current(read):
            return CoachStructuredContextService(
                Mock(), Mock(), Mock(), Mock(), performance, lt2_estimates=read
            )._current_performance(None)

        self.assertEqual(current(lambda: ESTIMATES)["lt2_estimates"], ESTIMATES)

        def failing():
            raise RuntimeError("synthetic failure")

        self.assertNotIn("lt2_estimates", current(failing))

    def test_the_profile_carries_the_offers_and_survives_a_failure(self) -> None:
        service = Mock()
        service.estimates.return_value = ESTIMATES
        service.offers.return_value = [{"key": "lt2:run:pace:garmin:250"}]
        payload = self.read_profile(lambda: service)
        self.assertEqual(
            payload["threshold_offers"], [{"key": "lt2:run:pace:garmin:250"}]
        )
        service.offers.assert_called_with(ESTIMATES)
        service.offers.side_effect = RuntimeError("synthetic failure")
        self.assertIsNone(self.read_profile(lambda: service)["threshold_offers"])

    def test_the_coach_lists_the_offers_without_the_dismissal_key(self) -> None:
        performance = Mock()
        performance.current_performance.return_value = {"ftp": 260}
        offers = [{"key": "k", "threshold": "lt2", "value": 170}]
        current = CoachStructuredContextService(
            Mock(),
            Mock(),
            Mock(),
            Mock(),
            performance,
            lt2_estimates=lambda: ESTIMATES,
            threshold_offers=lambda read: offers if read == ESTIMATES else [],
        )._current_performance(None)
        self.assertEqual(
            current["threshold_offers"], [{"threshold": "lt2", "value": 170}]
        )


RUN_ESTIMATES = {
    "run": {
        "dfa_alpha1": {
            "status": "ok",
            "heart_rate_bpm": 169,
            "pace_seconds_per_km": 256,
            "sessions": 5,
            "window_days": 60,
        },
        "critical_speed": {"status": "unknown", "reason": "x", "sessions": 0},
    },
    "ride": {
        "dfa_alpha1": {"status": "unknown", "reason": "nur aus Läufen", "sessions": 0},
        "critical_power": {"status": "ok", "power_w": 271},
    },
}
RECEIPT = {
    "changes": [{"id": "c1"}],
    "text": "LT2 169 bpm",
    "hints": [],
    "previews": [],
}


class FakeZones:
    """The zone service's two calls the adoption makes; saves are kept."""

    def __init__(self, *configurations):
        self.items = configurations
        self.saved = []

    def configurations(self):
        return self.items

    def save_adopted(self, payload):
        self.saved.append(payload)
        local_configuration({**payload, "valid_from": TODAY.isoformat()})
        return {"configuration": payload, "change": {"id": 1}}


def zone(
    metric,
    threshold,
    *,
    local=False,
    origin=None,
    limits=None,
    percent=None,
    maximum=None,
):
    payload = {
        "sport": "run" if metric != "power" else "ride",
        "metric": metric,
        "threshold": threshold,
        "maximum": maximum,
        "limits": limits,
        "percent_limits": percent,
        "threshold_origin": origin,
    }
    configuration = local_configuration(payload)
    if local:
        return configuration
    from dataclasses import replace

    from backend.canonical.records import Provenance
    from backend.canonical.vocabulary import ProviderId, RecordingOrigin, SourceKind

    return replace(
        configuration,
        provenance=Provenance(
            provider=ProviderId.GARMIN,
            source_kind=SourceKind.PROVIDER_REPORTED,
            source_record_id="zones",
            recorded_by=RecordingOrigin.GARMIN,
            retrieved_at=None,
            label=None,
        ),
    )


class AdoptTests(unittest.TestCase):
    def adopt(self, zones, **payload):
        self.changer = Mock(**{"change.return_value": RECEIPT})
        service = SecondThresholdService(
            MagicMock(),
            MagicMock(),
            Mock(),
            lambda _days: [],
            lambda: TODAY,
            zones=lambda: zones,
            threshold_change=lambda: self.changer,
        )
        service.estimates = lambda: RUN_ESTIMATES  # type: ignore[method-assign]
        return service.adopt(payload)

    def test_one_value_goes_through_the_threshold_change_with_origin_and_window(
        self,
    ) -> None:
        zones = FakeZones(
            zone("heart_rate", 165, percent=[80, 89, 94, 100, 103, 110], maximum=190)
        )
        result = self.adopt(
            zones, sport="run", source="dfa_alpha1", value="heart_rate", shown=169
        )
        self.assertEqual({"threshold_receipt": RECEIPT}, result)
        self.changer.change.assert_called_once_with(
            ANY,
            {"run": {"lt2_hr": 169}},
            threshold_origin="dfa_alpha1",
            estimate={"method": "dfa_alpha1", "window_days": 60, "sessions": 5},
        )
        self.assertEqual([], zones.saved)

    def test_pace_goes_in_seconds_per_km_and_power_in_watts(self) -> None:
        zones = FakeZones(zone("pace", 3.8, percent=[78, 88, 94, 100, 106, 999]))
        self.adopt(zones, sport="run", source="dfa_alpha1", value="pace", shown=256)
        self.assertEqual(
            {"run": {"lt2_pace": 256}}, self.changer.change.call_args.args[1]
        )
        self.adopt(
            zones, sport="ride", source="critical_power", value="power", shown=271
        )
        self.assertEqual(
            ({"ride": {"ftp": 271}}, "critical_power"),
            (
                self.changer.change.call_args.args[1],
                self.changer.change.call_args.kwargs["threshold_origin"],
            ),
        )

    def test_refusals_name_their_reason(self) -> None:
        hr = zone("heart_rate", 165, percent=[80, 89, 94, 100, 103, 110])
        cases = [
            ({"shown": 170}, (hr,), "lt2_changed"),
            (
                {},
                (
                    zone(
                        "heart_rate",
                        168,
                        local=True,
                        percent=[80, 89, 94, 100, 103, 110],
                    ),
                ),
                "lt2_replace_local",
            ),
            (
                {},
                (zone("heart_rate", 158, percent=[80, 89, 94, 100, 103, 110]),),
                "lt2_deviation",
            ),
        ]
        for extra, configurations, reason in cases:
            with self.subTest(reason=reason):
                payload = {
                    "sport": "run",
                    "source": "dfa_alpha1",
                    "value": "heart_rate",
                    "shown": 169,
                    **extra,
                }
                with self.assertRaises(AppError) as raised:
                    self.adopt(FakeZones(*configurations), **payload)
                self.assertEqual(
                    (raised.exception.status, raised.exception.reason), (409, reason)
                )
                self.changer.change.assert_not_called()

    def test_confirmations_let_the_same_requests_through(self) -> None:
        # 169 against 158 bpm is 7 % (F9); an entered value needs replace_local.
        for configuration, flag in (
            (
                zone("heart_rate", 158, percent=[80, 89, 94, 100, 103, 110]),
                "confirm_deviation",
            ),
            (
                zone(
                    "heart_rate", 168, local=True, percent=[80, 89, 94, 100, 103, 110]
                ),
                "replace_local",
            ),
        ):
            with self.subTest(flag=flag):
                zones = FakeZones(configuration)
                self.adopt(
                    zones,
                    sport="run",
                    source="dfa_alpha1",
                    value="heart_rate",
                    shown=169,
                    **{flag: True},
                )
                self.changer.change.assert_called_once()

    def test_an_adopted_estimate_is_replaced_without_asking(self) -> None:
        zones = FakeZones(
            zone(
                "heart_rate",
                167,
                local=True,
                origin="dfa_alpha1",
                percent=[80, 89, 94, 100, 103, 110],
            )
        )
        self.adopt(
            zones, sport="run", source="dfa_alpha1", value="heart_rate", shown=169
        )
        self.changer.change.assert_called_once()

    def test_a_good_step_test_lt2_is_adopted_only_on_request_with_the_dfa_origin(
        self,
    ) -> None:
        # #3833: the run step test's LT2 goes through the same adoption path.
        tests = {
            "good": {
                "lt2": {
                    "status": "ok",
                    "heart_rate_bpm": 171,
                    "pace_seconds_per_km": 265,
                    "quality": "good",
                }
            },
            "low": {
                "lt2": {
                    "status": "ok",
                    "heart_rate_bpm": 171,
                    "pace_seconds_per_km": 265,
                    "quality": "low",
                }
            },
        }
        reads = []

        def reader(activity_id):
            reads.append(activity_id)
            return tests.get(activity_id)

        zones = FakeZones(
            zone("heart_rate", 165, percent=[80, 89, 94, 100, 103, 110], maximum=190)
        )
        changer = Mock(**{"change.return_value": RECEIPT})
        service = SecondThresholdService(
            MagicMock(),
            MagicMock(),
            Mock(),
            lambda _days: [],
            lambda: TODAY,
            zones=lambda: zones,
            threshold_change=lambda: changer,
        )
        changer.change.assert_not_called()
        service.adopt(
            {
                "sport": "run",
                "source": "step_test",
                "value": "heart_rate",
                "shown": 171,
                "activity_id": "good",
            },
            reader,
        )
        changer.change.assert_called_once_with(
            ANY,
            {"run": {"lt2_hr": 171}},
            threshold_origin="dfa_alpha1",
            estimate={"method": "step_test", "activity_id": "good"},
        )
        for payload, reason in (
            ({"activity_id": "low", "shown": 171}, "lt2_unknown"),
            ({"activity_id": "good", "shown": 170}, "lt2_changed"),
            ({"activity_id": "none", "shown": 171}, "lt2_unknown"),
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                service.adopt(
                    {
                        "sport": "run",
                        "source": "step_test",
                        "value": "heart_rate",
                        **payload,
                    },
                    reader,
                )
            self.assertEqual(raised.exception.reason, reason)
        with self.assertRaises(AppError) as raised:
            service.adopt(
                {
                    "sport": "ride",
                    "source": "step_test",
                    "value": "power",
                    "shown": 1,
                    "activity_id": "good",
                },
                reader,
            )
        self.assertEqual(raised.exception.status, 400)
        changer.change.assert_called_once()

    def test_unknown_sources_values_and_estimates_are_refused(self) -> None:
        zones = FakeZones(zone("power", 265, percent=[55, 75, 90, 105, 120, 150, 999]))
        for payload, status in (
            ({"sport": "ride", "source": "dfa_alpha1", "value": "heart_rate"}, 400),
            (
                {
                    "sport": "run",
                    "source": "critical_speed",
                    "value": "pace",
                    "shown": 250,
                },
                409,
            ),
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.adopt(zones, **payload)
            self.assertEqual(raised.exception.status, status)


class AdoptThroughThresholdChangeTests(unittest.TestCase):
    """#4518: an adopted LT2 is the Schwellen editor's change on the real use case."""

    manager: Any
    zones: ZoneConfigurationService
    lt1_store: Any
    change: Any

    def setUp(self) -> None:
        open_change(self)
        self.service = SecondThresholdService(
            self.manager,
            MagicMock(**{"get.return_value": {}}),
            Mock(),
            lambda _days: [],
            lambda: CHANGE_DAY,
            zones=lambda: self.zones,
            threshold_change=lambda: self.change,
        )

    def adopt(self, bpm=174, **payload):
        dfa = {"status": "ok", "heart_rate_bpm": bpm, "sessions": 4, "window_days": 60}
        pace = {"status": "ok", "pace_seconds_per_km": 256}
        self.service.estimates = lambda: {  # type: ignore[method-assign]
            "run": {"dfa_alpha1": {**dfa, **pace}},
            "ride": {"critical_power": {"status": "ok", "power_w": 271}},
        }
        return self.service.adopt(
            {
                "sport": "run",
                "source": "dfa_alpha1",
                "value": "heart_rate",
                "shown": bpm,
                **payload,
            }
        )

    def test_own_percent_zones_follow_and_the_estimate_is_recorded(self) -> None:
        local_hr(self, maximum=190, percent_limits=[80, 90, 100, 105, 111.7])
        result = self.adopt(replace_local=True)
        self.assertEqual(["threshold_receipt"], list(result))
        receipt = result["threshold_receipt"]
        self.assertTrue(receipt["text"].startswith("LT2 174 bpm · HF-Zonen angepasst"))
        found = local(self)
        # The top percent follows the own 190 bpm maximum: 190 / 174 = 109.1 %.
        self.assertEqual(
            (174.0, 190.0, (80.0, 90.0, 100.0, 105.0, 109.1), "dfa_alpha1"),
            (
                found.threshold,
                found.maximum,
                found.percent_limits,
                found.threshold_origin,
            ),
        )
        self.assertEqual(
            (("method", "dfa_alpha1"), ("sessions", "4"), ("window_days", "60")),
            found.threshold_estimate,
        )
        self.assertEqual(
            ["zone_configuration"], [c["entity_type"] for c in receipt["changes"]]
        )
        self.assertEqual([], receipt["previews"])

    def test_the_same_value_from_another_source_is_adopted_once(self) -> None:
        # 174 bpm in effect from another source, then the DFA-α1 row shows 174
        # bpm too: the adoption moves "gilt" to the estimate (#4518 review);
        # adopting it again changes nothing.
        percents = [80, 90, 100, 105, 110, 999]
        sources = {
            "entered": lambda: local_hr(
                self, threshold=174, percent_limits=percents[:-1]
            ),
            "local garmin": lambda: self.zones.save_adopted(
                {
                    "sport": "run",
                    "metric": "heart_rate",
                    "threshold": 174,
                    "percent_limits": percents,
                    "threshold_origin": "garmin",
                }
            ),
            "provider": lambda: provider_zones(self, garmin_hr(threshold=174.0)),
        }
        for name, seed in sources.items():
            with self.subTest(source=name):
                self.setUp()
                seed()
                first = self.adopt(replace_local=name == "entered")
                self.assertEqual(1, len(first["threshold_receipt"]["changes"]))
                found = local(self)
                self.assertEqual(
                    (None, "dfa_alpha1"),
                    (found.provenance.provider, found.threshold_origin),
                )
                again = self.adopt()["threshold_receipt"]
                self.assertEqual([], again["changes"])

    def test_an_own_indoor_set_needs_the_confirmation_and_keeps_its_marks(
        self,
    ) -> None:
        percents = [80, 90, 100, 105, 110]
        # The general set is an adopted estimate: only the indoor one is entered.
        self.zones.save_adopted(
            {
                "sport": "run",
                "metric": "heart_rate",
                "threshold": 170,
                "percent_limits": [*percents, 999],
                "threshold_origin": "dfa_alpha1",
            }
        )
        local_hr(self, threshold=165, environment="indoor", percent_limits=percents)
        with self.assertRaises(AppError) as raised:
            self.adopt()
        self.assertEqual("lt2_replace_local", raised.exception.reason)
        self.assertIn("Indoor", raised.exception.message)
        self.assertEqual(170.0, local(self).threshold)
        self.adopt(replace_local=True)
        indoor = local(self, Environment.INDOOR)
        # Moved along (165 / 170 of 174), but not the estimate itself.
        self.assertEqual(
            (169.0, None), (round(indoor.threshold), indoor.threshold_origin)
        )

    def test_garmin_bpm_zones_stay_and_the_receipt_previews_them(self) -> None:
        provider_zones(self, garmin_hr())
        receipt = self.adopt()["threshold_receipt"]
        text = (
            "HF-Zonen bleiben: Z1 ≤ 130 → 133, Z2 ≤ 145 → 148, "
            "Z3 ≤ 155 → 159, Z4 ≤ 166 → 170"
        )
        self.assertEqual([text], [preview["text"] for preview in receipt["previews"]])
        found = local(self)
        self.assertEqual((174.0, GARMIN_LIMITS), (found.threshold, found.limits))

    def test_pace_and_power_are_the_editors_values(self) -> None:
        pace = self.adopt(value="pace", shown=256)["threshold_receipt"]
        self.assertTrue(pace["text"].startswith("LT2 4:16 /km"))
        with self.manager.reader() as db:
            stored = self.zones.effective_on(
                db, ZoneConfigurationMetric.PACE, Sport.RUN, indoor=False
            )
        # 256 s per km is 1000 / 256 = 3.906 m/s.
        self.assertAlmostEqual(3.906, getattr(stored, "threshold", 0.0), places=3)
        ride = self.adopt(
            sport="ride",
            source="critical_power",
            value="power",
            shown=271,
            confirm_deviation=True,
        )["threshold_receipt"]
        self.assertTrue(ride["text"].startswith("FTP 271 W"))

    def test_the_threshold_changes_own_refusals_are_not_zone_limit_errors(self) -> None:
        self.lt1_store.save(Sport.RUN, 160.0, ORIGIN_MEASURED)
        with self.assertRaises(AppError) as raised:
            self.adopt(155, confirm_deviation=True)
        self.assertEqual(
            (400, "Die LSHF muss über der ersten Schwelle (160 bpm) liegen.", None),
            (raised.exception.status, str(raised.exception), raised.exception.reason),
        )
        # A local maximum below the new LT2 is refused with its own message and
        # nothing is stored; before #4518 this was the 409 lt2_zone_limits.
        local_hr(
            self, threshold=165, maximum=168, limits=[130, 145, 155, 165, 166, 168]
        )
        with self.assertRaises(AppError) as raised:
            self.adopt(174, replace_local=True, confirm_deviation=True)
        self.assertEqual(
            (400, "Die maximale Herzfrequenz darf nicht unter der LSHF liegen."),
            (raised.exception.status, str(raised.exception)),
        )
        self.assertEqual(165.0, local(self).threshold)


GOOD_DFA = {
    "status": "ok",
    "heart_rate_bpm": 170,
    "pace_seconds_per_km": 256,
    "sessions": 4,
    "window_days": 60,
    "spread_pct": 3.2,
    "quality": "good",
    "to": "2026-11-15",
}
GOOD_LT1 = {
    "percent_lthr": 88.0,
    "bpm": 150,
    "sessions": 5,
    "quality": "good",
    "to": "2026-11-14",
    "spread_pct": 2.0,
}


def offer_estimates(dfa=None, cs=None, cp=None):
    unknown = {"status": "unknown", "reason": "x", "sessions": 0}
    return {
        "run": {"dfa_alpha1": dfa or unknown, "critical_speed": cs or unknown},
        "ride": {"dfa_alpha1": unknown, "critical_power": cp or unknown},
    }


def offer_keys(offers):
    return [offer["key"] for offer in offers]


class OfferTests(unittest.TestCase):
    """#4135: a known, good candidate at least the notice step from the value in effect."""

    def test_new_values_are_offered_with_their_basis_and_adopt_body(self) -> None:
        values = {
            "in_effect": {"run": {"heart_rate": 165, "pace": 262}},
            "garmin": {"ride": {"power": {"value": 280, "date": "2026-11-10"}}},
        }
        offers = open_offers(offer_estimates(dfa=GOOD_DFA), GOOD_LT1, 145.0, values, ())
        self.assertEqual(
            offer_keys(offers),
            [
                "lt1:run:heart_rate:dfa_alpha1:150",
                "lt2:run:heart_rate:dfa_alpha1:170",
                "lt2:run:pace:dfa_alpha1:256",
                "lt2:ride:power:garmin:280",
            ],
        )
        lt1, hr, _pace, garmin = offers
        self.assertEqual(lt1["adopt"], {"percent_lthr": 88.0})
        self.assertEqual((lt1["current"], lt1["window_days"]), (145.0, 60))
        self.assertEqual(
            hr["adopt"],
            {
                "sport": "run",
                "source": "dfa_alpha1",
                "value": "heart_rate",
                "shown": 170,
            },
        )
        self.assertEqual(
            (hr["current"], hr["sessions"], hr["spread_pct"], hr["newest"]),
            (165, 4, 3.2, "2026-11-15"),
        )
        # Garmin rates no quality and has no session basis; no value in effect is none.
        self.assertEqual(
            (garmin["quality"], garmin["sessions"], garmin["current"]),
            (None, None, None),
        )
        self.assertEqual(garmin["newest"], "2026-11-10")

    def test_changes_below_the_notice_step_are_no_offer(self) -> None:
        cs = {"status": "ok", "pace_seconds_per_km": 250, "quality": "good"}
        cp = {"status": "ok", "power_w": 284, "quality": "good"}
        for in_effect, expected in (
            # 2 bpm, 3 s/km and 5 W are the steps; one less is no change.
            ({"run": {"heart_rate": 169, "pace": 252}, "ride": {"power": 280}}, []),
            (
                {"run": {"heart_rate": 168, "pace": 253}, "ride": {"power": 279}},
                [
                    "lt2:run:heart_rate:dfa_alpha1:170",
                    "lt2:run:pace:critical_speed:250",
                    "lt2:ride:power:critical_power:284",
                ],
            ),
        ):
            with self.subTest(in_effect=in_effect):
                offers = open_offers(
                    offer_estimates(
                        dfa={**GOOD_DFA, "pace_seconds_per_km": None}, cs=cs, cp=cp
                    ),
                    None,
                    None,
                    {"in_effect": in_effect},
                    (),
                )
                self.assertEqual(offer_keys(offers), expected)

    def test_unknown_and_low_quality_candidates_are_no_offer(self) -> None:
        offers = open_offers(
            offer_estimates(
                dfa={**GOOD_DFA, "quality": "low"},
                cp={"status": "ok", "power_w": 300},
            ),
            {**GOOD_LT1, "quality": "low"},
            None,
            {"garmin": {"run": {"heart_rate": None}}},
            (),
        )
        self.assertEqual(offers, [])
        self.assertEqual(
            open_offers(offer_estimates(), {**GOOD_LT1, "bpm": None}, None, {}, ()),
            [],
        )

    def test_a_dismissed_value_stays_dismissed_and_a_new_value_is_offered(
        self,
    ) -> None:
        dismissed = ("lt2:run:heart_rate:dfa_alpha1:170",)
        same = open_offers(offer_estimates(dfa=GOOD_DFA), None, None, {}, dismissed)
        self.assertNotIn(dismissed[0], offer_keys(same))
        moved = open_offers(
            offer_estimates(dfa={**GOOD_DFA, "heart_rate_bpm": 173}),
            None,
            None,
            {},
            dismissed,
        )
        self.assertIn("lt2:run:heart_rate:dfa_alpha1:173", offer_keys(moved))


class ThresholdValueTests(unittest.TestCase):
    """The values in effect and Garmin's own values the offers compare."""

    def test_a_local_value_is_in_effect_and_garmin_keeps_its_own(self) -> None:
        day = TODAY - timedelta(days=3)
        observations = (
            _obs(MetricKind.THRESHOLD_HR, 172.0, ProviderId.GARMIN, Sport.RUN, day),
            # 4 m/s is 250 s per km.
            _obs(MetricKind.THRESHOLD_PACE, 4.0, ProviderId.GARMIN, Sport.RUN, day),
            _obs(MetricKind.FTP, 280.0, ProviderId.GARMIN, Sport.RIDE, day),
        )
        local = zone("heart_rate", 165, local=True, percent=[80, 89, 94, 100, 110])
        values = threshold_values(ZoneSource(observations, ()), None, TODAY, [local])
        self.assertEqual(
            values["in_effect"],
            {"run": {"heart_rate": 165, "pace": 250}, "ride": {"power": 280}},
        )
        self.assertEqual(
            values["garmin"]["run"],
            {
                "heart_rate": {"value": 172, "date": day.isoformat()},
                "pace": {"value": 250, "date": day.isoformat()},
            },
        )
        self.assertEqual(values["garmin"]["ride"]["power"]["value"], 280)


class OfferServiceTests(unittest.TestCase):
    """Dismissal is stored per exact value; adoption of Garmin's value is local."""

    manager: object
    counter: int

    def setUp(self) -> None:
        open_database(self)
        self.values: dict[str, Any] = {
            "in_effect": {"run": {"heart_rate": 165}},
            "garmin": {},
        }
        self.zones = FakeZones(
            zone(
                "heart_rate",
                165,
                local=True,
                origin="dfa_alpha1",
                percent=[80, 89, 94, 100, 110],
            )
        )
        self.changer = Mock(**{"change.return_value": RECEIPT})
        self.service = SecondThresholdService(
            self.manager,
            MagicMock(**{"get.return_value": {}}),
            Mock(),
            lambda _days: [],
            lambda: TODAY,
            zones=lambda: self.zones,
            key_values=KeyValueRepository(lambda: "2026-11-16T18:00:00+00:00"),
            threshold_values=lambda: self.values,
            threshold_change=lambda: self.changer,
        )
        self.service.estimates = lambda: offer_estimates(dfa=GOOD_DFA)  # type: ignore[method-assign]

    def test_a_dismissed_offer_is_gone_until_its_value_changes(self) -> None:
        key = "lt2:run:heart_rate:dfa_alpha1:170"
        self.assertIn(key, offer_keys(self.service.offers()))
        left = self.service.dismiss_offer({"key": key})
        self.assertNotIn(key, offer_keys(left))
        self.assertNotIn(key, offer_keys(self.service.offers()))
        with self.assertRaises(AppError) as raised:
            self.service.dismiss_offer({"key": key})
        self.assertEqual(raised.exception.reason, "offer_unknown")
        self.service.estimates = lambda: offer_estimates(  # type: ignore[method-assign]
            dfa={**GOOD_DFA, "heart_rate_bpm": 174}
        )
        self.assertIn(
            "lt2:run:heart_rate:dfa_alpha1:174", offer_keys(self.service.offers())
        )

    def test_garmins_offered_value_is_adopted_as_a_local_value(self) -> None:
        self.values["garmin"] = {
            "run": {"heart_rate": {"value": 168, "date": "2026-11-12"}}
        }
        (offer,) = [
            offer for offer in self.service.offers() if offer["source"] == "garmin"
        ]
        with self.assertRaises(AppError) as raised:
            self.service.adopt({**offer["adopt"], "shown": 171})
        self.assertEqual(raised.exception.reason, "lt2_changed")
        self.changer.change.assert_not_called()
        self.service.adopt(offer["adopt"])
        self.changer.change.assert_called_once_with(
            ANY,
            {"run": {"lt2_hr": 168}},
            threshold_origin="garmin",
            estimate={"method": "garmin"},
        )

    def test_the_dismiss_route_needs_session_and_csrf_and_answers_the_offers(
        self,
    ) -> None:
        service = Mock()
        service.dismiss_offer.return_value = []
        routes = SecondThresholdPostRoutes(lambda: service)
        (route,) = [r for r in routes.routes() if r.path == DISMISS_OFFER_PATH]
        self.assertEqual((route.method, route.access), ("POST", Access.SESSION_CSRF))
        handler = Mock()
        handler.read_json.return_value = {"key": "k"}
        self.assertTrue(
            dispatch_route(routes, handler, DISMISS_OFFER_PATH, method="POST")
        )
        service.dismiss_offer.assert_called_once_with({"key": "k"})
        handler.send_json.assert_called_once_with(200, {"threshold_offers": []})


STORE_NOW = "2026-11-16T06:00:00+00:00"


class FailingZones:
    """The zone service, failing the second adoption after the first was written."""

    def __init__(self, zones):
        self.zones = zones
        self.saved = 0

    def configurations(self):
        return self.zones.configurations()

    def save_adopted(self, payload):
        if self.saved:
            raise RuntimeError("synthetic failure")
        self.saved += 1
        return self.zones.save_adopted(payload)


class GarminThresholdStoreTests(unittest.TestCase):
    """#4135: Garmin's LT2 values in effect become local values once, at upgrade."""

    manager: Any
    counter: int

    def setUp(self) -> None:
        open_database(self)
        self.zones = ZoneConfigurationService(
            self.manager,
            CanonicalTableReader(),
            lambda: STORE_NOW,
            today=lambda: TODAY,
            effective_zone=effective_zone_configuration,
            on_change=lambda: None,
            default_limits={
                "power": POWER_ZONE_LIMITS,
                "heart_rate": HR_ZONE_LIMITS,
                "pace": PACE_ZONE_LIMITS,
            },
        )
        day = TODAY - timedelta(days=3)
        self.observations = (
            # 4 m/s is 250 s per km.
            _obs(MetricKind.THRESHOLD_PACE, 4.0, ProviderId.GARMIN, Sport.RUN, day),
            _obs(MetricKind.FTP, 280.0, ProviderId.GARMIN, Sport.RIDE, day),
        )
        watch = zone_configuration(
            threshold=171.0,
            maximum=192.0,
            limits=(130.0, 145.0, 160.0, 172.0, 192.0),
            provenance=provenance("zones-1", provider=ProviderId.GARMIN),
        )
        with self.manager.unit_of_work() as db:
            canonical_domain_store.replace_zone_configurations(
                db,
                provider=ProviderId.GARMIN,
                source_record_id="zones-1",
                configurations=(watch,),
                mapper_version=1,
                now=STORE_NOW,
            )

    def run_store(self, zones=None, observations=None):
        store = GarminThresholdStore(
            key_values=KeyValueRepository(lambda: STORE_NOW),
            zones=lambda: zones or self.zones,
            reader=lambda: StubReader(
                self.observations if observations is None else observations
            ),
            today=lambda: TODAY,
            clock=lambda: STORE_NOW,
        )
        with self.manager.unit_of_work() as db:
            report = store.run_batch(db)
        with self.manager.reader() as db:
            return report, store.state(db)

    def test_the_diagnostics_count_the_store_without_values(self) -> None:
        # The orchestrator reads the store's result through the diagnostics only.
        values = KeyValueRepository(lambda: STORE_NOW)
        with self.manager.reader() as db:
            before = summarize_garmin_threshold_store(values, db)
        self.assertEqual(
            before,
            {
                "status": "not_started",
                "stored_count": 0,
                "stored_sports": {},
                "history_rows": 0,
            },
        )
        self.run_store()
        with self.manager.reader() as db:
            after = summarize_garmin_threshold_store(values, db)
        self.assertEqual(
            after,
            {
                "status": "complete",
                "stored_count": 3,
                "stored_sports": {"run": 2, "ride": 1},
                "history_rows": 3,
            },
        )

    def local(self):
        return {
            (item.sport.value, item.metric.value): item
            for item in self.zones.configurations()
            if item.provenance.provider is None
        }

    def sources(self):
        with self.manager.reader() as db:
            return [
                row["source"] for row in db.execute("SELECT source FROM change_history")
            ]

    def test_the_first_pass_stores_garmins_values_and_a_restart_does_nothing(
        self,
    ) -> None:
        report, state = self.run_store()
        self.assertEqual(
            (report.items, state["status"], state["stored"]),
            (3, "complete", ["run:heart_rate", "run:pace", "ride:power"]),
        )
        local = self.local()
        heart_rate = local[("run", "heart_rate")]
        # The watch zones stay as they were, now local with Garmin's threshold.
        self.assertEqual(
            (heart_rate.threshold, heart_rate.limits, heart_rate.threshold_origin),
            (171.0, (130.0, 145.0, 160.0, 172.0, 192.0), "garmin"),
        )
        pace = local[("run", "pace")]
        self.assertEqual((pace.threshold, pace.threshold_origin), (4.0, "garmin"))
        # Without pace zones the standard zones in effect are kept.
        self.assertEqual(
            pace.percent_limits, (77.5, 87.7, 94.3, 100, 103.4, 111.5, 999)
        )
        self.assertEqual(local[("ride", "power")].threshold, 280.0)
        self.assertEqual(self.sources(), ["system:#4135"] * 3)
        # A second pass, or one after a restart, writes nothing.
        report, _ = self.run_store()
        self.assertEqual(report.items, 0)
        self.assertEqual(len(self.sources()), 3)

    def settings(self):
        return ZoneSettings.from_configurations(
            self.zones.configurations(), Sport.RUN, day=TODAY
        )

    def zone_of(self, bpm):
        return self.settings().absolute_zone("bpm", bpm)

    def pace_zone_of(self, speed):
        settings = self.settings()
        return settings.pace_zone(speed / settings.threshold_pace * 100)

    def threshold_change(self):
        """The use case over the zones in effect, as the wiring builds it."""

        def resolved(sport, day):
            return ZoneSettings.from_configurations(
                self.zones.configurations(), sport, day=day
            )

        return ThresholdChange(
            self.manager,
            KeyValueRepository(lambda: STORE_NOW),
            zones=lambda: self.zones,
            first_thresholds=lambda: FirstThresholdStore(
                self.manager,
                lambda: STORE_NOW,
                lambda: TODAY,
                legacy=lambda _db: (None, ""),
                zones_on=resolved,
            ),
            thresholds_on=resolved,
            today=lambda: TODAY,
            easy_cap_bpm=lambda *_args: None,
            stale_runs=lambda _db: set(),
            export_fields=lambda _db: frozenset(),
            on_change=lambda: None,
        )

    def adopt(self, garmin=None, estimates=None, step_test=None, **payload):
        service = SecondThresholdService(
            self.manager,
            MagicMock(**{"get.return_value": {}}),
            Mock(),
            lambda _days: [],
            lambda: TODAY,
            zones=lambda: self.zones,
            threshold_values=lambda: {"garmin": garmin or {}},
            threshold_change=self.threshold_change,
        )
        service.estimates = lambda: estimates or offer_estimates()  # type: ignore[method-assign]
        handler = Mock()
        handler.read_json.return_value = payload
        routes = SecondThresholdPostRoutes(lambda: service, step_test)
        self.assertTrue(dispatch_route(routes, handler, ADOPT_PATH, method="POST"))
        return handler.send_json.call_args.args

    def test_a_heart_rate_keeps_its_zone_after_the_store(self) -> None:
        # 130.3 bpm against the watch's upper limit 130: Garmin's whole-bpm
        # floors put it in zone 1, and the stored limits must too.
        self.assertEqual(self.zone_of(130.3), 1)
        self.run_store()
        stored = self.local()[("run", "heart_rate")]
        self.assertEqual((stored.limits[0], stored.garmin_limits), (130.0, True))
        self.assertEqual(self.zone_of(130.3), 1)
        self.assertEqual(self.zone_of(130.6), 2)
        # A DFA-a1 adoption over the stored set copies the limits with the mark.
        self.adopt(
            estimates=offer_estimates(dfa=GOOD_DFA),
            sport="run",
            source="dfa_alpha1",
            value="heart_rate",
            shown=170,
        )
        adopted = self.local()[("run", "heart_rate")]
        self.assertEqual(
            (adopted.threshold_origin, adopted.garmin_limits), ("dfa_alpha1", True)
        )
        self.assertEqual(self.zone_of(130.3), 1)
        # A hand edit clears the mark: the limits then read as typed.
        self.zones.save(
            {
                "sport": "run",
                "metric": "heart_rate",
                "threshold": 170,
                "limits": list(adopted.limits),
            }
        )
        self.assertFalse(self.local()[("run", "heart_rate")].garmin_limits)
        self.assertEqual(self.zone_of(130.3), 2)

    def test_garmins_value_over_local_limits_keeps_their_zones(self) -> None:
        garmin = {
            "run": {
                "heart_rate": {"value": 171, "date": "2026-11-12"},
                "pace": {"value": 250, "date": "2026-11-12"},
            }
        }
        self.zones.save(
            {
                "sport": "run",
                "metric": "heart_rate",
                "threshold": 165,
                "limits": [130, 145, 160, 172, 192],
            }
        )
        self.zones.save(
            {
                "sport": "run",
                "metric": "pace",
                "threshold": 3.8,
                "limits": [3.0, 3.4, 3.7, 4.0, 4.3, 6.0],
            }
        )
        before = (self.zone_of(130.3), self.pace_zone_of(3.2))
        self.adopt(
            garmin, sport="run", source="garmin", value="heart_rate", shown=171,
            replace_local=True,
        )  # fmt: skip
        self.adopt(
            garmin, sport="run", source="garmin", value="pace", shown=250,
            replace_local=True, confirm_deviation=True,
        )  # fmt: skip
        local = self.local()
        self.assertEqual(local[("run", "pace")].threshold, 4.0)
        self.assertFalse(local[("run", "heart_rate")].garmin_limits)
        self.assertEqual((self.zone_of(130.3), self.pace_zone_of(3.2)), before)

    def test_an_estimate_without_zones_is_adopted_with_the_standard_zones(
        self,
    ) -> None:
        # No pace zones exist: the CS pace is adopted with the standard zones.
        cs = {"status": "ok", "pace_seconds_per_km": 250, "quality": "good"}
        status, body = self.adopt(
            estimates=offer_estimates(cs=cs),
            sport="run",
            source="critical_speed",
            value="pace",
            shown=250,
        )
        self.assertEqual(status, 200)
        pace = self.local()[("run", "pace")]
        self.assertEqual(
            (pace.threshold, pace.percent_limits, pace.threshold_origin),
            (4.0, (77.5, 87.7, 94.3, 100, 103.4, 111.5, 999), "critical_speed"),
        )
        self.assertTrue(body["threshold_receipt"]["text"].startswith("LT2 4:10 /km"))

    def max_hr_observations(self):
        # Garmin's max HR (195) differs from the watch set's maximum (192).
        day = TODAY - timedelta(days=3)
        return (
            *self.observations,
            _obs(MetricKind.MAX_HR, 195.0, ProviderId.GARMIN, Sport.RUN, day),
        )

    def max_hr(self):
        winners = read_export_thresholds(
            StubReader(self.max_hr_observations()),
            None,
            as_of=TODAY,
            configurations=self.zones.configurations(),
        )
        return winners[(MetricKind.MAX_HR, Sport.RUN)].value.value

    def test_the_max_hr_keeps_coming_from_garmins_observation(self) -> None:
        self.assertEqual(self.max_hr(), 195.0)
        self.run_store(observations=self.max_hr_observations())
        self.assertIsNone(self.local()[("run", "heart_rate")].maximum)
        self.assertEqual(self.max_hr(), 195.0)

    def test_an_lt2_adoption_leaves_the_max_hr_with_garmin(self) -> None:
        # #4161: neither a DFA-a1 nor a step-test adoption copies the watch maximum.
        step_test = {"lt2": {"status": "ok", "quality": "good", "heart_rate_bpm": 172}}
        for payload in (
            {"source": "dfa_alpha1", "shown": 170},
            {"source": "step_test", "activity_id": "a1", "shown": 172},
        ):
            with self.subTest(source=payload["source"]):
                self.assertEqual(self.max_hr(), 195.0)
                status, _ = self.adopt(
                    estimates=offer_estimates(dfa=GOOD_DFA),
                    step_test=lambda _id: step_test,
                    sport="run",
                    value="heart_rate",
                    **payload,
                )
                self.assertEqual(status, 200)
                self.assertIsNone(self.local()[("run", "heart_rate")].maximum)
                self.assertEqual(self.max_hr(), 195.0)

    def test_a_local_value_stays_and_a_missing_garmin_value_is_skipped(self) -> None:
        self.zones.save(
            {
                "sport": "run",
                "metric": "heart_rate",
                "threshold": 165,
                "percent_limits": [80, 89, 94, 100, 110],
            }
        )
        _, state = self.run_store(observations=self.observations[:1])
        self.assertEqual(state["stored"], ["run:pace"])
        entered = self.local()[("run", "heart_rate")]
        self.assertEqual((entered.threshold, entered.threshold_origin), (165.0, None))
        self.assertNotIn(("ride", "power"), self.local())

    def test_without_garmin_values_nothing_is_stored_and_a_later_value_is_not(
        self,
    ) -> None:
        with self.manager.unit_of_work() as db:
            canonical_domain_store.replace_zone_configurations(
                db,
                provider=ProviderId.GARMIN,
                source_record_id="zones-1",
                configurations=(),
                mapper_version=1,
                now=STORE_NOW,
            )
        _, state = self.run_store(observations=())
        self.assertEqual((state["status"], state["stored"]), ("complete", []))
        # "Once ever": a Garmin value that appears later is an offer only.
        report, _ = self.run_store()
        self.assertEqual((report.items, self.local()), (0, {}))

    def test_a_failure_stores_nothing_and_the_next_pass_completes(self) -> None:
        failing = FailingZones(self.zones)
        with self.assertRaises(RuntimeError):
            self.run_store(zones=failing)
        # The first value was written in the pass, then rolled back with it.
        self.assertEqual(failing.saved, 1)
        self.assertEqual((self.local(), self.sources()), ({}, []))
        with self.manager.reader() as db:
            self.assertIsNone(
                KeyValueRepository(lambda: STORE_NOW).get(db, GARMIN_STORE_STATE_KEY)
            )
        report, state = self.run_store()
        self.assertEqual((report.items, state["status"]), (3, "complete"))


if __name__ == "__main__":
    unittest.main()
