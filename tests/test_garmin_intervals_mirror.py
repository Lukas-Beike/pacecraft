"""Garmin values mirrored into Pacecraft's own Intervals.icu fields (#5132).

Garmin (Personal API and SDK) and Intervals.icu are mocked; the Intervals.icu
side runs through the real ``IntervalsClient`` guards with a fake request, so no
request leaves the test. Payload shapes follow Garmin's Personal API spec and
the pinned SDK; values are synthetic.
"""

from __future__ import annotations

import json
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

from support import temp_database

from backend.canonical.vocabulary import RemoteLinkState
from backend.db.remote_links import RemoteLinkRepository
from backend.errors import AppError
from backend.providers.garmin_intervals_fields import FIELDS
from backend.providers.intervals_client import IntervalsClient
from backend.sync.garmin_intervals_mirror import (
    BACKFILL_KEY,
    INTERVALS,
    KIND,
    REGISTRY_KEY,
    GarminIntervalsMirror,
    summarize_garmin_mirror,
)

TODAY = "2026-12-22"
SECRET = "fake-provider-text-77"


class FakePersonal:
    """The Personal API reads of the mirror, by Garmin's field names."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.fail_hrv = False

    def get_user_summary(self, day: str) -> dict[str, Any]:
        self.calls.append(f"summary:{day}")
        return {
            "calendarDate": day,
            "bodyBatteryAtWakeTime": 78,
            "bodyBatteryHighestValue": 90,
            "bodyBatteryLowestValue": 12,
            "bodyBatteryDuringSleep": 55,
            "averageStressLevel": -1,  # Garmin's "no data": left out
            "highStressDuration": 1260,  # 21 minutes
            "moderateIntensityMinutes": 30,
            "vigorousIntensityMinutes": None,
        }

    def get_daily_sleep(self, day: str) -> dict[str, Any]:
        self.calls.append(f"sleep:{day}")
        return {
            "calendarDate": day,
            "deepSleepSeconds": 5400,  # 90 minutes
            "remSleepSeconds": 6000,  # 100 minutes
            "awakeSleepSeconds": 600,
            "sleepNeed": {"actual": 480},
            "avgHeartRate": 47.0,
            "lowestSpO2Value": 91,
            "lowestRespirationValue": 10.4,
            "avgSleepStress": 14.6,
        }

    def get_hrv_range(self, start: str, end: str) -> dict[str, Any]:
        self.calls.append(f"hrv:{start}:{end}")
        if self.fail_hrv:
            raise AppError(502, SECRET, reason="upstream_unavailable")
        return {
            "hrvSummaries": [
                {
                    "calendarDate": TODAY,
                    "status": "BALANCED",
                    "weeklyAvg": 62,
                    "baseline": {"balancedLow": 55, "balancedUpper": 70},
                },
                {"calendarDate": "2026-12-21", "status": "INVALID"},
            ]
        }

    def get_max_metrics_range(self, start: str, end: str) -> list[dict[str, Any]]:
        self.calls.append(f"maxmet:{start}:{end}")
        return [{"cycling": {"calendarDate": TODAY, "vo2MaxPreciseValue": 58.34}}]


class FakeSdk:
    def get_morning_training_readiness(self, day: str) -> dict[str, Any]:
        return {"calendarDate": day, "score": 71, "level": "HIGH", "recoveryTime": 690}

    def get_training_status(self, day: str) -> dict[str, Any]:
        return {
            "mostRecentTrainingStatus": {
                "latestTrainingStatusData": {
                    "3400000001": {
                        "calendarDate": day,
                        "primaryTrainingDevice": True,
                        "trainingStatus": 7,
                        "trainingStatusFeedbackPhrase": "PRODUCTIVE_3",
                    },
                    "3400000002": {
                        "primaryTrainingDevice": False,
                        "trainingStatusFeedbackPhrase": "DETRAINING",
                    },
                }
            }
        }

    def get_race_predictions(self) -> dict[str, Any]:
        return {
            "time5K": 1265,
            "time10K": 2650,
            "timeHalfMarathon": 5900,
            "timeMarathon": 12600,
        }

    def get_lactate_threshold(self) -> dict[str, Any]:
        # 4.0 m/s is 250 s per km.
        return {"speed_and_heart_rate": {"heartRate": 171, "speed": 0.4}, "power": {}}

    def get_cycling_ftp(self) -> list[dict[str, Any]]:
        return [{"functionalThresholdPower": 285}]


class FakeIntervals:
    """The Intervals.icu answers, behind the real client's guards."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self.puts: list[tuple[str, dict[str, Any]]] = []
        self.fail_put: Exception | None = None

    def __call__(self, method: str, url: str, body: Any = None, *_a: Any, **_k: Any):
        if method == "GET":
            return list(self.items)
        if method == "POST":
            self.posts.append(body)
            item = {**body, "id": 100 + len(self.posts), "athlete_id": "i1"}
            self.items.append(item)
            return item
        if self.fail_put is not None:
            raise self.fail_put
        self.puts.append((url.rsplit("/", 1)[1], body))
        return body


class GarminIntervalsMirrorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, schema=True)
        self.now = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
        self.personal: FakePersonal | None = FakePersonal()
        self.sdk_ready = True
        self.sdk_fails = False
        self.intervals = FakeIntervals()
        config = type(
            "ConfigStub", (), {"intervals_api_key": "k", "intervals_athlete_id": "i1"}
        )()
        self.client = IntervalsClient(config, request=self.intervals)
        self.configured = True
        self.mirror = GarminIntervalsMirror(
            lambda: self.manager,
            lambda: self.client,
            lambda: self.configured,
            lambda: self.personal,
            self.session,
            lambda: self.sdk_ready,
            lambda: self.now,
        )

    @contextmanager
    def session(self):
        if self.sdk_fails:
            raise AppError(409, SECRET, reason="garmin_sdk_required")
        yield FakeSdk()

    def read(self, work: Any) -> Any:
        with self.manager.reader() as db:
            return work(db)

    def kv(self, key: str) -> Any:
        row = self.read(
            lambda db: db.execute(
                "SELECT value FROM kv WHERE key = ?", (key,)
            ).fetchone()
        )
        return None if row is None else row["value"]

    def written(self, day: str = TODAY) -> dict[str, Any]:
        return next(body for put_day, body in self.intervals.puts if put_day == day)

    def test_first_run_backfills_creates_private_fields_and_writes_values(self):
        self.assertEqual(14, self.mirror.mirror())
        # The Personal API serves the wellness fields, never the SDK; the range
        # reads cover the 14 backfilled days.
        self.assertIn("hrv:2026-12-09:2026-12-22", self.personal.calls)
        self.assertEqual(14, sum(c.startswith("sleep:") for c in self.personal.calls))
        self.assertEqual(
            {
                "id": TODAY,
                "GarminBodyBatteryWake": 78,
                "GarminBodyBatteryHigh": 90,
                "GarminBodyBatteryLow": 12,
                "GarminBodyBatterySleep": 55,
                "GarminStressHighMin": 21,
                "GarminIntensityModerate": 30,
                "GarminSleepDeepMin": 90,
                "GarminSleepRemMin": 100,
                "GarminSleepAwakeMin": 10,
                "GarminSleepNeedMin": 480,
                "GarminSleepHR": 47,
                "GarminSleepSpO2Low": 91,
                "GarminSleepRespLow": 10.4,
                "GarminSleepStress": 15,
                "GarminHrvStatus": "BALANCED",
                "GarminHrvWeeklyAvg": 62,
                "GarminHrvBaselineLow": 55,
                "GarminHrvBaselineHigh": 70,
                "GarminVo2maxCycling": 58.3,
                "GarminTrainingReadiness": 71,
                "GarminReadinessLevel": "HIGH",
                "GarminRecoveryHours": 11.5,
                "GarminTrainingStatus": "PRODUCTIVE",
                "GarminRace5k": "0:21:05",
                "GarminRace10k": "0:44:10",
                "GarminRaceHalf": "1:38:20",
                "GarminRaceMarathon": "3:30:00",
                "GarminLthr": 171,
                "GarminLtPace": "4:10",
                "GarminFtpCycling": 285,
            },
            self.written(),
        )
        # A missing or unlisted value is left out, never sent as 0 or null: the
        # stress average (-1), vigorous minutes (null), an INVALID HRV status;
        # Garmin's latest values belong to today only.
        yesterday = self.written("2026-12-21")
        for code in ("GarminStressAvg", "GarminIntensityVigorous", "GarminHrvStatus"):
            self.assertNotIn(code, yesterday)
        self.assertNotIn("GarminRace5k", yesterday)
        self.assertEqual("PRODUCTIVE", yesterday["GarminTrainingStatus"])
        # Fields are created once a value was seen, each private, named, coded
        # and described as the issue says; the registry keeps id and type.
        created = {post["content"]["code"]: post for post in self.intervals.posts}
        self.assertEqual(30, len(created))
        self.assertNotIn("GarminStressAvg", created)
        self.assertEqual(
            {
                "type": "INPUT_FIELD",
                "visibility": "PRIVATE",
                "name": "Garmin Sleeping HR (bpm)",
                "description": "Source: Garmin Connect (Personal API, field "
                "`dailySleep.avgHeartRate`). Mirrored automatically by Pacecraft, "
                "not computed by Intervals.icu. Do not edit by hand.",
                "content": {"code": "GarminSleepHR", "type": "numeric"},
            },
            created["GarminSleepHR"],
        )
        self.assertIn(
            "(unofficial SDK, field `readiness.score`)",
            created["GarminTrainingReadiness"]["description"],
        )
        self.assertEqual("text", created["GarminRace5k"]["content"]["type"])
        registry = json.loads(self.kv(REGISTRY_KEY))
        self.assertEqual(
            {"id": 101, "type": "INPUT_FIELD"},
            registry[self.intervals.posts[0]["content"]["code"]],
        )
        for field in FIELDS:
            self.assertRegex(field.code, r"^Garmin[A-Z][A-Za-z0-9]*$")
            self.assertTrue(field.name.startswith("Garmin "))
        link = self.read(
            lambda db: RemoteLinkRepository().get(db, KIND, TODAY, INTERVALS)
        )
        self.assertIs(RemoteLinkState.SYNCED, link.sync_state)
        self.assertEqual(TODAY, self.kv(BACKFILL_KEY))

    def test_later_runs_mirror_three_days_and_resend_nothing_unchanged(self):
        self.mirror.mirror()
        self.intervals.puts.clear()
        self.intervals.posts.clear()
        self.personal.calls.clear()
        self.assertEqual(3, self.mirror.mirror())
        self.assertEqual([], self.intervals.puts)
        self.assertEqual([], self.intervals.posts)
        self.assertIn("hrv:2026-12-20:2026-12-22", self.personal.calls)
        counts = self.read(summarize_garmin_mirror)
        self.assertEqual(14, counts["days_written"])
        self.assertEqual(14, counts["synced_days"])
        self.assertEqual(1, counts["filled"]["GarminRace5k"])
        self.assertTrue(counts["backfill_done"])

    def test_an_existing_code_not_registered_aborts_that_field(self):
        # Another item (the athlete's own, or another app's) already holds the
        # code: never adopted, never written, counted as a collision.
        self.intervals.items.append(
            {
                "id": 7,
                "type": "INPUT_FIELD",
                "visibility": "PRIVATE",
                "content": {"code": "GarminSleepHR", "type": "numeric"},
            }
        )
        self.mirror.mirror()
        self.assertNotIn(
            "GarminSleepHR", {p["content"]["code"] for p in self.intervals.posts}
        )
        self.assertNotIn("GarminSleepHR", self.written())
        self.assertNotIn("GarminSleepHR", json.loads(self.kv(REGISTRY_KEY)))
        self.assertEqual(1, self.read(summarize_garmin_mirror)["field_collisions"])

    def test_a_registered_field_no_longer_private_or_copied_is_not_written(self):
        self.mirror.mirror()
        self.intervals.puts.clear()
        for item in self.intervals.items:
            if item["content"]["code"] == "GarminSleepHR":
                item["visibility"] = "PUBLIC"
            if item["content"]["code"] == "GarminLthr":
                item["from_id"] = 3
        self.personal.get_daily_sleep = Mock(
            return_value={"avgHeartRate": 50, "deepSleepSeconds": 60}
        )
        self.mirror.mirror()
        sent = self.written()
        self.assertNotIn("GarminSleepHR", sent)
        self.assertNotIn("GarminLthr", sent)
        self.assertEqual(1, sent["GarminSleepDeepMin"])
        self.assertEqual(2, self.read(summarize_garmin_mirror)["field_mismatches"])
        codes = [post["content"]["code"] for post in self.intervals.posts]
        self.assertEqual(1, codes.count("GarminSleepHR"))  # never created again

    def test_an_sdk_failure_leaves_only_the_sdk_fields_empty(self):
        self.sdk_fails = True
        with self.assertLogs("intervals_coach", "WARNING") as logs:
            self.mirror.mirror()
        self.assertNotIn(SECRET, "\n".join(logs.output))
        sent = self.written()
        self.assertEqual(47, sent["GarminSleepHR"])
        for code in (
            "GarminTrainingReadiness",
            "GarminTrainingStatus",
            "GarminRace5k",
            "GarminFtpCycling",
        ):
            self.assertNotIn(code, sent)
        self.assertEqual(
            {"sdk_session:garmin_sdk_required": 1},
            self.read(summarize_garmin_mirror)["failed"],
        )

    def test_without_an_sdk_login_the_sdk_is_not_opened(self):
        self.sdk_ready = False
        self.sdk_fails = True  # would count a failure if opened
        self.mirror.mirror()
        self.assertEqual({}, self.read(summarize_garmin_mirror)["failed"])
        self.assertNotIn("GarminReadinessLevel", self.written())

    def test_a_failed_family_leaves_the_others_and_no_provider_text_in_logs(self):
        self.personal.fail_hrv = True
        with self.assertLogs("intervals_coach", "WARNING") as logs:
            self.mirror.mirror()
        self.assertNotIn("GarminHrvStatus", self.written())
        self.assertEqual(47, self.written()["GarminSleepHR"])
        self.assertNotIn(
            SECRET, "\n".join(logs.output) + repr([r.__dict__ for r in logs.records])
        )
        report = self.read(summarize_garmin_mirror)
        self.assertEqual({"read_hrvSummary:upstream_unavailable": 1}, report["failed"])
        self.assertNotIn(SECRET, json.dumps(report))
        self.assertNotIn("BALANCED", json.dumps(report))

    def test_a_failed_write_stays_pending_and_the_tick_resends_it(self):
        self.intervals.fail_put = AppError(503, SECRET, reason="upstream_unavailable")
        with self.assertLogs("intervals_coach", "WARNING") as logs:
            self.assertEqual(0, self.mirror.mirror())
        self.assertNotIn(SECRET, "\n".join(logs.output))
        report = self.read(summarize_garmin_mirror)
        self.assertEqual(14, report["pending_days"])
        self.assertNotIn(SECRET, json.dumps(report))
        self.intervals.fail_put = None
        self.assertEqual(5, self.mirror.retry_pending())
        self.assertEqual(5, len(self.intervals.puts))
        self.assertEqual(9, self.read(summarize_garmin_mirror)["pending_days"])
        # A later refresh writes the window's days from fresh values.
        self.now = datetime(2026, 12, 22, 18, 0, tzinfo=UTC)
        self.mirror.mirror()
        self.assertEqual(30, len(self.written()) - 1)

    def test_nothing_runs_without_intervals_or_the_personal_api(self):
        self.configured = False
        self.assertEqual(0, self.mirror.mirror())
        self.assertEqual(0, self.mirror.retry_pending())
        self.configured = True
        self.personal = None  # no Personal API key: no SDK stand-in either
        self.sdk_fails = True
        self.assertEqual(0, self.mirror.mirror())
        self.assertEqual([], self.intervals.puts)
        self.assertEqual([], self.intervals.posts)
        self.assertEqual({}, self.read(summarize_garmin_mirror)["failed"])


if __name__ == "__main__":
    unittest.main()
