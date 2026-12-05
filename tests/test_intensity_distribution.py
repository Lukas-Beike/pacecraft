"""Planned intensity distribution per week and its comparison with the model."""

from __future__ import annotations

import unittest
from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from typing import Any
from unittest.mock import MagicMock, patch

from backend.activities.workout_load import WorkoutEstimate
from backend.activities.zone_settings import ZoneSettings
from backend.athlete.first_threshold_store import (
    DatedFirstThresholds,
    FirstThreshold,
)
from backend.canonical.vocabulary import Sport
from backend.performance.session_zones import zone_settings_part
from backend.planning import intensity_distribution as dist
from backend.planning import plan_checks
from backend.planning.load_checks import LoadThresholds, plan_sessions
from backend.planning.plan_guard_service import PlanGuardService, build_planning_brief
from backend.planning.planned_unit_load import (
    PlannedUnitEstimator,
    estimate_planned_unit,
    own_output_share,
)
from backend.planning.session_focus import tempo_hard

THRESHOLDS = ZoneSettings(ftp=250, lthr=170, max_hr=190)
TODAY = date(2026, 11, 2)
# Equal run and ride threshold HRs, FTP 250 W, threshold speed 4.0 m/s (250 s/km).
OWN_RUN = ZoneSettings(lthr=160, threshold_pace=4.0)
OWN_RIDE = ZoneSettings(ftp=250, lthr=160)
INDOOR_RIDE = ZoneSettings(ftp=230, lthr=160)


def steady_sessions(days: tuple[str, ...]) -> list[dict[str, Any]]:
    """A steady ride at 200 W and a run at 3.125 m/s per day, 10 minutes at 125-129 bpm."""
    seconds = 600
    return [
        record
        for day in days
        for record in (
            {
                "date": day,
                "sport": "ride",
                "environment": "outdoor",
                "power_at_hr_profile": {
                    "status": "ok",
                    "bins": {
                        "125": {
                            "seconds": seconds,
                            "work_j": 200 * seconds,
                            "watts_sq": 200**2 * seconds,
                        }
                    },
                },
            },
            {
                "date": day,
                "sport": "run",
                "environment": "outdoor",
                "pace_at_hr_profile": {
                    "status": "ok",
                    "bins": {
                        "125": {
                            "seconds": seconds,
                            "distance_m": 3.125 * seconds,
                            "speed_sq": 3.125**2 * seconds,
                        }
                    },
                },
            },
        )
    ]


def estimate(unit: Mapping[str, Any]) -> WorkoutEstimate:
    return estimate_planned_unit(unit, THRESHOLDS)


def unit(local_id: str, day: str, sport: str, text: str, **extra: Any) -> dict:
    return {
        "local_id": local_id,
        "date": day,
        "sport": sport,
        "description": text,
        **extra,
    }


def week(low: int, moderate: int, high: int) -> list[dict]:
    """A week with the given minutes in Z2 (low), Z3 (moderate) and Z5 (high)."""
    return [
        unit("a", "2026-11-03", "Ride", f"- {low}m Z2\n", session_focus="easy"),
        # 80 % of max HR is 89 % of LTHR here: Z3 of the default five Coggan
        # heart-rate zones (85 % would be Z4, the high band of five zones).
        unit(
            "b", "2026-11-05", "Run", f"- {moderate}m 80% HR\n", session_focus="tempo"
        ),
        unit("c", "2026-11-07", "Ride", f"- {high}m Z5\n", session_focus="vo2max"),
    ]


