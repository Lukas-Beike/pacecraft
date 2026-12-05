import unittest

from backend.activities.workout_load import estimate_workout
from backend.activities.zone_settings import ZoneSettings, intensity_band
from backend.canonical.vocabulary import Sport
from backend.planning.planned_unit_load import estimate_planned_unit

FULL = ZoneSettings(ftp=250, lthr=170, max_hr=190, threshold_pace=1000 / 270)
NONE = ZoneSettings()
INTERVALS = "5x\n- 4m 105%\n- 3m 60%\n"


class RideTests(unittest.TestCase):
    def test_repeats_percent_bands_and_load(self):
        result = estimate_workout("- 10m 55%\n\n" + INTERVALS, Sport.RIDE, FULL)
        self.assertEqual(2700, result.duration_s)
        # 105 % of the FTP lies above the threshold: high (#3915).
        self.assertEqual(
            {"low": 1500, "moderate": 0, "high": 1200}, result.band_seconds
        )
        self.assertAlmostEqual(0.88, result.intensity_factor, places=2)
        self.assertAlmostEqual(58.3, result.load, places=1)
        self.assertEqual("normalized_power_over_ftp", result.load_basis)
        self.assertEqual("derived", result.source)

    def test_zone_and_range_targets_need_no_threshold(self):
        result = estimate_workout("- 30m Z2\n- 10m 90-100%\n", Sport.RIDE, NONE)
        self.assertEqual({"low": 1800, "moderate": 600, "high": 0}, result.band_seconds)
        self.assertEqual(0.95, result.steps[1].intensity)
        self.assertIsNotNone(result.load)

    def test_absolute_watts_need_ftp(self):
        known = estimate_workout("- 1h 200w\n", Sport.RIDE, FULL)
        self.assertAlmostEqual(0.8, known.steps[0].intensity)
        self.assertAlmostEqual(64.0, known.load)
        unknown = estimate_workout("- 1h 200w\n", Sport.RIDE, NONE)
        self.assertEqual(3600, unknown.duration_s)
        self.assertIsNone(unknown.load)
        self.assertIsNone(unknown.band_seconds)
        self.assertEqual(("missing_ftp",), unknown.unknown)

    def test_one_unknown_step_keeps_duration_but_not_load(self):
        result = estimate_workout("- 20m 55%\n- 10m 250w\n", Sport.RIDE, NONE)
        self.assertEqual(1800, result.duration_s)
        self.assertIsNone(result.load)
        self.assertIsNone(result.intensity_factor)


