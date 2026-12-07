from __future__ import annotations

import unittest
from datetime import date

from backend.providers.garmin import (
    AFTER_NIGHT,
    GarminCollectionOptions,
    _collect_daily_stats,
    _dated_max_metrics,
    collect_garmin_data,
)
from backend.sync.garmin_metric_history import (
    metric_points,
    projected_metric,
)
from backend.sync.garmin_performance_history import (
    append_garmin_performance_history,
)

TODAY = date(2026, 10, 6)
START = date(2026, 7, 9)


def _ftp_history_rows(records):
    """The dated FTP the ingest history keeps of a ``cycling_ftp_history`` section."""
    payload = {"cycling_ftp_history": records}
    append_garmin_performance_history(payload, None, TODAY)
    return [
        (row["date"], row["metrics"]["cycling_ftp_watts"])
        for row in payload["performance_history"]
    ]


class GarminHistoricMetricCollectorTests(unittest.TestCase):
    def test_daily_summary_batch_fills_gaps_with_day_reader(self):
        calls = []

        class Client:
            def get_activities_by_date(self, *_args):
                return []

            def get_daily_summaries(self, start, end):
                calls.append(("batch", start, end))
                return [{"calendarDate": start, "steps": 10, "bmrKilocalories": 1}]

            def get_user_summary(self, day):
                calls.append(("day", day))
                return {"calendarDate": day, "steps": 20}

        result = {"errors": []}
        pagination = {}
        _collect_daily_stats(
            Client(),
            [(date(2026, 10, 5), TODAY)],
            result,
            pagination,
            lambda _service, _op, fn, _details: fn(),
            str,
            None,
        )
        # The 10-05 row has no total kcal, so it is completed per day first
        # (#3157); then the missing 10-06 is read by the day reader.
        self.assertEqual(
            calls[:3],
            [
                ("batch", "2026-10-05", "2026-10-06"),
                ("day", "2026-10-05"),
                ("day", "2026-10-06"),
            ],
        )
        self.assertEqual(len(result["daily_stats"]), 2)
        self.assertTrue(pagination["daily_stats"]["complete"])

    def test_daily_summary_batch_completes_missing_resting_energy_per_day(self):
        calls = []

        class Client:
            def get_daily_summaries(self, start, end):
                calls.append(("batch", start, end))
                return [
                    {"calendarDate": start, "calories": {"burnedResting": 1800}},
                    {"calendarDate": end, "calories": {"burnedTotal": 700}},
                ]

            def get_user_summary(self, day):
                calls.append(("day", day))
                return {"calendarDate": day, "bmrKilocalories": 1900}

        result = {"errors": []}
        pagination = {}
        _collect_daily_stats(
            Client(),
            [(date(2026, 10, 5), TODAY)],
            result,
            pagination,
            lambda _service, _op, fn, _details: fn(),
            str,
            None,
        )

        # 10-05 lacks the total, 10-06 the resting kcal: both are read per day
        # (#3157; before, a row with resting but no total stayed incomplete).
        self.assertEqual(
            calls,
            [
                ("batch", "2026-10-05", "2026-10-06"),
                ("day", "2026-10-05"),
                ("day", "2026-10-06"),
            ],
        )
        self.assertEqual(
            result["daily_stats"][1],
            {
                "calendarDate": "2026-10-06",
                "calories": {"burnedTotal": 700},
                "bmrKilocalories": 1900,
            },
        )
        self.assertEqual(result["daily_stats"][0]["calories"]["burnedResting"], 1800)
        self.assertTrue(pagination["daily_stats"]["complete"])

    def test_failed_resting_energy_completion_keeps_the_range_row(self):
        class Client:
            def get_daily_summaries(self, start, _end):
                return [{"calendarDate": start, "calories": {"burnedTotal": 700}}]

            def get_user_summary(self, _day):
                raise RuntimeError("synthetic day failure")

        result = {"errors": []}
        pagination = {}
        _collect_daily_stats(
            Client(),
            [(TODAY, TODAY)],
            result,
            pagination,
            lambda _service, _op, fn, _details: fn(),
            str,
            None,
        )

        self.assertEqual(
            result["daily_stats"],
            [{"calendarDate": "2026-10-06", "calories": {"burnedTotal": 700}}],
        )
        self.assertTrue(pagination["daily_stats"]["complete"])
        self.assertEqual(result["errors"], [])

    def test_daily_summary_batch_failure_keeps_partial_day_semantics(self):
        class Client:
            def get_daily_summaries(self, *_args):
                raise RuntimeError("synthetic batch failure")

            def get_user_summary(self, day):
                if day == "2026-10-06":
                    raise RuntimeError("synthetic day failure")
                return {"calendarDate": day, "steps": 20}

        result = {"errors": []}
        pagination = {}
        _collect_daily_stats(
            Client(),
            [(date(2026, 10, 5), TODAY)],
            result,
            pagination,
            lambda _service, _op, fn, _details: fn(),
            str,
            None,
        )
        self.assertEqual(len(result["daily_stats"]), 1)
        self.assertFalse(pagination["daily_stats"]["complete"])
        self.assertEqual(result["errors"][0]["source"], "daily_stats")

    def test_new_histories_are_isolated_and_bounded(self):
        calls = []

        class Client:
            def get_activities_by_date(self, *_args):
                return []

            def get_training_readiness_range(self, start, end):
                calls.append(("readiness", start, end))
                return [{"calendarDate": end, "trainingReadinessScore": 74}]

            def get_weekly_training_status(self, start, end):
                calls.append(("weekly", start, end))
                raise RuntimeError("synthetic unavailable")

        result = collect_garmin_data(
            Client(),
            [(TODAY, TODAY)],
            start=TODAY,
            today=TODAY,
            synced_at="sync",
            external_call=lambda _service, _op, fn, _details: fn(),
            redact=lambda _value: "redacted",
            options=GarminCollectionOptions(
                include_recovery=False,
                include_current_metrics=False,
                include_historic_metrics=True,
            ),
        )
        self.assertEqual(
            calls,
            [
                ("readiness", "2026-07-09", "2026-10-06"),
                ("weekly", "2026-07-09", "2026-10-06"),
            ],
        )
        self.assertEqual(
            result["training_readiness_history"][0]["trainingReadinessScore"], 74
        )
        self.assertEqual(result["errors"][0]["source"], "weekly_training_status")

    def daily_metric_collection(self, activity_id, *, due, known, fail=False):
        calls = []

        class Client:
            def get_activities_by_date(self, *_args):
                return [{"activityId": activity_id}]

            def get_training_readiness(self, day):
                calls.append("readiness")
                return {"calendarDate": day, "score": 70}

            def get_race_predictions(self):
                calls.append("race_predictions")
                if fail:
                    raise TimeoutError("timed out")
                return {"time5K": 1200}

            def get_max_metrics_range(self, *_args):
                calls.append("max_metrics")
                return []

            def get_endurance_score(self, *_args, **_kwargs):
                calls.append("endurance_score")
                return []

        result = collect_garmin_data(
            Client(),
            [(TODAY, TODAY)],
            start=TODAY,
            today=TODAY,
            synced_at="sync",
            external_call=lambda _service, _op, fn, _details: fn(),
            redact=lambda _value: "redacted",
            options=GarminCollectionOptions(
                include_recovery=False,
                include_daily_metrics=due,
                known_activity_ids=known,
            ),
        )
        return calls, result["provider_sync"]

    def test_maxmet_daily_rows_take_their_sport_objects_day(self):
        # #2345: the range leaves the row undated, so the stored element would be
        # keyed by its content; the collected row carries the day of its objects.
        rows = [
            {
                "generic": {"calendarDate": "2026-11-12", "vo2MaxPreciseValue": 54.3},
                "cycling": None,
            },
            {"calendarDate": "2026-11-11", "generic": {"calendarDate": "2026-11-11"}},
            {"generic": None, "cycling": None},
        ]
        self.assertEqual(
            [row.get("calendarDate") for row in _dated_max_metrics(rows)],
            ["2026-11-12", "2026-11-11", None],
        )
        self.assertEqual(_dated_max_metrics({"x": 1}), {"x": 1})

    def test_daily_metrics_are_skipped_until_due_or_a_new_activity(self):
        calls, provider_sync = self.daily_metric_collection(
            1, due=False, known=frozenset({"1"})
        )
        # The SDK-only readiness waits for the day's SDK read too (#4765).
        self.assertEqual(calls, [])
        self.assertNotIn("daily_metrics_on", provider_sync)
        self.assertIn("readiness", provider_sync["skipped_sources"])
        self.assertIn("race_predictions", provider_sync["skipped_sources"])
        self.assertIn("endurance_score", provider_sync["skipped_sources"])

        calls, provider_sync = self.daily_metric_collection(
            2, due=False, known=frozenset({"1"})
        )
        self.assertEqual(
            calls, ["readiness", "race_predictions", "max_metrics", "endurance_score"]
        )
        self.assertEqual(provider_sync["daily_metrics_on"], TODAY.isoformat())
        self.assertNotIn("skipped_sources", provider_sync)

        calls, provider_sync = self.daily_metric_collection(1, due=True, known=None)
        self.assertIn("race_predictions", calls)
        self.assertEqual(provider_sync["daily_metrics_on"], TODAY.isoformat())
        self.assertNotIn("daily_metrics_retry", provider_sync)

    def test_the_sdk_only_reads_run_only_in_the_days_sdk_read(self):
        # #4765: training load, status, daily status, load balance, readiness and the
        # device sync time ran on every refresh; now the day's first read, a new
        # activity and the athlete's refresh carry them, and never a rate-limit hold.
        calls: list[str] = []

        class Client:
            def get_activities_by_date(self, *_args):
                return [{"activityId": 9}]

            def get_sleep_daily(self, *_args):
                return []

            def get_hrv_data_range(self, *_args):
                return []

            def get_user_summary(self, _day):
                return {}

            def get_heart_rates(self, _day):
                return {}

            def get_training_load_activities(self, *_args):
                calls.append("training_load_activities")
                return []

            def get_training_status(self, _day):
                calls.append("training_status")
                return {}

            def get_daily_training_status(self, _day):
                calls.append("daily_training_status")
                return {}

            def get_training_four_week_load_balance(self, _day):
                calls.append("training_load_balance")
                return {}

            def get_training_readiness(self, _day):
                calls.append("readiness")
                return {}

            def get_sync_timestamp(self):
                calls.append("device_sync")
                return "2026-11-20T10:00:00"

            def ensure_sdk(self):
                # The SDK login: it reads the profile and settings from Garmin (#4787).
                calls.append("login")

        def run(*, due, known, hold=None):
            calls.clear()
            collect_garmin_data(
                Client(),
                [(TODAY, TODAY)],
                start=TODAY,
                today=TODAY,
                synced_at="sync",
                external_call=lambda _service, _op, fn, _details: fn(),
                redact=lambda _value: "redacted",
                options=GarminCollectionOptions(
                    include_daily_metrics=due,
                    known_activity_ids=known,
                    rate_limit_until=hold,
                    include_historic_metrics=False,
                ),
            )
            return sorted(calls)

        everything = sorted(
            [
                "training_load_activities",
                "training_status",
                "daily_training_status",
                "training_load_balance",
                "readiness",
                "device_sync",
                # The SDK login comes with the first SDK read, never without (#4787).
                "login",
            ]
        )
        self.assertEqual(run(due=False, known=frozenset({"9"})), [])
        self.assertEqual(run(due=False, known=frozenset({"1"})), everything)
        self.assertEqual(run(due=True, known=None), everything)
        self.assertEqual(
            run(due=True, known=None, hold=lambda: "until"),
            [],
        )

    def test_the_days_sdk_read_waits_for_tonights_night(self):
        # #4765: readiness and training status exist only once the night is synced.
        calls: list[str] = []
        night = {
            "calendarDate": TODAY.isoformat(),
            "dailySleepDTO": {
                "calendarDate": TODAY.isoformat(),
                "sleepTimeSeconds": 25_000,
            },
        }

        class Client:
            def __init__(self, sleep):
                self.sleep = sleep

            def get_activities_by_date(self, *_args):
                return []

            def get_sleep_daily(self, *_args):
                return self.sleep

            def get_hrv_data_range(self, *_args):
                return []

            def get_user_summary(self, _day):
                return {}

            def get_heart_rates(self, _day):
                return {}

            def get_training_readiness(self, _day):
                calls.append("readiness")
                return {}

        def run(sleep, mode):
            calls.clear()
            result = collect_garmin_data(
                Client(sleep),
                [(TODAY, TODAY)],
                start=TODAY,
                today=TODAY,
                synced_at="sync",
                external_call=lambda _service, _op, fn, _details: fn(),
                redact=lambda _value: "redacted",
                options=GarminCollectionOptions(
                    include_daily_metrics=mode, include_historic_metrics=False
                ),
            )
            return result["provider_sync"]

        waiting = run([], AFTER_NIGHT)
        self.assertEqual(calls, [])
        # The window was reconciled, the SDK reads stay due.
        self.assertEqual(waiting["daily_metrics_on"], TODAY.isoformat())
        self.assertNotIn("sdk_read_on", waiting)
        self.assertIn("readiness", waiting["skipped_sources"])

        read = run([night], AFTER_NIGHT)
        self.assertEqual(calls, ["readiness"])
        self.assertEqual(read["sdk_read_on"], TODAY.isoformat())
        # An earlier night is not tonight's.
        old = {
            **night,
            "dailySleepDTO": {**night["dailySleepDTO"], "calendarDate": "2026-10-04"},
            "calendarDate": "2026-10-04",
        }
        run([old], AFTER_NIGHT)
        self.assertEqual(calls, [])
        # From 11:00 the service passes True: no waiting.
        run([], True)
        self.assertEqual(calls, ["readiness"])

    def test_failed_daily_metric_is_marked_for_retry(self):
        _calls, provider_sync = self.daily_metric_collection(
            1, due=True, known=None, fail=True
        )
        self.assertEqual(provider_sync["daily_metrics_on"], TODAY.isoformat())
        self.assertEqual(provider_sync["daily_metrics_retry"], ["race_predictions"])

    def test_endurance_score_dto_range_is_unwrapped(self):
        points = metric_points(
            {
                "enduranceScoreDTO": {
                    "calendarDate": "2026-10-05",
                    "overallScore": 712,
                    "timestamp": 123,
                }
            },
            start=START,
            end=TODAY,
        )
        self.assertEqual(points[0]["date"], "2026-10-05")
        self.assertEqual(
            points[0]["values"], {"overallScore": 712.0, "timestamp": 123.0}
        )

    def test_known_sdk_methods_get_bounded_dates_and_explicit_aggregation(self):
        calls = []

        class Client:
            def get_activities_by_date(self, *_args):
                return []

            def get_functional_threshold_power_range(self, start, end, **kwargs):
                calls.append(("ftp", start, end, kwargs))
                return []

            def get_endurance_score(self, start, end=None, aggregation="weekly"):
                calls.append(("endurance", start, end, aggregation))
                return []

            def get_running_tolerance(self, start, end, aggregation="weekly"):
                calls.append(("tolerance", start, end, aggregation))
                return []

        result = collect_garmin_data(
            Client(),
            [(TODAY, TODAY)],
            start=TODAY,
            today=TODAY,
            synced_at="sync",
            external_call=lambda _service, _op, fn, _details: fn(),
            redact=str,
            options=GarminCollectionOptions(
                include_recovery=False,
                include_current_metrics=False,
                include_historic_metrics=True,
            ),
        )

        self.assertEqual(
            calls,
            [
                (
                    "ftp",
                    "2026-07-09",
                    "2026-10-06",
                    {"sport": "CYCLING", "aggregation": "daily"},
                ),
                ("endurance", "2026-07-09", "2026-10-06", "daily"),
                ("tolerance", "2026-07-09", "2026-10-06", "daily"),
            ],
        )
        self.assertEqual(result["errors"], [])
        self.assertEqual(
            result["provider_sync"]["pagination"]["endurance_score"]["aggregation"],
            "daily",
        )

    def test_missing_capabilities_are_explained_without_failing_other_sources(self):
        class Client:
            def get_activities_by_date(self, *_args):
                return []

        result = collect_garmin_data(
            Client(),
            [(TODAY, TODAY)],
            start=TODAY,
            today=TODAY,
            synced_at="sync",
            external_call=lambda _service, _op, fn, _details: fn(),
            redact=str,
            options=GarminCollectionOptions(
                include_recovery=False,
                include_current_metrics=False,
                include_historic_metrics=True,
            ),
        )
        for source in ("cycling_ftp_history", "endurance_score", "running_tolerance"):
            self.assertEqual(
                result["provider_sync"]["pagination"][source]["status"],
                "unsupported",
            )
        self.assertEqual(result["errors"], [])

    def test_one_optional_failure_does_not_suppress_other_metrics(self):
        class Client:
            def get_activities_by_date(self, *_args):
                return []

            def get_functional_threshold_power_range(self, *_args, **_kwargs):
                raise RuntimeError("synthetic FTP failure")

            def get_endurance_score(self, start, end=None, aggregation="weekly"):
                return {"date": end, "undocumentedMetric": 12}

            def get_running_tolerance(self, start, end, aggregation="weekly"):
                return []

        result = collect_garmin_data(
            Client(),
            [(TODAY, TODAY)],
            start=TODAY,
            today=TODAY,
            synced_at="sync",
            external_call=lambda _service, _op, fn, _details: fn(),
            redact=lambda _value: "redacted",
            options=GarminCollectionOptions(
                include_recovery=False,
                include_current_metrics=False,
                include_historic_metrics=True,
            ),
        )
        self.assertEqual(
            [item["source"] for item in result["errors"]], ["cycling_ftp_history"]
        )
        self.assertIn("endurance_score", result)
        self.assertIn("running_tolerance", result)

    def test_invalid_record_shape_isolated_as_capability_error(self):
        class Client:
            def get_activities_by_date(self, *_args):
                return []

            def get_functional_threshold_power_range(self, *_args, **_kwargs):
                return ["invalid"]

            def get_endurance_score(self, *_args, **_kwargs):
                return []

            def get_running_tolerance(self, *_args, **_kwargs):
                return []

        result = collect_garmin_data(
            Client(),
            [(TODAY, TODAY)],
            start=TODAY,
            today=TODAY,
            synced_at="sync",
            external_call=lambda _service, _op, fn, _details: fn(),
            redact=str,
            options=GarminCollectionOptions(
                include_recovery=False,
                include_current_metrics=False,
                include_historic_metrics=True,
            ),
        )
        self.assertEqual(result["errors"][0]["source"], "cycling_ftp_history")
        self.assertFalse(
            result["provider_sync"]["pagination"]["cycling_ftp_history"]["complete"]
        )