class DistributionTests(unittest.TestCase):
    def weeks(self, units: list[dict], today: date = TODAY) -> list[dict]:
        return dist.planned_weeks(units, estimate, today)

    def test_pyramidal_in_range_and_out_of_range(self) -> None:
        inside = self.weeks(week(300, 60, 20))[0]
        self.assertEqual(
            {"low": 18000, "moderate": 3600, "high": 1200}, inside["seconds"]
        )
        self.assertEqual({}, dist.deviations("pyramidal", inside))
        outside = self.weeks(week(120, 180, 20))[0]
        self.assertEqual(
            {"low", "moderate"}, set(dist.deviations("pyramidal", outside))
        )

    def test_polarized_notes_a_moderate_heavy_week(self) -> None:
        heavy = self.weeks(week(240, 120, 20))
        self.assertEqual({}, dist.deviations("pyramidal", heavy[0]))
        findings = dist.distribution_findings("polarized", heavy)
        self.assertEqual(["intensity_distribution"], [f["code"] for f in findings])
        self.assertFalse(findings[0]["blocking"])
        self.assertIn("moderate", findings[0]["evidence"]["deviating_bands"])
        self.assertIn("low up to LT1", findings[0]["evidence"]["zone_mapping"])

    def test_threshold_and_sweet_spot_ranges(self) -> None:
        easy = self.weeks(week(300, 60, 20))[0]
        for model in ("threshold", "sweet_spot"):
            self.assertIn("low", dist.deviations(model, easy), model)
        middle = self.weeks(week(180, 150, 20))[0]
        self.assertEqual({}, dist.deviations("sweet_spot", middle))
        self.assertEqual({}, dist.deviations("threshold", middle))

    def test_unknown_intensity_is_uncovered_not_low(self) -> None:
        units = [
            unit("a", "2026-11-03", "Run", "Lauf", duration_minutes=120),
            unit("b", "2026-11-05", "Ride", "- 30m Z2\n"),
        ]
        result = self.weeks(units)[0]
        self.assertEqual(7200, result["uncovered_s"])
        self.assertEqual(1800, result["seconds"]["low"])
        self.assertLess(result["coverage"], dist.MIN_COVERAGE)
        self.assertEqual({}, dist.deviations("polarized", result))
        self.assertEqual([], dist.distribution_findings("polarized", [result]))

    def test_mixed_week_excludes_strength(self) -> None:
        units = [
            *week(240, 120, 20),
            unit("s", "2026-11-04", "WeightTraining", "Kraft", planned_duration_s=3000),
        ]
        result = self.weeks(units)[0]
        self.assertNotIn("s", result["local_ids"])
        self.assertEqual(0, result["uncovered_s"])
        self.assertEqual(22800, sum(result["seconds"].values()))

    def test_easy_and_partial_weeks_are_not_judged(self) -> None:
        easy = self.weeks([unit("a", "2026-11-03", "Ride", "- 240m Z2\n")])[0]
        self.assertEqual({}, dist.deviations("polarized", easy))
        partial = self.weeks(week(240, 120, 20), date(2026, 11, 4))[0]
        self.assertTrue(partial["partial"])
        self.assertEqual({}, dist.deviations("polarized", partial))

    def test_finding_identity_is_the_week(self) -> None:
        guard = GuardIntegrationTests().guard
        before = guard("polarized", week(240, 120, 20)).findings()
        more = [
            *week(240, 120, 20),
            unit("d", "2026-11-08", "Ride", "- 20m Z2\n", session_focus="easy"),
        ]
        after = guard("polarized", more).findings()
        self.assertEqual([], plan_checks.new_findings(before, after))

    def test_weeks_are_separate_and_unknown_model_is_silent(self) -> None:
        units = [*week(240, 120, 20), unit("n", "2026-11-10", "Run", "- 60m Z2\n")]
        self.assertEqual(
            ["2026-11-02", "2026-11-09"], [w["week_start"] for w in self.weeks(units)]
        )
        self.assertEqual({}, dist.deviations("unknown", self.weeks(units)[0]))