class RunTests(unittest.TestCase):
    def test_pace_percent_and_distance_derived_from_threshold_pace(self):
        result = estimate_workout("- 10km 90% Pace\n", Sport.RUN, FULL)
        speed = 0.9 * 1000 / 270
        self.assertAlmostEqual(10000 / speed, result.duration_s)
        self.assertEqual(10000, result.distance_m)
        self.assertEqual("relative_pace_speed", result.load_basis)
        self.assertAlmostEqual(0.9, result.intensity_factor)

    def test_distance_step_without_threshold_pace_is_unknown(self):
        result = estimate_workout("- 10km Z2 Pace\n", Sport.RUN, NONE)
        self.assertIsNone(result.duration_s)
        self.assertIsNone(result.load)
        self.assertEqual(10000, result.distance_m)
        self.assertEqual(("missing_pace_for_distance_step",), result.unknown)

    def test_absolute_pace_gives_distance_and_intensity(self):
        result = estimate_workout("- 10m 4:30/km Pace\n", Sport.RUN, FULL)
        self.assertAlmostEqual(1000 / 270 * 600, result.distance_m)
        self.assertAlmostEqual(1.0, result.steps[0].intensity)
        without = estimate_workout("- 10m 4:30/km Pace\n", Sport.RUN, NONE)
        self.assertIsNone(without.steps[0].intensity)
        self.assertAlmostEqual(1000 / 270 * 600, without.distance_m)
        self.assertEqual(("missing_threshold_pace",), without.unknown)

    def test_heart_rate_targets(self):
        lthr = estimate_workout("- 20m 75-80% LTHR\n", Sport.RUN, FULL)
        self.assertAlmostEqual(0.775, lthr.steps[0].intensity)
        bpm = estimate_workout("- 20m 150-160bpm\n", Sport.RUN, FULL)
        self.assertAlmostEqual(155 / 170, bpm.steps[0].intensity)

    def test_percent_of_max_hr_needs_max_hr(self):
        missing = estimate_workout("- 20m 80% HR\n", Sport.RUN, ZoneSettings())
        self.assertEqual(("missing_max_hr",), missing.unknown)
        assumed = ZoneSettings(max_hr=190)
        step = estimate_workout("- 20m 80% HR\n", Sport.RUN, assumed).steps[0]
        self.assertEqual("percent_of_max_hr_assumed_lthr_share", step.basis)
        exact = estimate_workout("- 20m 80% HR\n", Sport.RUN, FULL).steps[0]
        self.assertAlmostEqual(0.8 * 190 / 170, exact.intensity)

    def test_ramp_uses_the_mean_of_both_ends(self):
        step = estimate_workout("- 10m ramp 60-80%\n", Sport.RIDE, NONE).steps[0]
        self.assertAlmostEqual(0.7, step.intensity)
        pace = estimate_workout("- 10m ramp 60-80% Pace\n", Sport.RUN, NONE).steps[0]
        self.assertAlmostEqual(0.7, pace.intensity)

    def test_bare_run_target_is_ambiguous_but_watts_are_not(self):
        for text in ("- 40m Z2\n", "- 10m 75%\n"):
            result = estimate_workout(text, Sport.RUN, FULL)
            self.assertEqual(("ambiguous_run_target",), result.unknown)
            self.assertIsNone(result.load)
        watts = estimate_workout("- 10m 200w\n", Sport.RUN, FULL)
        self.assertEqual((), watts.unknown)
        ftp = estimate_workout("- 20m 85-95% FTP\n", Sport.RUN, FULL)
        self.assertEqual((), ftp.unknown)
        self.assertAlmostEqual(0.9, ftp.steps[0].intensity)

    def test_zero_pace_is_unknown(self):
        result = estimate_workout("- 10m 0:00/km Pace\n", Sport.RUN, FULL)
        self.assertEqual(("invalid_pace",), result.unknown)

    def test_zones_beyond_the_limits_are_unknown(self):
        for text in ("- 20m Z10\n", "- 20m Z1-Z10\n"):
            result = estimate_workout(text, Sport.RIDE, FULL)
            self.assertEqual(("zone_out_of_range",), result.unknown)

    def test_mixed_steps_use_quadratic_mean(self):
        result = estimate_workout("- 30m Z2 Pace\n- 30m 80% LTHR\n", Sport.RUN, FULL)
        self.assertEqual("mixed_step_intensity", result.load_basis)
        self.assertIsNotNone(result.load)


