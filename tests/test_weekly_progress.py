"""Weekly per-sport progress projection and its Coach tool contract."""

import unittest
from datetime import date, timedelta
from unittest.mock import Mock

from server_test_support import server
from support import GOLDEN_FIRST, golden_history

from backend.coach.activity_read_tools import CoachActivityReadToolService
from backend.errors import AppError
from backend.performance.canonical_inputs import CanonicalPerformanceSource
from backend.performance.progress_report import weekly_progress
from backend.performance.report_service import TrainingReportReadService
from tests.test_training_report import (
    _FakeDatabaseManager,
    _Rows,
    _summary,
)


class _EmptyReader:
    def observations(self, db, kind, *, start=None, end=None):
        return []

    def activity_summaries(self, db, *, start=None, end=None, limit=None):
        return ()


def _zones(*seconds):
    return [{"id": f"Z{n}", "secs": secs} for n, secs in enumerate(seconds, 1)]


class WeeklyProgressTests(unittest.TestCase):
    TODAY = date(2026, 10, 2)  # Friday; the week of 2026-09-28 is running

    def _service(self, rows=(), plan=None, records=(), feedback=None):
        return TrainingReportReadService(
            read_plan=lambda: plan,
            read_checkins=list,
            read_feedback=lambda keys: [],
            today=lambda: self.TODAY,
            canonical=CanonicalPerformanceSource(
                database_manager=_FakeDatabaseManager,
                observation_reader=_EmptyReader,
                activity_summaries=lambda: _Rows(rows),
            ),
            curve_records=lambda: list(records),
            session_feedback=lambda keys: [
                {"activity_id": key, **values}
                for key, values in (feedback or {}).items()
                if key in keys
            ],
        )

    def _progress(self, values=None, **options):
        rows = options.pop("rows", ())
        return self._service(rows, **options).progress(values or {"days": 28}, "UTC")

    def test_a_session_without_moving_time_counts_its_elapsed_time(self):
        # The calendar header sums the same time, so header and review agree (#4061).
        rows = [
            _summary("a", "2026-09-22T08:00:00", sport="run", moving_duration_s=1800),
            _summary("b", "2026-09-23T08:00:00", sport="run", elapsed_duration_s=1200),
        ]
        week = next(
            w
            for w in self._progress(rows=rows)["week_list"]
            if w["week_start"] == "2026-09-21"
        )
        self.assertEqual(3000, week["sports"]["run"]["duration_s"]["value"])
        self.assertEqual(2, week["sports"]["run"]["duration_s"]["measured_sessions"])

    def test_weekly_aggregation_per_sport_and_intensity_mapping(self):
        rows = [
            _summary(
                "r1",
                "2026-09-22T08:00:00",
                sport="ride",
                moving_duration_s=3600,
                training_load=50,
                sources={"training_load": "Intervals.icu"},
                # The stored band times (#3915): Z1 low, Z2 moderate, Z3 high.
                power_band_times=_zones(1200, 1200, 1200),
                zone_models={"power_band_times": "local"},
            ),
            _summary(
                "u1",
                "2026-09-23T08:00:00",
                sport="run",
                moving_duration_s=1800,
                heart_rate_band_times=_zones(200, 100, 200),
                zone_models={"heart_rate_band_times": "local"},
            ),
            _summary(
                "s1",
                "2026-09-24",
                sport="strength",
                moving_duration_s=900,
                elapsed_duration_s=2400,
            ),
        ]
        result = self._progress(rows=rows)
        week = next(w for w in result["week_list"] if w["week_start"] == "2026-09-21")
        self.assertEqual("recorded", week["status"])
        self.assertEqual(3, week["sports"]["all"]["sessions"])
        ride = week["sports"]["ride"]
        self.assertEqual(
            {"low": 1200, "moderate": 1200, "high": 1200},
            ride["intensity_3zone"]["seconds"],
        )
        self.assertEqual(50, ride["training_load"]["value"])
        self.assertEqual("Intervals.icu", ride["training_load"]["source"])
        run = week["sports"]["run"]["intensity_3zone"]
        self.assertEqual({"low": 200, "moderate": 100, "high": 200}, run["seconds"])
        self.assertEqual(["heart_rate"], run["sensors"])
        strength = week["sports"]["strength"]
        self.assertEqual(1, strength["sessions"])
        # A strength week counts the total time; other sports their moving time (#2317).
        self.assertEqual(2400, strength["duration_s"]["value"])
        self.assertEqual(1800, week["sports"]["run"]["duration_s"]["value"])
        self.assertIsNone(strength["intensity_3zone"]["seconds"])
        self.assertEqual(0, week["sports"]["run"]["session_rpe_load"]["rated_sessions"])

    def test_the_week_review_reads_the_calendar_and_its_window_of_sessions_once(self):
        # #4452: the review read the whole plan twice and every session of the history twice.
        class Windowed(_Rows):
            def __init__(self, rows, calls):
                super().__init__(rows)
                self.calls = calls

            def activity_summaries(self, db, *, start=None, end=None, limit=None):
                self.calls.append((start, end))
                return tuple(
                    row
                    for row in self._rows
                    if (
                        start is None
                        or row["started_at_local"][:10] >= start.isoformat()
                    )
                    and (end is None or row["started_at_local"][:10] <= end.isoformat())
                )

        rows = [
            _summary("old", "2020-03-01T08:00:00", sport="run", moving_duration_s=900),
            # The days the window's padding reaches: before the week before, and after its Sunday.
            _summary(
                "pad-start", "2026-09-20T23:30:00", sport="run", moving_duration_s=600
            ),
            _summary(
                "pad-end", "2026-10-05T00:30:00", sport="run", moving_duration_s=600
            ),
            _summary(
                "before", "2026-09-22T08:00:00", sport="run", moving_duration_s=1800
            ),
            _summary(
                "week",
                "2026-09-30T08:00:00",
                sport="run",
                moving_duration_s=3600,
                training_load=40,
            ),
        ]
        calendar = {"training_calendar": []}
        calls, plans, calendars = [], [], []

        def service(reader, **plan):
            return TrainingReportReadService(
                read_plan=lambda: plans.append(1) or calendar,
                read_checkins=list,
                read_feedback=lambda keys: [],
                today=lambda: self.TODAY,
                canonical=CanonicalPerformanceSource(
                    database_manager=_FakeDatabaseManager,
                    observation_reader=_EmptyReader,
                    activity_summaries=lambda: reader,
                ),
                **plan,
            )

        windowed = service(
            Windowed(rows, calls), read_calendar=lambda: calendars.append(1) or calendar
        ).week_review("current", "UTC")
        # One read of the calendar alone and one of the sessions: from the week before (Monday 2026-09-21) less a day to this week's Sunday (2026-10-04) plus a day.
        self.assertEqual(([], [1]), (plans, calendars))
        self.assertEqual([(date(2026, 9, 20), date(2026, 10, 5))], calls)
        # The same review as over the whole history.
        self.assertEqual(windowed, service(_Rows(rows)).week_review("current", "UTC"))
        self.assertEqual(1, windowed["load"]["this_week"]["sessions"])
        self.assertEqual(1, windowed["load"]["week_before"]["sessions"])

    def test_incomplete_and_empty_weeks_are_unknown_not_rest(self):
        rows = [_summary("a", "2026-09-29T08:00:00", moving_duration_s=600)]
        weeks = {w["week_start"]: w for w in self._progress(rows=rows)["week_list"]}
        self.assertEqual("incomplete_current_week", weeks["2026-09-28"]["status"])
        self.assertEqual("no_records_unknown", weeks["2026-09-21"]["status"])
        self.assertNotIn("sports", weeks["2026-09-21"])

    def test_fitness_is_the_local_curve_not_intervals_ctl(self):
        loads = {
            (self.TODAY - timedelta(days=i)).isoformat(): 70.0 for i in range(1, 200)
        }

        class _LoadRows(_Rows):
            def local_load_days(self, _db):
                return loads

        service = self._service()
        service._canonical = CanonicalPerformanceSource(
            database_manager=_FakeDatabaseManager,
            observation_reader=_EmptyReader,
            activity_summaries=lambda: _LoadRows(()),
        )
        ctl = service.progress({"days": 28}, "UTC")["ctl"]
        self.assertEqual(
            (ctl["status"], ctl["source"], ctl["method_id"]),
            ("ok", "Lokal berechnet (M7)", "local-fitness-fatigue"),
        )
        self.assertGreater(ctl["last"]["value"], 0)
        # Without stored local load there is no fitness, whatever Intervals holds.
        self.assertEqual(self._progress()["ctl"]["status"], "insufficient_data")

    def test_the_progress_names_strength_sessions_without_load(self):
        rows = [
            _summary("ride", "2026-09-29", moving_duration_s=3600, training_load=80.0),
            _summary(
                "gym",
                "2026-09-30",
                sport="strength",
                elapsed_duration_s=2700,
                load_gap={"reason": "not_calibrated", "pairs": 7, "required_pairs": 20},
            ),
        ]
        result = self._progress({"days": 28}, rows=rows)
        coverage = result["strength_load_coverage"]
        self.assertEqual((coverage["sessions"], coverage["with_load"]), (1, 0))
        self.assertEqual(coverage["reason_counts"], {"not_calibrated": 1})
        self.assertEqual(coverage["missing"][0]["pairs"], 7)
        share = result["unloaded_duration_share"]
        # 2700 of 6300 s without load.
        self.assertEqual((share["window"], share["above_threshold"]), (0.429, True))

    def test_sport_filter_limits_buckets(self):
        rows = [
            _summary("a", "2026-09-29", sport="ride", moving_duration_s=600),
            _summary("b", "2026-09-29", sport="run", moving_duration_s=600),
        ]
        result = self._progress({"days": 7, "sport": "run"}, rows=rows)
        sports = result["week_list"][0]["sports"]
        self.assertEqual(["run"], list(sports))
        self.assertEqual(1, sports["run"]["sessions"])

    def test_plan_compliance_per_week(self):
        plan = {
            "training_calendar": [
                {
                    "starts_at_local": "2026-09-29T07:00:00",
                    "sport": "run",
                    "compliance": {"actual_activity": {"id": "x"}},
                },
                {
                    "starts_at_local": "2026-09-30T07:00:00",
                    "sport": "run",
                    "compliance": {"status": "missed"},
                },
            ]
        }
        rows = [_summary("a", "2026-09-29", sport="run", moving_duration_s=600)]
        result = self._progress({"days": 7}, rows=rows, plan=plan)
        self.assertEqual(
            {"available": True, "planned": 2, "completed": 1, "missed": 1},
            result["week_list"][0]["sports"]["run"]["plan"],
        )

    def test_mean_max_change_between_halves_for_ride_and_run(self):
        def ride(day, watts, environment="outdoor"):
            return {
                "date": day,
                "sport": "ride",
                "environment": environment,
                "power_profile": {
                    "status": "ok",
                    "source": "Test provider streams",
                    "duration_curve": [{"duration_seconds": 300, "watts": watts}],
                },
            }

        def run(day, speed):
            return {
                "date": day,
                "sport": "run",
                "environment": "outdoor",
                "running_profile": {
                    "status": "ok",
                    "source": "Test provider streams",
                    "speed": [{"duration_seconds": 300, "speed_mps": speed}],
                },
            }

        records = [
            ride("2026-09-09", 250),
            ride("2026-09-30", 270),
            ride("2026-09-08", 300, "indoor"),
            run("2026-09-10", 3.5),
            run("2026-09-29", 3.75),
        ]
        result = self._progress({"days": 28}, records=records)["mean_max_power"]
        five = {
            sport: next(
                d
                for d in result[sport]["outdoor"]["durations"]
                if d["duration_seconds"] == 300
            )
            for sport in ("ride", "run")
        }
        # The indoor 300 W ride stays out of the outdoor comparison.
        self.assertEqual(20, five["ride"]["change_watts"])
        self.assertEqual(0.25, five["run"]["change_speed_mps"])
        self.assertEqual("Test provider streams", result["ride"]["outdoor"]["source"])
        self.assertEqual(
            1, result["run"]["outdoor"]["periods"]["later"]["usable_records"]
        )
        indoor = result["ride"]["indoor"]["durations"]
        self.assertIsNone(
            next(d for d in indoor if d["duration_seconds"] == 300)["change_watts"]
        )

    def test_session_rpe_keeps_athlete_and_provider_counts(self):
        rows = [
            _summary("a", "2026-09-29", sport="run", elapsed_duration_s=1800, rpe=5),
            _summary("b", "2026-09-30", sport="run", elapsed_duration_s=1800),
        ]
        week = self._progress(
            {"days": 7}, rows=rows, feedback={"b": {"session_rpe": 4}}
        )["week_list"][0]
        load = week["sports"]["run"]["session_rpe_load"]
        self.assertEqual(270.0, load["value"])
        self.assertEqual({"athlete_feedback": 1, "provider": 1}, load["rpe_sources"])
        self.assertEqual("AU", load["unit"])

    def test_heart_rate_band_times_count_and_zone_times_do_not(self):
        rows = [
            _summary(
                "u",
                "2026-09-29",
                sport="run",
                moving_duration_s=700,
                heart_rate_zone_times=_zones(100, 100, 100, 100, 100, 100, 100),
                heart_rate_band_times=_zones(200, 200, 300),
                zone_models={
                    "heart_rate_zone_times": "local",
                    "heart_rate_band_times": "local",
                },
            )
        ]
        week = self._progress({"days": 7}, rows=rows)["week_list"][0]
        self.assertEqual(
            {"low": 200, "moderate": 200, "high": 300},
            week["sports"]["run"]["intensity_3zone"]["seconds"],
        )

    def test_running_week_without_records_is_marked_running(self):
        weeks = self._progress({"days": 7})["week_list"]
        self.assertEqual("incomplete_current_week_no_records", weeks[0]["status"])

    def test_sport_filter_limits_window_metrics(self):
        run = self._progress({"days": 28, "sport": "run"})
        self.assertNotIn("eftp", run)
        self.assertEqual(["method", "run"], sorted(run["mean_max_power"]))
        strength = self._progress({"days": 28, "sport": "strength"})
        self.assertNotIn("eftp", strength)
        self.assertNotIn("mean_max_power", strength)

    def test_mean_max_halves_split_on_started_weeks(self):
        records = [
            {
                "date": day,
                "sport": "ride",
                "environment": "outdoor",
                "power_profile": {
                    "status": "ok",
                    "duration_curve": [{"duration_seconds": 300, "watts": watts}],
                },
            }
            for day, watts in (("2026-09-08", 250), ("2026-09-29", 265))
        ]
        # 84 days from 2026-09-07 reach far past today (2026-10-02): 4 weeks started.
        result = self._progress({"days": 84, "start": "2026-09-07"}, records=records)[
            "mean_max_power"
        ]["ride"]["outdoor"]
        self.assertEqual("2026-09-21", result["periods"]["later"]["start"])
        five = next(d for d in result["durations"] if d["duration_seconds"] == 300)
        self.assertEqual(15, five["change_watts"])

    def test_curves_are_read_only_inside_their_window(self):
        reads = []
        service = self._service()
        service._curve_records = lambda: reads.append(1) or []
        self.assertEqual(
            {
                "status": "insufficient_data",
                "not_covered": {
                    "code": "fewer_than_two_started_weeks",
                    "label": "Weniger als zwei begonnene Wochen",
                },
            },
            service.progress({"days": 7}, "UTC")["mean_max_power"],
        )
        old = service.progress({"days": 28, "start": "2026-05-04"}, "UTC")
        outside = {
            "status": "outside_curve_window",
            "not_covered": {
                "code": "outside_curve_window",
                "label": "Zeitraum außerhalb der gespeicherten Kurven",
            },
        }
        for key in ("mean_max_power", "pace_at_heart_rate", "equal_effort"):
            self.assertEqual(outside, old[key])
        self.assertEqual([], reads)

    def test_a_comparison_block_without_a_value_names_why(self):
        def ride(day, environment="outdoor", watts=None, profile=None):
            curve = [{"duration_seconds": 300, "watts": watts}]
            return {
                "date": day,
                "sport": "ride",
                "environment": environment,
                "power_profile": {"status": "ok", "duration_curve": curve}
                if profile is None
                else profile,
            }

        def run(day, environment="outdoor", profile=None):
            return {
                "date": day,
                "sport": "run",
                "environment": environment,
                "running_profile": {} if profile is None else profile,
            }

        speed_ok = {
            "status": "ok",
            "speed": [{"duration_seconds": 300, "speed_mps": 3}],
        }
        no_value = {"status": "insufficient_data", "speed": []}
        # 28 days from 2026-09-07: the earlier half ends on 09-20, the later starts 09-21.
        cases = {
            "no_outdoor_ride": [],
            "no_outdoor_ride_later_half": [ride("2026-09-10", watts=250)],
            "no_outdoor_ride_earlier_half": [ride("2026-09-30", watts=250)],
            "no_power_curve": [ride("2026-09-10", profile={}), ride("2026-09-30")],
            "no_power_value": [
                ride("2026-09-10", profile={"status": "insufficient_data"}),
                ride("2026-09-30", profile={"status": "insufficient_data"}),
            ],
            "no_best_value_later_half": [
                ride("2026-09-10", watts=250),
                ride("2026-09-30", profile={"status": "ok", "duration_curve": []}),
            ],
        }
        for code, records in cases.items():
            with self.subTest(code=code):
                block = self._progress(
                    {"days": 28, "start": "2026-09-07", "sport": "ride"},
                    records=records,
                )["mean_max_power"]["ride"]["outdoor"]
                self.assertEqual(code, block["not_covered"]["code"])
        labels = {
            "Keine Outdoor-Fahrt im Zeitraum": [],
            "Keine Outdoor-Fahrt in der zweiten Hälfte": [ride("2026-09-10", watts=1)],
        }
        for label, records in labels.items():
            with self.subTest(label=label):
                block = self._progress(
                    {"days": 28, "start": "2026-09-07", "sport": "ride"},
                    records=records,
                )["mean_max_power"]["ride"]["outdoor"]
                self.assertEqual(label, block["not_covered"]["label"])
        # A run's speed curve: none stored, no flat window outdoors, a flat one found.
        speed = {
            "no_outdoor_run_later_half": [run("2026-09-10", profile=speed_ok)],
            "no_speed_curve": [run("2026-09-10"), run("2026-09-30")],
            "no_flat_speed_window": [
                run("2026-09-10", profile=no_value),
                run("2026-09-30", profile=no_value),
            ],
        }
        for code, records in speed.items():
            with self.subTest(code=code):
                block = self._progress(
                    {"days": 28, "start": "2026-09-07", "sport": "run"},
                    records=records,
                )["mean_max_power"]["run"]["outdoor"]
                self.assertEqual(code, block["not_covered"]["code"])
        indoor = self._progress(
            {"days": 28, "start": "2026-09-07", "sport": "run"},
            records=[
                run("2026-09-10", "indoor", no_value),
                run("2026-09-30", "indoor", no_value),
            ],
        )["mean_max_power"]["run"]["indoor"]
        self.assertEqual("no_speed_value", indoor["not_covered"]["code"])
        self.assertEqual(
            "Keine Geschwindigkeitskurve gespeichert",
            self._progress(
                {"days": 28, "start": "2026-09-07", "sport": "run"},
                records=[run("2026-09-10"), run("2026-09-30")],
            )["mean_max_power"]["run"]["outdoor"]["not_covered"]["label"],
        )
        # Values in both halves at no shared duration give no change either.
        apart = [
            ride("2026-09-10", watts=250),
            {
                **ride("2026-09-30"),
                "power_profile": {
                    "status": "ok",
                    "duration_curve": [{"duration_seconds": 60, "watts": 400}],
                },
            },
        ]
        block = self._progress(
            {"days": 28, "start": "2026-09-07", "sport": "ride"}, records=apart
        )["mean_max_power"]["ride"]["outdoor"]
        self.assertEqual("no_common_duration", block["not_covered"]["code"])
        # The reason leads its block, so a bounded read keeps it.
        self.assertEqual(["unit", "not_covered"], list(block)[:2])
        # A block with a change carries no reason.
        both = [ride("2026-09-10", watts=250), ride("2026-09-30", watts=270)]
        block = self._progress(
            {"days": 28, "start": "2026-09-07", "sport": "ride"}, records=both
        )["mean_max_power"]["ride"]["outdoor"]
        self.assertNotIn("not_covered", block)

    def test_the_pace_and_effort_blocks_name_why_they_are_not_covered(self):
        def row(day, environment="outdoor", profile=None):
            return {
                "date": day,
                "sport": "run",
                "environment": environment,
                "pace_at_hr_profile": profile or {},
            }

        values = {"days": 28, "start": "2026-09-07", "sport": "run"}
        for records, pace, effort in (
            ([], "no_outdoor_run", "no_outdoor_run"),
            (
                [row("2026-09-10")],
                "no_outdoor_run_later_half",
                "no_outdoor_run_later_half",
            ),
            (
                [row("2026-09-10"), row("2026-09-30")],
                "no_pace_curve",
                "too_few_steady_sessions",
            ),
            (
                [
                    row("2026-09-10", profile={"status": "ok"}),
                    row("2026-09-30", profile={"status": "ok"}),
                ],
                "no_pace_in_band_earlier_half",
                "too_few_steady_sessions",
            ),
        ):
            with self.subTest(pace=pace):
                result = self._progress(values, records=records)
                outdoor = result["pace_at_heart_rate"]["run"]["outdoor"]
                self.assertEqual(pace, outdoor["not_covered"]["code"])
                self.assertEqual("not_covered", next(iter(outdoor)))
                self.assertEqual(
                    effort,
                    result["equal_effort"]["run"]["outdoor"]["not_covered"]["code"],
                )
        self.assertEqual(
            {"code": "no_indoor_run", "label": "Kein Indoor-Lauf im Zeitraum"},
            self._progress(values)["equal_effort"]["run"]["indoor"]["not_covered"],
        )

    def test_curves_can_be_skipped_inside_their_window(self):
        reads = []
        service = self._service()
        service._curve_records = lambda: reads.append(1) or []
        values = {"days": 42, "start": "2026-09-07"}
        service.progress(values, "UTC", with_curves=False)
        self.assertEqual([], reads)
        service.progress(values, "UTC")
        self.assertEqual([1], reads)

    def test_accepted_windows_and_rejected_values(self):
        for days in (7, 28, 42, 56, 84):
            self.assertEqual(days // 7, self._progress({"days": days})["weeks"])
        for values in ({"days": 14}, {"days": 3660}, {"sport": "ride; drop"}):
            with self.subTest(values=values), self.assertRaises(AppError):
                self._progress(values)

    def test_report_section_keeps_its_windows(self):
        with self.assertRaises(AppError):
            self._service().read({"days": 42})

    def test_golden_fitness_window_of_the_progress_report(self):
        sessions, feedback, loads = golden_history()
        result = weekly_progress(
            start=GOLDEN_FIRST + timedelta(days=102),
            weeks=4,
            today=GOLDEN_FIRST + timedelta(days=129),
            sport="all",
            timezone="UTC",
            activity_summaries=sessions,
            session_feedback=feedback,
            local_load_days=loads,
            observed_at="2026-05-05T07:00:00+00:00",
        )
        self.assertEqual(
            result["ctl"],
            {
                "status": "ok",
                "first": {"date": "2026-04-13", "value": 46.1},
                "last": {"date": "2026-05-09", "value": 49.0},
                "change": 2.9,
                "observations": 25,
                "source": "Lokal berechnet (M7)",
                "method_id": "local-fitness-fatigue",
                "method_version": 1,
            },
        )
        self.assertEqual(result["effective_end"], "2026-05-10")


class ProgressToolTests(unittest.TestCase):
    def test_long_windows_belong_to_the_progress_section(self):
        report = Mock()
        report.progress.return_value = {"weeks": 12}
        reports = Mock(report=report)
        reports.timezone.return_value = "UTC"
        service = CoachActivityReadToolService(
            Mock(), Mock(), Mock(), date.today, reports
        )
        result = service.execute("get_training_report", {"days": 84})
        self.assertEqual({"weeks": 12}, result["progress"])
        self.assertEqual(["progress"], result["projection"]["requested_sections"])
        report.read.assert_not_called()
        for arguments in (
            {"days": 42, "sections": ["report"]},
            {"days": 84, "sections": ["progress", "report"]},
            {"days": 28, "sections": ["progress", "report"]},
            {"days": [42], "sections": ["progress", "report"]},
        ):
            with self.subTest(arguments=arguments), self.assertRaises(AppError):
                service.execute("get_training_report", arguments)

    def test_tool_schema_offers_long_windows_and_progress(self):
        tool = next(
            tool
            for tool in server.COACH_DIALOGUE_TOOLS
            if tool["name"] == "get_training_report"
        )
        properties = tool["parameters"]["properties"]
        self.assertEqual([7, 28, 42, 56, 84], properties["days"]["enum"])
        self.assertIn("progress", properties["sections"]["items"]["enum"])


if __name__ == "__main__":
    unittest.main()