class EstimatorTests(unittest.TestCase):
    def test_reads_inputs_once(self) -> None:
        manager = MagicMock()
        configurations = MagicMock(return_value=())
        estimator = PlannedUnitEstimator(
            lambda: manager, lambda: "reader", configurations
        )
        ride = unit("a", "2026-11-03", "Ride", "- 30m Z2\n")
        with (
            patch(
                "backend.planning.planned_unit_load.read_zone_thresholds",
                return_value=(),
            ) as read,
            patch("backend.planning.planned_unit_load.resolve_reader"),
        ):
            bands = estimator(ride).band_seconds
            self.assertEqual(1800, (bands or {}).get("low"))
            estimator(ride)
        read.assert_called_once()
        configurations.assert_called_once()

    def test_own_lt1_power_and_pace_of_the_units_day_split_the_bands(self) -> None:
        # #4526: three steady rides at 200 W and runs at 3.125 m/s (320 s/km)
        # around the run LT1 of 128 bpm (the ride follows the run's share of
        # equal threshold HRs). Against 250 W and 4.0 m/s that is 80 % and
        # 78.125 %. Values from the worked example, not the code.
        lt1 = DatedFirstThresholds(
            [(Sport.RUN, FirstThreshold(128.0, "measured", date(2026, 10, 1)))]
        )
        zones = {Sport.RUN: OWN_RUN, Sport.RIDE: OWN_RIDE}
        records = steady_sessions(("2026-11-02", "2026-11-03", "2026-11-04"))
        day = date(2026, 11, 10)
        self.assertEqual(0.8, own_output_share(Sport.RIDE, day, lt1, zones, records))
        self.assertEqual(0.78125, own_output_share(Sport.RUN, day, lt1, zones, records))
        # A day before those sessions (or after only one) keeps the fixed share.
        for before in (date(2026, 11, 1), date(2026, 11, 2)):
            with self.subTest(day=before):
                self.assertIsNone(
                    own_output_share(Sport.RIDE, before, lt1, zones, records)
                )
                self.assertIsNone(
                    own_output_share(Sport.RUN, before, lt1, zones, records)
                )
        # Too few sessions: none.
        self.assertIsNone(own_output_share(Sport.RIDE, day, lt1, zones, records[:4]))

    def test_a_future_unit_takes_todays_own_lt1_and_a_past_one_its_days(self) -> None:
        lt1 = DatedFirstThresholds(
            [(Sport.RUN, FirstThreshold(128.0, "measured", date(2026, 10, 1)))]
        )
        records = MagicMock(
            return_value=steady_sessions(("2026-11-02", "2026-11-03", "2026-11-04"))
        )
        estimator = PlannedUnitEstimator(
            MagicMock,
            lambda: "reader",
            lambda: (),
            today=lambda: date(2026, 11, 10),
            first_thresholds=lambda: lt1,
            session_records=records,
        )
        own = unit("f", "2026-11-20", "Ride", "- 60m 78%\n")
        past = unit("p", "2026-11-01", "Ride", "- 60m 78%\n")
        stepless = unit(
            "s",
            "2026-11-21",
            "Ride",
            "Ausfahrt",
            planned_intensity=0.78,
            duration_minutes=60,
        )
        indoor = unit("i", "2026-11-20", "VirtualRide", "- 60m 78%\n")
        with (
            patch(
                "backend.planning.planned_unit_load.read_zone_thresholds",
                return_value=(),
            ),
            patch("backend.planning.planned_unit_load.resolve_reader"),
            patch(
                "backend.planning.planned_unit_load.unit_thresholds",
                side_effect=lambda row, *_: {
                    ("Run", None): OWN_RUN,
                    ("Run", "outdoor"): OWN_RUN,
                    ("Run", "indoor"): OWN_RUN,
                    ("Ride", "indoor"): INDOOR_RIDE,
                }.get((row["sport"], row.get("environment")), OWN_RIDE),
            ),
        ):
            self.assertEqual(
                0.8, estimator.output_share(Sport.RIDE, date(2026, 11, 20))
            )
            records.assert_called_once_with(60)
            # The thresholds the Details and the cap read carry no own output
            # and read no sessions (#4526 review).
            self.assertIsNone(estimator.thresholds(own).lt1_output_share)
            estimator.hr_cap(own)
            records.assert_called_once_with(60)
            # Outdoor watts over the outdoor FTP, also for an indoor unit; only
            # indoor sessions go over the indoor FTP: 200 W of 230 W.
            self.assertEqual(0.8, estimator(indoor).lt1_output_share)
            indoor_only = PlannedUnitEstimator(
                MagicMock,
                lambda: "reader",
                lambda: (),
                today=lambda: date(2026, 11, 10),
                first_thresholds=lambda: lt1,
                session_records=lambda _days: [
                    {**row, "environment": "indoor"} for row in records.return_value
                ],
            )
            self.assertAlmostEqual(
                0.869565, indoor_only(indoor).lt1_output_share or 0.0, places=6
            )
            # The past unit's day lies 9 days back: the window reaches further.
            self.assertIsNone(estimator.output_share(Sport.RIDE, date(2026, 11, 1)))
            records.assert_called_with(69)
            # Beyond the 90-day window the fixed share applies, unread.
            self.assertIsNone(estimator.output_share(Sport.RIDE, date(2026, 10, 10)))
            records.assert_called_with(69)
            weeks = dist.planned_weeks([own, stepless], estimator, date(2026, 11, 10))
            # One split per plan check: 2 x 20 min tempo at 78 % of the FTP is
            # low for the distribution and no hard tempo for the load checks.
            tempo = unit("t", "2026-11-20", "Ride", "- 20m 78%\n- 5m 50%\n- 20m 78%\n")
            own_load = LoadThresholds(
                resolver=lambda *_: OWN_RIDE, output_share=estimator.output_share
            )
            ((session,), (fixed_session,)) = (
                plan_sessions([tempo], thresholds)
                for thresholds in (
                    own_load,
                    LoadThresholds(resolver=lambda *_: OWN_RIDE),
                )
            )
            tempo_week = dist.planned_weeks([tempo], estimator, date(2026, 11, 10))
        self.assertEqual(0, tempo_week[0]["seconds"]["moderate"])
        self.assertFalse(tempo_hard(session.estimate))
        self.assertTrue(tempo_hard(fixed_session.estimate))
        # 78 % of the FTP is low below the own 80 %, for steps and intensity.
        self.assertEqual(
            {"low": 2 * 3600, "moderate": 0, "high": 0}, weeks[0]["seconds"]
        )
        self.assertEqual({"own_sessions": 2 * 3600}, weeks[0]["lt1_basis_seconds"])
        fixed = dist.planned_weeks([past], estimate, TODAY)[0]
        self.assertEqual({"fixed_share": 3600}, fixed["lt1_basis_seconds"])
        self.assertEqual(3600, fixed["seconds"]["moderate"])
        # The own output share is no input of the stored session analyses.
        self.assertEqual(
            zone_settings_part(OWN_RIDE),
            zone_settings_part(replace(OWN_RIDE, lt1_output_share=0.8)),
        )

    def test_the_load_checks_and_the_distribution_share_the_own_heart_rate_lt1(
        self,
    ) -> None:
        # #4578: an own run LT1 of 128 bpm over 160 bpm is 80 %; 70 % of the
        # max HR (133 bpm) is 83 % of it: moderate against the own share, low
        # against the fixed 85 %.
        lt1 = DatedFirstThresholds(
            [(Sport.RUN, FirstThreshold(128.0, "measured", date(2026, 10, 1)))]
        )
        run = ZoneSettings(lthr=160, max_hr=190)
        estimator = PlannedUnitEstimator(
            MagicMock,
            lambda: "reader",
            lambda: (),
            today=lambda: date(2026, 11, 10),
            first_thresholds=lambda: lt1,
        )
        hr_unit = unit("h", "2026-11-20", "Run", "- 60m 70% HR\n")
        with (
            patch(
                "backend.planning.planned_unit_load.read_zone_thresholds",
                return_value=(),
            ),
            patch("backend.planning.planned_unit_load.resolve_reader"),
            patch(
                "backend.planning.planned_unit_load.resolve_thresholds",
                return_value=run,
            ),
            patch(
                "backend.planning.planned_unit_load.unit_thresholds", return_value=run
            ),
        ):
            week = dist.planned_weeks([hr_unit], estimator, date(2026, 11, 10))
            ((own,), (fixed,)) = (
                plan_sessions([hr_unit], thresholds)
                for thresholds in (
                    LoadThresholds(
                        resolver=lambda *_: run, lt1_share=estimator.lt1_share
                    ),
                    LoadThresholds(resolver=lambda *_: run),
                )
            )
        self.assertEqual(3600, week[0]["seconds"]["moderate"])
        self.assertEqual(3600, (own.estimate.band_seconds or {})["moderate"])
        self.assertTrue(tempo_hard(own.estimate))
        # Outside check_plan the fixed share applies.
        self.assertFalse(tempo_hard(fixed.estimate))

    def test_a_failed_session_read_keeps_the_fixed_share(self) -> None:
        estimator = PlannedUnitEstimator(
            MagicMock,
            lambda: "reader",
            lambda: (),
            today=lambda: date(2026, 11, 10),
            session_records=MagicMock(side_effect=ValueError("fake detail")),
        )
        with (
            patch(
                "backend.planning.planned_unit_load.read_zone_thresholds",
                return_value=(),
            ),
            patch("backend.planning.planned_unit_load.resolve_reader"),
            self.assertLogs("intervals_coach", "WARNING") as logs,
        ):
            self.assertIsNone(estimator.output_share(Sport.RUN, date(2026, 11, 20)))
        (record,) = logs.records
        self.assertEqual({"error_class": "ValueError"}, record.__dict__["context"])
        self.assertNotIn("fake detail", logs.output[0])