class GarminHistoricMetricNormalizationTests(unittest.TestCase):
    def test_readiness_recalculations_and_weekly_status_project_with_dates(self):
        readiness = metric_points(
            [
                {"calendarDate": "2026-10-05", "trainingReadinessScore": 60},
                {"calendarDate": "2026-10-05", "trainingReadinessScore": 72},
            ],
            start=START,
            end=TODAY,
        )
        weekly = metric_points(
            {
                "weeklyTrainingStatusDTOList": [
                    {"calendarDate": "2026-10-05", "dailyTrainingLoadAcute": 80}
                ]
            },
            start=START,
            end=TODAY,
        )
        self.assertEqual(readiness[0]["values"]["trainingReadinessScore"], 72)
        self.assertEqual(weekly[0]["values"]["dailyTrainingLoadAcute"], 80)
        nested = projected_metric(
            {
                "weeklyTrainingStatus": [
                    {
                        "summaryDate": "2026-10-05",
                        "acuteTrainingLoadDTO": {"acuteTrainingLoad": 81},
                    }
                ]
            },
            start=START,
            end=TODAY,
            aggregation="weekly",
            metric="weekly_training_status",
            synced_at="sync",
        )
        self.assertEqual(nested["points"][0]["values"]["dailyTrainingLoadAcute"], 81)
        self.assertEqual(nested["points"][0]["value"], 81)
        projected_readiness = projected_metric(
            [{"calendarDate": "2026-10-05", "trainingReadinessScore": 72}],
            start=START,
            end=TODAY,
            aggregation="daily",
            metric="training_readiness_history",
            synced_at="sync",
        )
        self.assertEqual(projected_readiness["points"][0]["value"], 72)

    def test_readiness_chart_value_takes_score_before_the_long_spelling(self):
        points = metric_points(
            [
                {
                    "calendarDate": "2026-10-05",
                    "score": 64,
                    "trainingReadinessScore": 71,
                },
                {"calendarDate": "2026-10-04", "trainingReadinessScore": 71},
            ],
            start=START,
            end=TODAY,
        )
        projected = projected_metric(
            [
                {
                    "calendarDate": "2026-10-05",
                    "score": 64,
                    "trainingReadinessScore": 71,
                },
                {"calendarDate": "2026-10-04", "trainingReadinessScore": 71},
            ],
            start=START,
            end=TODAY,
            aggregation="daily",
            metric="training_readiness_history",
            synced_at="sync",
        )
        self.assertEqual(len(points), 2)
        self.assertEqual(
            [(row["date"], row["value"]) for row in projected["points"]],
            [("2026-10-04", 71), ("2026-10-05", 64)],
        )

    def test_endurance_group_map_list_projects_like_the_keyed_mapping(self):
        keyed = {
            "2026-09-28": {"groupAverage": 6850},
            "2026-10-05": {"groupAverage": 7000},
        }
        listed = [
            {"date": "2026-09-28", "groupAverage": 6850},
            {"calendarDate": "2026-10-05", "groupAverage": 7000},
        ]
        for group_map in (keyed, listed):
            points = metric_points({"groupMap": group_map}, start=START, end=TODAY)
            self.assertEqual(
                [row["values"]["groupAverage"] for row in points], [6850, 7000]
            )

    def test_endurance_group_list_entry_with_two_date_keys_keeps_its_point(self):
        points = metric_points(
            {
                "groupMap": [
                    {
                        "calendarDate": "2026-09-28T00:00:00",
                        "summaryDate": "2026-09-29",
                        "groupAverage": 6850,
                    }
                ]
            },
            start=START,
            end=TODAY,
        )
        self.assertEqual(
            [(row["date"], row["values"]["groupAverage"]) for row in points],
            [("2026-09-28", 6850)],
        )

    def test_wire_range_formats_preserve_ftp_and_endurance_weeks(self):
        points = _ftp_history_rows(
            [
                {"from": "2026-10-01T00:00:00", "value": 270, "series": "CYCLING"},
                {"from": "2026-10-02", "value": 275},
                {"from": "2026-10-03", "calendarDate": "2026-10-04", "value": 280},
                {"from": "2026-10-07", "value": 290},
                {"value": 300},
            ]
        )
        # A range record also naming a calendarDate keeps its range day: a named
        # deviation from the legacy reader, which dropped it (#2081).
        self.assertEqual(
            points,
            [
                ("2026-10-01", 270),
                ("2026-10-02", 275),
                ("2026-10-03", 280),
            ],
        )
        endurance = metric_points(
            {
                "groupMap": {
                    "2026-09-28": {"groupAverage": 6850, "groupMax": 6900},
                    "2026-10-05": {"groupAverage": 7000},
                    "2026-10-12": {"groupAverage": 7100},
                    "invalid": {"groupAverage": 7200},
                }
            },
            start=START,
            end=TODAY,
        )
        self.assertEqual(
            [row["values"]["groupAverage"] for row in endurance], [6850, 7000]
        )

    def test_ftp_requires_known_field_dated_finite_bounded_non_future_values(self):
        points = _ftp_history_rows(
            [
                {"calendarDate": "2026-10-01", "functionalThresholdPower": 270},
                {"calendarDate": "2026-10-01", "functionalThresholdPower": 0},
                {"calendarDate": "2026-10-01", "value": 280},
                {"calendarDate": "2026-10-07", "functionalThresholdPower": 290},
                {"calendarDate": "not-date", "functionalThresholdPower": 260},
                {
                    "calendarDate": "2026-10-02",
                    "functionalThresholdPower": float("inf"),
                },
            ]
        )
        self.assertEqual(points, [("2026-10-01", 270)])

    def test_generic_metrics_keep_field_names_unknown_and_deduplicate_dates(self):
        points = metric_points(
            [
                {"date": "2026-10-01", "mysteryA": 12.5, "mysteryB": "4"},
                {"date": "2026-10-01", "mysteryA": 14},
                {"date": "2026-10-07", "future": 3},
                {"date": "2026-10-02", "bad": float("nan")},
                {"date": "invalid", "undated": 8},
                {"mystery": 3},
            ],
            start=START,
            end=TODAY,
        )
        self.assertEqual(
            points,
            [
                {
                    "date": "2026-10-01",
                    "values": {"mysteryA": 14, "mysteryB": 4},
                    "source": "Garmin Connect",
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