class UnknownTests(unittest.TestCase):
    def test_unparseable_text_stays_unknown(self):
        for text in ("easy jog 45 min", "- 10m", "- 10m hard", ""):
            with self.subTest(text=text):
                result = estimate_workout(
                    text, Sport.RUN, FULL, fallback_duration_s=2700
                )
                self.assertEqual(2700, result.duration_s)
                self.assertIsNone(result.load)
                self.assertIsNone(result.band_seconds)
                self.assertEqual((), result.steps)
                self.assertEqual(1, len(result.unknown))

    def test_strength_has_no_step_targets(self):
        result = estimate_workout("- 10m 80%\n", Sport.STRENGTH, FULL)
        self.assertEqual(("sport_without_step_targets",), result.unknown)
        self.assertIsNone(result.load)

    def test_zone_above_configured_limits_is_unknown(self):
        zones = ZoneSettings(power_limits=(55, 75, 90))
        result = estimate_workout("- 10m Z6\n", Sport.RIDE, zones)
        self.assertEqual(("zone_out_of_range",), result.unknown)

    def test_bands_split_at_lt1_and_at_the_threshold_for_every_sensor(self):
        # Low up to LT1 (85 % LTHR, 75 % FTP, 88 % threshold speed), high above
        # the threshold itself (#3915): an easy run at 84 % LTHR is low, HR Z4
        # (94-105 %) is no longer high below 100 %.
        cases = (
            ("hr", 0.84, "low"), ("hr", 0.85, "low"), ("hr", 0.86, "moderate"),
            ("hr", 0.995, "moderate"), ("hr", 1.01, "high"),
            ("power", 0.75, "low"), ("power", 0.76, "moderate"),
            ("power", 1.0, "moderate"), ("power", 1.05, "high"),
            ("pace", 0.88, "low"), ("pace", 0.9, "moderate"), ("pace", 1.02, "high"),
        )  # fmt: skip
        for kind, intensity, band in cases:
            with self.subTest(kind=kind, intensity=intensity):
                self.assertEqual(band, intensity_band(kind, intensity))
        result = estimate_workout("- 60m 84% LTHR\n", Sport.RUN, FULL)
        self.assertEqual({"low": 3600, "moderate": 0, "high": 0}, result.band_seconds)
        # An own first threshold (#3915) moves the heart-rate split.
        self.assertEqual("moderate", intensity_band("hr", 0.82, 0.8))
        own = ZoneSettings(lthr=170, lt1_share=0.8)
        result = estimate_workout("- 60m 84% LTHR\n", Sport.RUN, own)
        self.assertEqual({"low": 0, "moderate": 3600, "high": 0}, result.band_seconds)
        self.assertIsNone(result.steps[0].lt1_basis)

    def test_own_lt1_pace_and_power_move_the_planned_pace_and_power_split(self):
        # #4526: an own LT1 power of 200 W at an FTP of 250 W is 80 %; 78 % FTP
        # is moderate at the fixed 75 % and low at the own 80 %. An own LT1 pace
        # of 320 s/km at a threshold of 250 s/km (4.0 m/s) is 78.125 % of the
        # threshold speed; 80 % is low at the fixed 88 % and moderate at it.
        ride, run = "- 60m 78%\n", "- 60m 80% Pace\n"
        fixed = ZoneSettings(ftp=250, threshold_pace=4.0)
        own_ride = ZoneSettings(ftp=250, lt1_output_share=200 / 250)
        own_run = ZoneSettings(threshold_pace=4.0, lt1_output_share=3.125 / 4.0)
        cases = (
            (ride, Sport.RIDE, fixed, "moderate", "fixed_share"),
            (ride, Sport.RIDE, own_ride, "low", "own_sessions"),
            (run, Sport.RUN, fixed, "low", "fixed_share"),
            (run, Sport.RUN, own_run, "moderate", "own_sessions"),
            # A run's power step has no own run power: the fixed share stays.
            ("- 60m 78% FTP\n", Sport.RUN, ZoneSettings(ftp=250, lt1_output_share=0.8),
             "moderate", "fixed_share"),
        )  # fmt: skip
        for text, sport, zones, band, basis in cases:
            with self.subTest(sport=sport, zones=zones):
                step = estimate_workout(text, sport, zones).steps[0]
                self.assertEqual((band, basis), (step.band, step.lt1_basis))


class PlannedUnitTests(unittest.TestCase):
    def test_mixed_run_and_ride_week(self):
        units = [
            {"sport": "Ride", "description": "- 10m 55%\n\n" + INTERVALS},
            {"sport": "Run", "description": "- 10km 90% Pace\n"},
            {"sport": "WeightTraining", "planned_duration_s": 3000},
            {"sport": "Run", "description": "lockerer Lauf", "duration_minutes": 40},
        ]
        results = [estimate_planned_unit(unit, FULL) for unit in units]
        self.assertEqual(["ride", "run", "strength", "run"], [r.sport for r in results])
        self.assertIsNotNone(results[0].load)
        self.assertIsNotNone(results[1].load)
        self.assertIsNone(results[2].load)
        self.assertEqual(3000, results[2].duration_s)
        self.assertIsNone(results[3].load)
        self.assertEqual(2400, results[3].duration_s)


if __name__ == "__main__":
    unittest.main()