class GuardIntegrationTests(unittest.TestCase):
    def guard(self, model: str, units: list[dict]) -> PlanGuardService:
        return PlanGuardService(
            planned_units=lambda: units,
            completed_activities=list,
            competitions=list,
            illness=lambda: "",
            progress=lambda: {"week_list": []},
            training_model=lambda: model,
            today=lambda: TODAY,
            estimate_unit=estimate,
        )

    def test_note_is_returned_and_does_not_block(self) -> None:
        notes = self.guard("polarized", week(240, 120, 20)).verify([], [])
        self.assertEqual(["intensity_distribution"], [n["code"] for n in notes])
        self.assertEqual(
            plan_checks.EVIDENCE["intensity_distribution"],
            notes[0]["evidence_strength"],
        )
        # The 260 ride minutes are power bands split at the fixed share (#4526).
        self.assertEqual(
            {"fixed_share": 260 * 60}, notes[0]["evidence"]["lt1_basis_seconds"]
        )

    def test_no_note_in_range_and_none_twice(self) -> None:
        self.assertEqual([], self.guard("pyramidal", week(300, 60, 20)).verify([], []))
        guard = self.guard("polarized", week(240, 120, 20))
        self.assertEqual([], guard.verify(guard.findings(), []))

    def test_brief_field(self) -> None:
        brief = self.guard("polarized", week(240, 120, 20)).brief()
        planned = brief["planned_distribution"]
        self.assertEqual(dist.MODEL_RANGES["polarized"], planned["reference_ranges"])
        self.assertEqual("2026-11-02", planned["weeks"][0]["week_start"])
        self.assertEqual(
            {"fixed_share": 260 * 60}, planned["weeks"][0]["lt1_basis_seconds"]
        )
        self.assertIsNone(
            build_planning_brief(
                progress={},
                completed=[],
                competitions=[],
                training_model="polarized",
                today=TODAY,
            )["planned_distribution"]
        )


