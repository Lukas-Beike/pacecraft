"""Garmin values mirrored into Pacecraft's own Intervals.icu fields (#5132).

Garmin (Personal API and SDK) and Intervals.icu are mocked; the Intervals.icu
side runs through the real ``IntervalsClient`` guards with a fake request, so no
request leaves the test. Payload shapes follow Garmin's Personal API spec and
the pinned SDK; values are synthetic.
"""

from __future__ import annotations

import json
import logging
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock, patch

from support import temp_database

from backend.canonical.vocabulary import RemoteLinkState
from backend.db.remote_links import RemoteLinkRepository
from backend.errors import AppError
from backend.providers import garmin_intervals_fields
from backend.providers.garmin_intervals_fields import FIELDS
from backend.providers.intervals_client import IntervalsClient
from backend.sync.garmin_intervals_mirror import (
    BACKFILL_KEY,
    CAPABILITY_SOURCE,
    INTERVALS,
    KIND,
    PENDING_KEY,
    PERSONAL_CAPABILITY_SOURCE,
    REGISTRY_KEY,
    SDK_KEY,
    GarminIntervalsMirror,
    keep_registry_after_restore,
    registry_before_restore,
    summarize_garmin_mirror,
)

TODAY = "2026-12-22"
SECRET = "fake-provider-text-77"


def rate_limited() -> AppError:
    return AppError(429, SECRET, reason="rate_limited")


class FakeSyncState:
    """Garmin's rate-limit and capability pauses, as GarminSyncStateService."""

    def __init__(self) -> None:
        self.limited_at: datetime | None = None
        self.limited_until: datetime | None = None
        self.allowed = True
        self.failures: list[tuple[str, BaseException]] = []
        self.successes: list[str] = []
        # Each source's streak of failures in a row, as the ladder counts it,
        # and the step each failure reached.
        self.streaks: dict[str, int] = {}
        self.steps: list[tuple[str, int]] = []

    def last_rate_limit(self) -> datetime | None:
        return self.limited_at

    def rate_limit_until(self) -> datetime | None:
        return self.limited_until

    def capability_allowed(self, source: str) -> bool:
        return self.allowed

    def record_capability_failure(self, source: str, error: BaseException) -> None:
        self.failures.append((source, error))
        self.streaks[source] = self.streaks.get(source, 0) + 1
        self.steps.append((source, self.streaks[source]))

    def record_capability_success(self, source: str) -> None:
        self.successes.append(source)
        self.streaks.pop(source, None)