def done(day: str, sport: str, minutes: int, zone: str) -> dict:
    return {
        "sport": sport,
        "started_at_local": f"{day}T07:00:00",
        "moving_duration_s": minutes * 60,
        "power_zone_times": [
            {"id": f"Z{number}", "secs": minutes * 60 if f"Z{number}" == zone else 0}
            for number in range(1, 8)
        ],
        # The stored bands (#3915): power Z1-Z2 lie up to LT1 (75 % FTP), Z5 above
        # the threshold.
        "power_band_times": [
            {"id": f"Z{band}", "secs": minutes * 60 if band == _BAND[zone] else 0}
            for band in (1, 2, 3)
        ],
        "zone_models": {"power_zone_times": "local", "power_band_times": "local"},
    }


_BAND = {"Z1": 1, "Z2": 1, "Z3": 2, "Z4": 2, "Z5": 3, "Z6": 3, "Z7": 3}


class RunningWeekTests(unittest.TestCase):
    """Monday and Tuesday completed, the rest of the week planned."""

    TODAY = date(2026, 11, 4)

    def weeks(self, units: list[dict], completed: list[dict]) -> list[dict]:
        return dist.planned_weeks(units, estimate, self.TODAY, completed)

    def test_completed_days_are_combined_with_the_planned_rest(self) -> None:
        completed = [
            done("2026-11-02", "ride", 90, "Z5"),
            done("2026-11-03", "run", 60, "Z2"),
        ]
        planned = [
            unit("p1", "2026-11-05", "Ride", "- 60m Z2\n"),
            unit("p2", "2026-11-07", "Ride", "- 60m Z2\n"),
        ]
        week = self.weeks(planned, completed)[0]
        self.assertFalse(week["partial"])
        self.assertEqual("running week: completed + planned", week["basis"])
        self.assertEqual(
            {"low": 3600 + 7200, "moderate": 0, "high": 5400}, week["seconds"]
        )
        found = dist.distribution_findings("pyramidal", [week])
        self.assertEqual(
            {"moderate", "high"}, set(found[0]["evidence"]["deviating_bands"])
        )
        self.assertTrue(found[0]["message"].startswith("Running week: completed"))

    def test_planned_alone_stays_partial_and_unjudged(self) -> None:
        planned = [unit("p1", "2026-11-05", "Ride", "- 120m Z5\n")]
        week = dist.planned_weeks(planned, estimate, self.TODAY)[0]
        self.assertTrue(week["partial"])
        self.assertEqual("planned", week["basis"])
        self.assertEqual({}, dist.deviations("pyramidal", week))

    def test_coverage_minimum_still_applies(self) -> None:
        completed = [
            {
                **done("2026-11-02", "ride", 150, "Z2"),
                "power_zone_times": [],
                "power_band_times": [],
            }
        ]
        planned = [unit("p1", "2026-11-05", "Ride", "- 30m Z2\n")]
        week = self.weeks(planned, completed)[0]
        self.assertLess(week["coverage"], dist.MIN_COVERAGE)
        self.assertEqual({}, dist.deviations("polarized", week))

    def test_planned_unit_already_done_today_is_not_counted_twice(self) -> None:
        completed = [done("2026-11-04", "ride", 60, "Z2")]
        planned = [unit("p1", "2026-11-04", "Ride", "- 60m Z2\n")] + week(300, 60, 20)
        week_row = self.weeks(planned, completed)[0]
        self.assertNotIn("p1", week_row["local_ids"])
        self.assertEqual(18000 + 3600, week_row["seconds"]["low"])


class RunningWeekEdgeTests(unittest.TestCase):
    TODAY = date(2026, 11, 4)

    def test_second_planned_session_of_the_day_stays(self) -> None:
        completed = [done("2026-11-04", "run", 45, "Z2")]
        planned = [
            unit("morning", "2026-11-04", "Run", "- 45m Z2\n"),
            unit("evening", "2026-11-04", "Run", "- 30m Z2\n"),
        ]
        row = dist.planned_weeks(planned, estimate, self.TODAY, completed)[0]
        self.assertEqual(["evening"], row["local_ids"])

    def test_running_week_is_combined_even_without_completed_days(self) -> None:
        planned = [unit("p1", "2026-11-05", "Ride", "- 60m Z2\n")]
        row = dist.planned_weeks(planned, estimate, self.TODAY, [])[0]
        self.assertFalse(row["partial"])
        self.assertEqual("running week: completed + planned", row["basis"])


class UnitFallbackTests(unittest.TestCase):
    def weeks(self, units: list[dict]) -> dict:
        return dist.planned_weeks(units, estimate, TODAY)[0]

    def test_intensity_only_unit_maps_by_zone_mapping(self) -> None:
        for factor, band in (
            (0.6, "low"),
            (0.75, "low"),
            (0.9, "moderate"),
            (1.2, "high"),
        ):
            result = self.weeks(
                [
                    unit(
                        "a",
                        "2026-11-03",
                        "Run",
                        "",
                        planned_intensity=factor,
                        duration_minutes=60,
                    )
                ]
            )
            self.assertEqual(3600, result["seconds"][band], band)
            self.assertEqual({"planned_intensity": 3600}, result["basis_seconds"])
            self.assertFalse(result["approximate"])
            self.assertEqual(0, result["uncovered_s"])

    def test_percent_intensity_is_divided(self) -> None:
        result = self.weeks(
            [
                unit(
                    "a",
                    "2026-11-03",
                    "Ride",
                    "",
                    planned_intensity=95,
                    duration_minutes=30,
                )
            ]
        )
        self.assertEqual(1800, result["seconds"]["moderate"])

    def test_focus_only_unit_is_approximate(self) -> None:
        for focus, band in (
            ("easy", "low"),
            ("long", "low"),
            ("sweet_spot", "moderate"),
            ("race", "high"),
        ):
            result = self.weeks(
                [
                    unit(
                        "a",
                        "2026-11-03",
                        "Ride",
                        "",
                        session_focus=focus,
                        duration_minutes=45,
                    )
                ]
            )
            self.assertEqual(2700, result["seconds"][band], focus)
            self.assertEqual({"session_focus": 2700}, result["basis_seconds"])
            self.assertTrue(result["approximate"])

    def test_intensity_wins_over_focus(self) -> None:
        result = self.weeks(
            [
                unit(
                    "a",
                    "2026-11-03",
                    "Run",
                    "",
                    planned_intensity=0.6,
                    session_focus="race",
                    duration_minutes=60,
                )
            ]
        )
        self.assertEqual(3600, result["seconds"]["low"])

    def test_steps_win_over_intensity_and_focus(self) -> None:
        result = self.weeks(
            [
                unit(
                    "a",
                    "2026-11-03",
                    "Ride",
                    "- 60m Z2\n",
                    planned_intensity=1.2,
                    session_focus="race",
                )
            ]
        )
        self.assertEqual(3600, result["seconds"]["low"])
        self.assertEqual({"steps": 3600}, result["basis_seconds"])

    def test_no_intensity_focus_or_duration_stays_uncovered(self) -> None:
        result = self.weeks(
            [unit("a", "2026-11-03", "Run", "Lauf", duration_minutes=40)]
        )
        self.assertEqual(2400, result["uncovered_s"])
        self.assertEqual({}, result["basis_seconds"])
        self.assertIsNone(result["shares"])
        none = self.weeks([unit("a", "2026-11-03", "Run", "", session_focus="easy")])
        self.assertEqual(0, sum(none["seconds"].values()))

    def test_focus_never_gives_a_load_number(self) -> None:
        planned = unit(
            "a", "2026-11-03", "Run", "", session_focus="race", duration_minutes=60
        )
        self.assertIsNone(estimate(planned).load)
        self.assertIsNone(estimate(planned).band_seconds)

    def test_strength_takes_no_part(self) -> None:
        result = dist.planned_weeks(
            [
                unit(
                    "a",
                    "2026-11-03",
                    "WeightTraining",
                    "",
                    session_focus="legs",
                    duration_minutes=45,
                )
            ],
            estimate,
            TODAY,
        )
        self.assertEqual([], result)

    def test_hard_detection_uses_numeric_intensity_and_focus(self) -> None:
        for extra, hard in (
            ({"planned_intensity": 1.1}, True),
            ({"planned_intensity": 0.6}, False),
            ({"session_focus": "vo2max"}, True),
            ({"session_focus": "easy"}, False),
        ):
            self.assertEqual(
                hard, plan_checks.is_hard(unit("a", "2026-11-03", "Run", "", **extra))
            )


if __name__ == "__main__":
    unittest.main()