class FakePersonal:
    """The Personal API reads of the mirror, by Garmin's field names."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.fail_hrv = False
        self.fail_maxmet: Exception | None = None
        self.limit_sleep = False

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
        if self.limit_sleep:
            raise rate_limited()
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
        if self.fail_maxmet is not None:
            raise self.fail_maxmet
        return [{"cycling": {"calendarDate": TODAY, "vo2MaxPreciseValue": 58.34}}]


class FakeSdk:
    def __init__(self) -> None:
        self.readiness_calls = 0
        self.race_calls = 0
        self.limited = False

    def get_morning_training_readiness(self, day: str) -> dict[str, Any]:
        self.readiness_calls += 1
        if self.limited:
            raise rate_limited()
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
        self.race_calls += 1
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
        # How a create answers beside the item (#5136): Intervals.icu's own
        # defaults, and the keys it may leave out.
        self.answer_extra: dict[str, Any] = {}
        self.answer_without: set[str] = set()
        self.athlete: Any = {"id": "i1", "name": "Athlete", "timezone": "UTC"}

    def __call__(self, method: str, url: str, body: Any = None, *_a: Any, **_k: Any):
        if method == "GET" and not url.endswith("/custom-item"):
            # The athlete record (#5146), or its failure (#5149).
            if isinstance(self.athlete, Exception):
                raise self.athlete
            return self.athlete
        if method == "GET":
            return list(self.items)
        if method == "POST":
            self.posts.append(body)
            item = {**body, "id": 100 + len(self.posts), "athlete_id": "i1"}
            self.items.append(item)
            answer = {**item, **self.answer_extra}
            return {k: v for k, v in answer.items() if k not in self.answer_without}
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
        self.state = FakeSyncState()
        self.sdk = FakeSdk()
        self.sessions = 0
        # SDK calls share the Personal key's pacer; the test does not wait.
        self.pacer = Mock()
        pacing = patch.object(garmin_intervals_fields, "PERSONAL_PACER", self.pacer)
        pacing.start()
        self.addCleanup(pacing.stop)
        self.mirror = GarminIntervalsMirror(
            lambda: self.manager,
            lambda: self.client,
            lambda: self.configured,
            lambda: self.personal,
            self.session,
            lambda: self.sdk_ready,
            self.state,
            lambda: self.now,
        )

    @contextmanager
    def session(self):
        self.sessions += 1
        if self.sdk_fails:
            raise AppError(409, SECRET, reason="garmin_sdk_required")
        yield self.sdk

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

    def test_the_sdk_core_runs_once_a_local_day_from_the_morning_hour(self):
        # Review #5132: no SDK login per refresh; its values are kept for the day.
        self.now = datetime(2026, 12, 22, 7, 0, tzinfo=UTC)
        self.mirror.mirror()
        self.assertEqual(0, self.sessions)
        self.assertNotIn("GarminTrainingReadiness", self.written())
        # Before the hour the backfill waits for the SDK days (#5142).
        self.assertIsNone(self.kv(BACKFILL_KEY))
        self.now = datetime(2026, 12, 22, 9, 30, tzinfo=UTC)
        self.intervals.puts.clear()
        self.mirror.mirror()
        self.mirror.mirror()
        self.assertEqual(1, self.sessions)
        self.assertEqual(TODAY, self.kv(BACKFILL_KEY))
        self.assertEqual(71, self.written("2026-12-09")["GarminTrainingReadiness"])
        self.assertEqual(71, self.written()["GarminTrainingReadiness"])
        self.assertEqual(1, len([d for d, _ in self.intervals.puts if d == TODAY]))
        self.assertEqual(1, self.state.successes.count(CAPABILITY_SOURCE))
        self.now = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
        self.mirror.mirror()
        self.assertEqual(2, self.sessions)

    def test_a_backfill_after_the_days_window_reads_the_sdk_days_it_lacks(self):
        # #5142, the 3.0.41 live state: the day's SDK core already ran for the
        # 3-day window when an adoption reopened the backfill. The backfill
        # reads only the 11 days it lacks, writes them, and a backfill reopened
        # again sends nothing for its unchanged days.
        self.now = datetime(2026, 12, 22, 9, 30, tzinfo=UTC)
        with self.manager.unit_of_work() as db:
            self.mirror._key_values.set(db, BACKFILL_KEY, TODAY)
        self.mirror.mirror()
        self.assertEqual((1, 3), (self.sessions, self.sdk.readiness_calls))

        def reopen() -> None:
            with self.manager.unit_of_work() as db:
                self.mirror._key_values.delete(db, BACKFILL_KEY)

        reopen()
        self.intervals.puts.clear()
        self.mirror.mirror()
        self.assertEqual((2, 14), (self.sessions, self.sdk.readiness_calls))
        self.assertEqual(71, self.written("2026-12-09")["GarminTrainingReadiness"])
        self.assertEqual(TODAY, self.kv(BACKFILL_KEY))
        self.assertEqual(14, len(json.loads(self.kv(SDK_KEY))["read"]))
        reopen()
        self.intervals.puts.clear()
        self.mirror.mirror()
        self.assertEqual((2, 14), (self.sessions, self.sdk.readiness_calls))
        self.assertEqual([], self.intervals.puts)
        # The same-day read asks no race, LT or FTP: today is not among its days.
        self.assertEqual(1, self.sdk.race_calls)

    def test_a_closed_backfill_from_before_reopens_once_for_its_sdk_days(self):
        # #5142, 3.0.41 after a full refresh: the backfill closed while the SDK
        # cache (no read days) held only the 3-day window. It reopens once,
        # reads only the 11 days it lacks, and never again.
        self.now = datetime(2026, 12, 22, 9, 30, tzinfo=UTC)
        kept = {
            day: {"GarminTrainingReadiness": 70}
            for day in ("2026-12-20", "2026-12-21", TODAY)
        }
        with self.manager.unit_of_work() as db:
            self.mirror._key_values.set(
                db, SDK_KEY, json.dumps({"day": TODAY, "values": kept})
            )
            self.mirror._key_values.set(db, BACKFILL_KEY, TODAY)
        self.mirror.mirror()
        self.assertEqual((1, 11), (self.sessions, self.sdk.readiness_calls))
        self.assertEqual(0, self.sdk.race_calls)
        self.assertEqual(70, self.written()["GarminTrainingReadiness"])
        self.assertEqual(71, self.written("2026-12-09")["GarminTrainingReadiness"])
        self.assertEqual(TODAY, self.kv(BACKFILL_KEY))
        self.intervals.puts.clear()
        self.mirror.mirror()
        self.assertEqual((1, 11), (self.sessions, self.sdk.readiness_calls))
        self.assertEqual([], self.intervals.puts)
        # Without a usable SDK the reopened backfill closes and stays closed.
        self.setUp()
        self.sdk_ready = False
        with self.manager.unit_of_work() as db:
            self.mirror._key_values.set(
                db, SDK_KEY, json.dumps({"day": TODAY, "values": kept})
            )
            self.mirror._key_values.set(db, BACKFILL_KEY, TODAY)
        self.mirror.mirror()
        self.assertEqual(14, len(self.intervals.puts))
        self.intervals.puts.clear()
        self.personal.calls.clear()
        self.mirror.mirror()
        self.assertEqual(3, sum(c.startswith("sleep:") for c in self.personal.calls))
        self.assertEqual([], self.intervals.puts)

    def test_a_failed_sdk_read_is_not_retried_the_same_day(self):
        # #5142: a session error at 09:30 opens no second session that day.
        self.now = datetime(2026, 12, 22, 9, 30, tzinfo=UTC)
        self.sdk_fails = True
        with self.assertLogs("intervals_coach", "WARNING"):
            self.mirror.mirror()
        # The backfill closes: a failed read does not hold it.
        self.assertEqual(TODAY, self.kv(BACKFILL_KEY))
        self.now = datetime(2026, 12, 22, 10, 30, tzinfo=UTC)
        self.mirror.mirror()
        self.assertEqual(1, self.sessions)
        self.now = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
        with self.assertLogs("intervals_coach", "WARNING"):
            self.mirror.mirror()
        self.assertEqual(2, self.sessions)

    def test_the_sdk_core_waits_out_its_pauses_and_without_tokens(self):
        # The SDK core's own pauses: the Personal API values still go out.
        for pause in ("recent_rate_limit", "capability", "no_tokens"):
            with self.subTest(pause=pause):
                self.setUp()
                if pause == "recent_rate_limit":
                    self.state.limited_at = self.now - timedelta(minutes=5)
                self.state.allowed = pause != "capability"
                self.sdk_ready = pause != "no_tokens"
                self.mirror.mirror()
                self.assertEqual(0, self.sessions)
                self.assertEqual(47, self.written()["GarminSleepHR"])
                self.assertEqual({}, self.read(summarize_garmin_mirror)["failed"])

    def test_garmins_account_wide_pause_holds_every_read(self):
        # Review #5132: no Personal API or SDK call while the pause holds; the
        # day's kept SDK values are still written; the backfill stays open.
        self.mirror.mirror()
        with self.manager.unit_of_work() as db:
            db.execute("DELETE FROM kv WHERE key = ?", (BACKFILL_KEY,))
            db.execute("DELETE FROM remote_links")
        self.intervals.puts.clear()
        self.personal.calls.clear()
        sessions = self.sessions
        self.state.limited_until = self.now + timedelta(hours=1)
        self.mirror.mirror()
        self.assertEqual([], self.personal.calls)
        self.assertEqual(sessions, self.sessions)
        self.assertEqual(71, self.written()["GarminTrainingReadiness"])
        self.assertNotIn("GarminSleepHR", self.written())
        self.assertIsNone(self.kv(BACKFILL_KEY))

    def test_a_rate_limit_stops_the_reads_at_once(self):
        # The SDK: the first 429 ends the core and counts toward the pause.
        self.sdk.limited = True
        with self.assertLogs("intervals_coach", "WARNING"):
            self.mirror.mirror()
        self.assertEqual(1, self.sdk.readiness_calls)
        self.assertEqual(1, self.pacer.wait.call_count)
        self.assertEqual([CAPABILITY_SOURCE], [s for s, _ in self.state.failures])
        self.assertEqual(47, self.written()["GarminSleepHR"])
        # The Personal API: a 429 ends its reads and the SDK core is not opened.
        self.setUp()
        self.personal.limit_sleep = True
        with self.assertLogs("intervals_coach", "WARNING"):
            self.mirror.mirror()
        self.assertEqual(1, sum(c.startswith("sleep:") for c in self.personal.calls))
        self.assertFalse(any(c.startswith("hrv:") for c in self.personal.calls))
        self.assertEqual(0, self.sessions)
        self.assertIsNone(self.kv(BACKFILL_KEY))
        # The Personal API's rate limit starts its own capability ladder.
        self.assertEqual(
            [PERSONAL_CAPABILITY_SOURCE], [s for s, _ in self.state.failures]
        )

    def test_personal_rate_limits_apart_never_climb_the_ladder(self):
        # Review #5132: a Personal API read that ends clears its own streak, so a
        # 429, a good run and a 429 both stay on the first ladder step.
        self.sdk_ready = False
        for limited in (True, False, True):
            self.personal.limit_sleep = limited
            self.now += timedelta(hours=1)
            with self.assertLogs("intervals_coach", "WARNING") as logs:
                self.mirror.mirror()
                logging.getLogger("intervals_coach").warning("marker")
            self.assertNotIn(SECRET, "\n".join(logs.output))
        self.assertEqual(
            [(PERSONAL_CAPABILITY_SOURCE, 1), (PERSONAL_CAPABILITY_SOURCE, 1)],
            self.state.steps,
        )
        self.assertNotIn(CAPABILITY_SOURCE, self.state.successes)

    def test_the_backfill_repeats_until_every_family_and_field_succeeded(self):
        self.personal.fail_hrv = True
        with self.assertLogs("intervals_coach", "WARNING"):
            self.mirror.mirror()
        self.assertIsNone(self.kv(BACKFILL_KEY))
        self.personal.fail_hrv = False
        self.personal.calls.clear()
        self.mirror.mirror()
        self.assertIn("hrv:2026-12-09:2026-12-22", self.personal.calls)
        self.assertEqual(TODAY, self.kv(BACKFILL_KEY))
        # A family Garmin does not serve (HTTP 404) counts as read.
        self.setUp()
        self.personal.fail_maxmet = AppError(
            502, SECRET, reason="upstream_not_found", upstream_status=404
        )
        with self.assertLogs("intervals_coach", "WARNING"):
            self.mirror.mirror()
        self.assertEqual(TODAY, self.kv(BACKFILL_KEY))

    def test_a_retry_tick_keeps_the_collision_list(self):
        self.intervals.items.append(
            {
                "id": 7,
                "type": "INPUT_FIELD",
                "visibility": "PRIVATE",
                "content": {"code": "GarminSleepHR", "type": "numeric"},
            }
        )
        self.intervals.fail_put = AppError(503, SECRET, reason="upstream_unavailable")
        with self.assertLogs("intervals_coach", "WARNING"):
            self.mirror.mirror()
        self.intervals.fail_put = None
        self.mirror.retry_pending()
        self.assertEqual(1, self.read(summarize_garmin_mirror)["field_collisions"])

    def test_pending_days_are_bounded_newest_first_and_rejections_dropped(self):
        self.intervals.fail_put = AppError(503, SECRET, reason="upstream_unavailable")
        with self.assertLogs("intervals_coach", "WARNING"):
            self.mirror.mirror()
        # A permanent rejection drops the day and the tick goes on to the next.
        self.intervals.fail_put = AppError(502, SECRET, reason="upstream_rejected")
        with self.assertLogs("intervals_coach", "WARNING"):
            self.assertEqual(5, self.mirror.retry_pending())
        report = self.read(summarize_garmin_mirror)
        self.assertEqual(5, report["days_dropped"])
        self.assertEqual(9, report["pending_days"])
        dropped = {"2026-12-22", "2026-12-21", "2026-12-20", "2026-12-19", "2026-12-18"}
        self.assertFalse(dropped & set(json.loads(self.kv(PENDING_KEY))))
        # Days older than the bound are dropped without a request.
        self.intervals.fail_put = None
        self.now = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
        self.mirror.retry_pending()
        self.assertEqual([], self.intervals.puts)
        report = self.read(summarize_garmin_mirror)
        self.assertEqual(0, report["pending_days"])
        self.assertEqual(14, report["days_dropped"])

    def test_a_registered_field_deleted_in_intervals_is_created_again(self):
        self.mirror.mirror()
        old = next(
            i for i in self.intervals.items if i["content"]["code"] == "GarminSleepHR"
        )
        self.intervals.items.remove(old)
        self.intervals.posts.clear()
        self.intervals.puts.clear()
        self.personal.get_daily_sleep = Mock(return_value={"avgHeartRate": 50})
        self.mirror.mirror()
        self.assertEqual(
            ["GarminSleepHR"], [p["content"]["code"] for p in self.intervals.posts]
        )
        self.assertEqual("PRIVATE", self.intervals.posts[0]["visibility"])
        registry = json.loads(self.kv(REGISTRY_KEY))
        self.assertNotEqual(old["id"], registry["GarminSleepHR"]["id"])
        self.assertEqual(50, self.written()["GarminSleepHR"])
        report = self.read(summarize_garmin_mirror)
        self.assertEqual(
            (0, 0), (report["field_mismatches"], report["field_collisions"])
        )

    def test_a_field_created_again_is_refilled_on_unchanged_days(self):
        # Review #5132: the fingerprint holds the field ids, so the new field
        # gets the values the old one held, though no value changed.
        self.mirror.mirror()
        self.intervals.items = [
            i for i in self.intervals.items if i["content"]["code"] != "GarminSleepHR"
        ]
        self.intervals.puts.clear()
        self.now = datetime(2026, 12, 22, 18, 0, tzinfo=UTC)
        self.mirror.mirror()
        self.assertEqual(3, len(self.intervals.puts))
        self.assertEqual(47, self.written()["GarminSleepHR"])
        # The new field reopens the backfill (#5136): its older 11 days follow.
        self.intervals.puts.clear()
        self.mirror.mirror()
        self.assertEqual(11, len(self.intervals.puts))
        self.assertEqual(47, self.written("2026-12-09")["GarminSleepHR"])
        self.intervals.puts.clear()
        self.mirror.mirror()
        self.assertEqual([], self.intervals.puts)

    def test_a_restore_keeps_the_live_field_registry(self):
        self.mirror.mirror()
        live = registry_before_restore(self.manager)
        self.assertIn("GarminSleepHR", live)
        # The restored backup predates the fields.
        with self.manager.unit_of_work() as db:
            db.execute("DELETE FROM kv WHERE key = ?", (REGISTRY_KEY,))
        keep_registry_after_restore(self.manager, live, lambda: TODAY)
        self.intervals.posts.clear()
        self.intervals.puts.clear()
        self.now = datetime(2026, 12, 22, 18, 0, tzinfo=UTC)
        self.mirror.mirror()
        self.assertEqual([], self.intervals.posts)
        self.assertEqual(0, self.read(summarize_garmin_mirror)["field_collisions"])
        # Each kept entry is checked again: a field turned to text is skipped.
        for item in self.intervals.items:
            if item["content"]["code"] == "GarminSleepHR":
                item["content"] = {**item["content"], "type": "text"}
        self.personal.get_daily_sleep = Mock(return_value={"avgHeartRate": 50})
        self.mirror.mirror()
        self.assertEqual(1, self.read(summarize_garmin_mirror)["field_mismatches"])

    def test_a_create_answer_in_intervals_own_shape_is_registered(self):
        # #5136: the live answer of 3.0.37 (``from_id`` 0, an empty
        # ``from_athlete``, no visibility) is Pacecraft's own new field.
        self.intervals.answer_extra = {"from_id": 0, "from_athlete": {}}
        self.intervals.answer_without = {"visibility"}
        self.mirror.mirror()
        report = self.read(summarize_garmin_mirror)
        self.assertEqual(
            (30, 30, {}),
            (report["fields_registered"], report["fields_created"], report["failed"]),
        )
        self.assertEqual(47, self.written()["GarminSleepHR"])
        # A copied answer is refused under the name of its failed check.
        self.setUp()
        self.intervals.answer_extra = {"from_id": 9}
        with self.assertLogs("intervals_coach", "WARNING"):
            self.mirror.mirror()
        self.assertEqual(
            {"create:not_own_from_id": 30}, self.read(summarize_garmin_mirror)["failed"]
        )
        self.assertEqual([], self.intervals.puts)

    def test_lost_creates_are_adopted_and_nothing_else(self):
        # #5136: the items whose create answer was refused stay in Intervals.icu
        # (listed with ``from_id`` 0 and an empty ``from_athlete``); they are
        # adopted, not created twice.
        def orphan(field: Any, number: int, **changes: Any) -> dict[str, Any]:
            return {
                "id": 1381689 + number,
                "athlete_id": "i1",
                "type": "INPUT_FIELD",
                "visibility": "PRIVATE",
                "name": field.name,
                "description": field.description,
                "content": {"code": field.code, "type": field.value_type},
                "from_id": 0,
                "from_athlete": {},
                **changes,
            }

        self.intervals.items = [orphan(f, n) for n, f in enumerate(FIELDS)]
        self.mirror.mirror()
        report = self.read(summarize_garmin_mirror)
        self.assertEqual([], self.intervals.posts)
        self.assertEqual((30, 0), (report["fields_adopted"], report["fields_created"]))
        self.assertEqual(
            (0, 0), (report["field_collisions"], report["field_mismatches"])
        )
        self.assertEqual(47, self.written()["GarminSleepHR"])
        registry = json.loads(self.kv(REGISTRY_KEY))
        sleep_hr = next(n for n, f in enumerate(FIELDS) if f.code == "GarminSleepHR")
        self.assertEqual(1381689 + sleep_hr, registry["GarminSleepHR"]["id"])
        # Anything that is not Pacecraft's own lost create stays a collision.
        field = FIELDS[sleep_hr]
        for refused, reason in (
            ([orphan(field, 0, from_id=4711)], "not_own_from_id"),  # copied
            ([orphan(field, 0, visibility="PUBLIC")], "not_own_visibility"),
            ([orphan(field, 0, description="My own sleeping HR")], "description"),
            ([orphan(field, 0, athlete_id="i999")], "not_own_athlete"),
            ([orphan(field, 0, from_athlete={"id": "i999"})], "not_own_from_athlete"),
            ([orphan(field, 0), orphan(field, 1)], "duplicate"),  # held twice
            ([orphan(field, 0, type="ACTIVITY_FIELD")], "not_own_type"),
            (
                [orphan(field, 0, content={"code": field.code, "type": "text"})],
                "not_own_content_type",
            ),
            # Only a create answer may leave the visibility out, never a listed item.
            (
                [{k: v for k, v in orphan(field, 0).items() if k != "visibility"}],
                "not_own_visibility",
            ),
        ):
            with self.subTest(refused=refused[0].get("description")):
                self.setUp()
                self.intervals.items = refused
                self.mirror.mirror()
                report = self.read(summarize_garmin_mirror)
                self.assertEqual(
                    (0, 1), (report["fields_adopted"], report["field_collisions"])
                )
                # The refusal is visible by its fixed reason, counts only.
                self.assertEqual(
                    {f"collision:{reason}": 1}, report["collisions_by_reason"]
                )
                self.assertNotIn("GarminSleepHR", json.loads(self.kv(REGISTRY_KEY)))
                self.assertNotIn("GarminSleepHR", self.written())
                self.assertNotIn(
                    "GarminSleepHR",
                    [p["content"]["code"] for p in self.intervals.posts],
                )

    def test_items_naming_the_own_athlete_as_source_are_adopted(self):
        # #5146, the 3.0.38 live shape: the athlete is configured as "0" and
        # Intervals.icu lists each own item with ``from_athlete`` naming its
        # owner; the id read from the athlete record makes them own.
        self.client.config.intervals_athlete_id = "0"

        def listed(field: Any, number: int, source: Any) -> dict[str, Any]:
            return {
                "id": 1381689 + number,
                "athlete_id": "i1",
                "type": "INPUT_FIELD",
                "visibility": "PRIVATE",
                "name": field.name,
                "description": field.description,
                "content": {"code": field.code, "type": field.value_type},
                "from_id": 0,
                "from_athlete": source,
            }

        # #5151, the 3.0.39 live shape: an id-less record with filled values
        # that name no one but the own athlete (the keys are inferred).
        for source in (
            {"id": "i1", "name": "Athlete"},
            {"id": None, "name": "Athlete", "timezone": "Europe/Berlin"},
            {"sex": "M", "country": "DE", "bio": ""},
            # A blank name and a default avatar name no one (#5151).
            {"id": None, "name": " ", "profile_medium": "https://x/a.png"},
        ):
            with self.subTest(source=source):
                self.setUp()
                self.client.config.intervals_athlete_id = "0"
                self.intervals.items = [
                    listed(f, n, source) for n, f in enumerate(FIELDS)
                ]
                self.mirror.mirror()
                report = self.read(summarize_garmin_mirror)
                self.assertEqual([], self.intervals.posts)
                self.assertEqual(
                    (30, 0), (report["fields_adopted"], report["field_collisions"])
                )
                self.assertEqual(47, self.written()["GarminSleepHR"])
        # Another athlete as source, the configured id spelled otherwise than
        # Intervals.icu's own, a foreign name or a key outside the published
        # schema stays refused; only the classes of its filled keys are kept.
        for source, reason, keys in (
            ({"id": "i2"}, "from_athlete", {"id_differs": 1}),
            ({"id": "1"}, "from_athlete", {"id_differs": 1}),
            ({"id": None, "name": "Other"}, "from_athlete_no_id", {"name_differs": 1}),
            (
                {"email": "a@example.org", "timezone": "UTC"},
                "from_athlete_no_id",
                {"email_own_empty": 1, "timezone": 1},
            ),
            ({"unpublished": "x"}, "from_athlete_no_id", {"other_text": 1}),
        ):
            with self.subTest(source=source):
                self.setUp()
                self.client.config.intervals_athlete_id = "0"
                self.intervals.items = [listed(FIELDS[0], 0, source)]
                self.mirror.mirror()
                report = self.read(summarize_garmin_mirror)
                self.assertEqual(
                    {f"collision:not_own_{reason}": 1}, report["collisions_by_reason"]
                )
                self.assertEqual(keys, report["collision_source_keys"])
                self.assertNotIn(FIELDS[0].code, self.written())
                self.assertNotIn(
                    FIELDS[0].code, [p["content"]["code"] for p in self.intervals.posts]
                )
        # A copied item stays refused whatever its source record holds.
        self.setUp()
        self.intervals.items = [
            {**listed(FIELDS[0], 0, {"timezone": "UTC"}), "from_id": 4711}
        ]
        self.mirror.mirror()
        self.assertEqual(
            {"collision:not_own_from_id": 1},
            self.read(summarize_garmin_mirror)["collisions_by_reason"],
        )

    def test_an_unusable_athlete_record_stops_the_run(self):
        # #5149: without the own athlete's id the run fails closed: no create,
        # no adoption, no write, counted by its error class.
        orphans = [
            {
                "id": 1381689 + n,
                "athlete_id": "i1",
                "type": "INPUT_FIELD",
                "visibility": "PRIVATE",
                "name": f.name,
                "description": f.description,
                "content": {"code": f.code, "type": f.value_type},
                "from_id": 0,
                "from_athlete": {},
            }
            for n, f in enumerate(FIELDS)
        ]
        for athlete, error_class in (
            ({"id": "0"}, "run:athlete_id_unusable"),
            (AppError(503, SECRET), "run:request_failed"),
        ):
            for items in (orphans, []):
                with self.subTest(error_class=error_class, listed=len(items)):
                    self.setUp()
                    self.intervals.athlete = athlete
                    self.intervals.items = list(items)
                    with self.assertLogs("intervals_coach", "WARNING"):
                        self.mirror.mirror()
                    report = self.read(summarize_garmin_mirror)
                    self.assertEqual(
                        ([], []), (self.intervals.posts, self.intervals.puts)
                    )
                    self.assertEqual(0, report["fields_registered"])
                    self.assertEqual({error_class: 1}, report["failed"])
        # With a populated registry a failed athlete read writes nothing and
        # leaves the registry as it was.
        self.setUp()
        self.intervals.items = list(orphans)
        self.mirror.mirror()
        registry = self.kv(REGISTRY_KEY)
        self.assertEqual(30, len(json.loads(registry)))
        sent = (len(self.intervals.posts), len(self.intervals.puts))
        self.now = datetime(2026, 12, 23, 9, 0, tzinfo=UTC)
        self.client = IntervalsClient(self.client.config, request=self.intervals)
        self.intervals.athlete = AppError(503, SECRET)
        with self.assertLogs("intervals_coach", "WARNING"):
            self.mirror.mirror()
        self.assertEqual(sent, (len(self.intervals.posts), len(self.intervals.puts)))
        self.assertEqual(registry, self.kv(REGISTRY_KEY))

    def test_a_refused_create_is_adopted_by_the_next_run(self):
        # #5136 replayed: 3.0.37 refused each create answer although Intervals.icu
        # kept the item; the next run adopts the listed item and posts nothing.
        self.intervals.answer_extra = {"from_id": 7}
        with self.assertLogs("intervals_coach", "WARNING"):
            self.mirror.mirror()
        self.assertEqual(30, len(self.intervals.posts))
        self.assertEqual([], self.intervals.puts)
        self.intervals.answer_extra = {}
        self.now = datetime(2026, 12, 22, 18, 0, tzinfo=UTC)
        self.mirror.mirror()
        report = self.read(summarize_garmin_mirror)
        self.assertEqual(30, len(self.intervals.posts))
        self.assertEqual(
            (30, 0), (report["fields_adopted"], report["field_collisions"])
        )
        self.assertEqual(47, self.written()["GarminSleepHR"])

    def test_an_adopted_field_reopens_the_backfill(self):
        # #5136: under 3.0.37 the backfill mark may be set with nothing written;
        # an adopted (or created) field reopens it, so its 14 days are filled.
        self.mirror.mirror()
        registry = json.loads(self.kv(REGISTRY_KEY))
        with self.manager.unit_of_work() as db:
            db.execute("DELETE FROM kv WHERE key = ?", (REGISTRY_KEY,))
            db.execute("DELETE FROM remote_links")
        for item in self.intervals.items:
            item["from_id"] = 0
        self.assertIsNotNone(self.kv(BACKFILL_KEY))
        self.intervals.puts.clear()
        self.personal.calls.clear()
        self.now = datetime(2026, 12, 22, 18, 0, tzinfo=UTC)
        self.mirror.mirror()  # adopts every field within the 3-day window
        self.assertEqual(3, len(self.intervals.puts))
        self.assertIsNone(self.kv(BACKFILL_KEY))
        self.assertEqual(registry, json.loads(self.kv(REGISTRY_KEY)))
        self.personal.calls.clear()
        self.intervals.puts.clear()
        self.mirror.mirror()  # the full span, the 3 days already sent stay unsent
        self.assertIn("hrv:2026-12-09:2026-12-22", self.personal.calls)
        self.assertEqual(11, len(self.intervals.puts))
        self.assertNotIn(TODAY, [day for day, _ in self.intervals.puts])
        self.assertEqual(TODAY, self.kv(BACKFILL_KEY))


if __name__ == "__main__":
    unittest.main()
