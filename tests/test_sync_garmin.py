from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from support import temp_database

from backend.config import Config
from backend.db import garmin_store
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError
from backend.observability import Redactor
from backend.providers import garmin as garmin_provider
from backend.providers.garmin_capability import (
    WELLNESS_BACKFILL_PREFIX,
    GarminRateLimitSkipped,
    RateLimitGate,
)
from backend.providers.garmin_wellness_history import (
    WellnessSourcePaused,
    collect_wellness_history,
)
from backend.providers.http import ProviderHTTPError
from backend.sync.daily import DailySyncMarkerService
from backend.sync.garmin import (
    GARMIN_CAPABILITY_FAILURE_LIMIT,
    GarminFixtureLoader,
    GarminSyncStateService,
    _daily_metrics_retry_due,
    _keep_daily_state,
    collection_complete,
    merge_sources,
    normalize_fixture_sleep_dates,
)
from backend.sync.garmin_service import _wellness_hooks
from backend.sync.garmin_snapshot_writer import GarminSnapshotWriter
from backend.sync.refresh import ProviderRefreshTracker, retry_at, sync_job_error_class
from backend.sync.state import SyncStateRepository

TODAY = date(2026, 9, 20)
UTC_NOW = "2026-09-20T10:30:00+00:00"
EARLIEST_DATE = date(2000, 1, 1)
ALL_SYNC_DAYS = -1
BASE_CONFIG = Config(
    port=8090,
    openai_api_key="",
    openai_base_url="https://api.openai.com/v1",
    openai_model="gpt-6-luna",
    intervals_api_key="",
    intervals_athlete_id="0",
    garmin_email="",
    garmin_password="",
    garmin_tokenstore="",
    garmin_fixture_path="",
    calendar_ical_url="",
    app_password="",
    secure_cookies=False,
    data_retention_days=-1,
)


def _loader(root: Path, fixture_path: str = "") -> GarminFixtureLoader:
    return GarminFixtureLoader(
        replace(BASE_CONFIG, garmin_fixture_path=fixture_path),
        root,
        lambda: datetime(2026, 9, 20, 12, tzinfo=UTC),
        lambda: UTC_NOW,
        EARLIEST_DATE,
        ALL_SYNC_DAYS,
    )


def _write_fixture(root: Path, path: Path, value: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


_DAY_ANSWERS = {
    "get_activities_by_date": [],
    "get_sleep_daily": [],
    "get_hrv_data_range": [],
    "get_user_summary": {},
    "get_heart_rates": {},
    "get_training_status": {},
    "get_daily_training_status": {},
    "get_training_four_week_load_balance": {},
    "get_training_readiness": {},
    "get_race_predictions": {},
    "get_personal_record": {},
    "get_max_metrics_range": {},
    "get_heart_rate_zones": {},
    "get_cycling_ftp": {},
    "get_weigh_ins": {},
    "get_sync_timestamp": "2026-09-20T10:00:00",
}


class _DayClient:
    """Answers the daily reads with empty values; the read named ``failing`` answers 429."""

    def __init__(self, failing=None):
        self.failing = failing
        self.calls = []

    def __getattr__(self, name):
        if name not in _DAY_ANSWERS:
            raise AttributeError(name)

        def read(*_args, **_kwargs):
            self.calls.append(name)
            if name == self.failing:
                raise AppError(429, "synthetic", reason="rate_limited")
            return _DAY_ANSWERS[name]

        return read


class GarminFixtureLoaderTests(unittest.TestCase):
    def test_relative_absolute_and_unconfigured_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            relative = _loader(root, "fixtures/garmin.json")
            absolute_path = root / "absolute.json"
            absolute = _loader(root, str(absolute_path))

            self.assertEqual(relative.path(), root / "fixtures/garmin.json")
            self.assertEqual(absolute.path(), absolute_path)
            self.assertIsNone(_loader(root).path())

    def test_unconfigured_missing_malformed_and_non_object_fixtures(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(AppError) as unconfigured:
                _loader(root).load(2)
            self.assertEqual(unconfigured.exception.status, 503)
            self.assertEqual(
                unconfigured.exception.message,
                "GARMIN_FIXTURE_PATH ist nicht konfiguriert.",
            )

            missing = _loader(root, "missing.json")
            with self.assertRaises(AppError) as not_found:
                missing.load(2)
            self.assertEqual(not_found.exception.status, 503)
            self.assertEqual(
                not_found.exception.message,
                f"Garmin-Testdatei nicht gefunden: {root / 'missing.json'}",
            )

            malformed_path = root / "malformed.json"
            malformed_path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(AppError) as malformed:
                _loader(root, "malformed.json").load(2)
            self.assertEqual(malformed.exception.status, 503)
            self.assertTrue(
                malformed.exception.message.startswith(
                    "Garmin-Testdatei konnte nicht gelesen werden: "
                )
            )

            _write_fixture(root, root / "array.json", [1, 2])
            with self.assertRaises(AppError) as non_object:
                _loader(root, "array.json").load(2)
            self.assertEqual(non_object.exception.status, 503)
            self.assertEqual(
                non_object.exception.message,
                "Die Garmin-Testdatei muss ein JSON-Objekt enthalten.",
            )

    def test_broken_fixture_failures_are_non_retryable_configuration_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "malformed.json").write_text("{not json", encoding="utf-8")
            (root / "undecodable.json").write_bytes(b"\xff\xfe\x00")
            _write_fixture(root, root / "array.json", [1, 2])
            cases = {
                "missing": "missing.json",
                "malformed": "malformed.json",
                "undecodable": "undecodable.json",
                "non_object": "array.json",
            }
            for label, name in cases.items():
                with self.subTest(label):
                    with self.assertRaises(AppError) as raised:
                        _loader(root, name).load(2)
                    error = raised.exception
                    self.assertEqual(error.status, 503)
                    self.assertEqual(error.reason, "not_configured")
                    code = ProviderRefreshTracker.error_code(error)
                    self.assertEqual(code, "invalid_configuration")
                    self.assertEqual(
                        sync_job_error_class(error), "invalid_configuration"
                    )
                    self.assertIsNone(
                        retry_at(
                            [],
                            current_error_code=code,
                            now=datetime(2026, 9, 20, 12, tzinfo=UTC),
                            base_seconds=60,
                            max_seconds=3600,
                        )
                    )

    def test_load_defaults_ranges_existing_values_and_source_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = {
                "sleep": [{"calendarDate": "2026-09-18", "sleepScore": 80}],
                "source": "original",
                "synced_at": "old",
            }
            _write_fixture(root, root / "garmin.json", fixture)
            loader = _loader(root, "garmin.json")

            with patch("backend.sync.garmin.json.loads", return_value=fixture):
                copied = loader.load(2)
            self.assertEqual(fixture["source"], "original")
            self.assertEqual(fixture["synced_at"], "old")
            self.assertEqual(fixture["sleep"][0]["calendarDate"], "2026-09-18")
            copied["source"] = "changed"
            self.assertEqual(fixture["source"], "original")

            all_days = loader.load(ALL_SYNC_DAYS)
            self.assertEqual(all_days["start"], EARLIEST_DATE.isoformat())
            self.assertEqual(all_days["end"], TODAY.isoformat())
            self.assertEqual(all_days["synced_at"], UTC_NOW)
            self.assertEqual(all_days["errors"], [])
            self.assertEqual(all_days["source"], "fixture")
            self.assertEqual(all_days["sleep"][0]["calendarDate"], TODAY.isoformat())

            one_day = loader.load(0)
            self.assertEqual(one_day["start"], TODAY.isoformat())
            ninety_days = loader.load(91)
            self.assertEqual(ninety_days["start"], date(2026, 6, 23).isoformat())
            thirty_days = loader.load(30)
            self.assertEqual(thirty_days["start"], date(2026, 8, 22).isoformat())

            preserved_fixture = {
                "start": "2026-08-01",
                "end": "2026-08-31",
                "errors": [{"source": "fixture", "message": "synthetic"}],
                "source": "original",
                "synced_at": "old",
            }
            _write_fixture(root, root / "preserved.json", preserved_fixture)
            preserved = _loader(root, "preserved.json").load(2)
            self.assertEqual(preserved["start"], "2026-08-01")
            self.assertEqual(preserved["end"], "2026-08-31")
            self.assertEqual(preserved["errors"], preserved_fixture["errors"])
            self.assertEqual(preserved["source"], "fixture")
            self.assertEqual(preserved["synced_at"], UTC_NOW)
            self.assertEqual(
                json.loads((root / "preserved.json").read_text(encoding="utf-8")),
                preserved_fixture,
            )


class GarminSleepDateNormalizationTests(unittest.TestCase):
    def test_recursive_latest_date_shift_and_invalid_dates(self):
        fixture = {
            "nested": [
                {"calendarDate": "2026-09-18T00:00:00", "summaryDate": "not-a-date"},
                {"child": {"summaryDate": "2026-09-19", "calendarDate": "2026-02-30"}},
            ]
        }
        normalized = normalize_fixture_sleep_dates(fixture, TODAY)

        self.assertEqual(normalized["nested"][0]["calendarDate"], "2026-09-19")
        self.assertEqual(normalized["nested"][0]["summaryDate"], "not-a-date")
        self.assertEqual(normalized["nested"][1]["child"]["summaryDate"], "2026-09-20")
        self.assertEqual(normalized["nested"][1]["child"]["calendarDate"], "2026-02-30")
        self.assertEqual(fixture["nested"][0]["calendarDate"], "2026-09-18T00:00:00")

    def test_no_valid_dates_returns_original_value(self):
        fixture = [{"calendarDate": "invalid", "nested": [{"summaryDate": None}]}]
        self.assertIs(normalize_fixture_sleep_dates(fixture, TODAY), fixture)


class GarminMergeTests(unittest.TestCase):
    def test_a_failed_daily_source_is_retried_at_most_three_times_after_another_error(
        self,
    ):
        # #4765: a rate limit waits for its ladder step; any other error is retried
        # hourly, three times a day, then the next morning.
        today = date(2026, 9, 20)
        day = today.isoformat()
        state = {"provider_sync": {"daily_metrics_retry": ["readiness"]}}
        self.assertTrue(_daily_metrics_retry_due(state, today))
        sync = state["provider_sync"]
        sync["daily_metrics_retry_other"] = True
        self.assertTrue(_daily_metrics_retry_due(state, today))
        sync["daily_metrics_attempts"] = {"on": day, "count": 3}
        self.assertFalse(_daily_metrics_retry_due(state, today))
        # A rate-limited source has no cap, and the next day starts again.
        sync["daily_metrics_retry_other"] = False
        self.assertTrue(_daily_metrics_retry_due(state, today))
        sync["daily_metrics_retry_other"] = True
        self.assertTrue(_daily_metrics_retry_due(state, today + timedelta(days=1)))
        self.assertFalse(_daily_metrics_retry_due({}, today))

        # A same-day re-read after such an error counts as one retry.
        previous = {
            "daily_metrics_on": day,
            "daily_metrics_retry": ["readiness"],
            "daily_metrics_retry_other": True,
            "daily_metrics_attempts": {"on": day, "count": 1},
        }
        run = {"daily_metrics_on": day}
        _keep_daily_state(run, previous, today)
        self.assertEqual(run["daily_metrics_attempts"], {"on": day, "count": 2})
        morning = {"daily_metrics_on": day}
        _keep_daily_state(
            morning, {**previous, "daily_metrics_on": "2026-09-19"}, today
        )
        self.assertEqual(morning["daily_metrics_attempts"], {"on": day, "count": 1})

    def test_merge_freshness_collections_metrics_morning_and_start(self):
        previous = {
            "source_freshness": {
                "sleep": {
                    "freshness": "current",
                    "fetched_at": "old",
                    "observed_at": "2026-09-18",
                    "extra": "kept only when stale",
                },
                "hrv": {
                    "freshness": "current",
                    "fetched_at": "old",
                    "observed_at": "2026-09-17",
                    "extra": "retained",
                },
                "body_battery": {"freshness": "current", "fetched_at": "old"},
                "weight": {
                    "freshness": "current",
                    "fetched_at": "old",
                    "observed_at": "2026-09-16",
                },
            },
            "sleep": [{"id": 1, "calendarDate": "2026-09-18"}],
            "hrv": [{"id": 2, "calendarDate": "2026-09-17"}],
            "body_battery": [{"id": 3, "calendarDate": "2026-09-16"}],
            "activities": [{"activityId": 10, "startTimeLocal": "2026-09-10T10:00:00"}],
            "daily_stats": [{"calendarDate": "2026-09-15"}],
            "readiness": {"calendarDate": "2026-09-18", "score": 60},
            "cycling_ftp": {"calendarDate": "2026-09-16", "watts": 280},
            "weight": {"calendarDate": "2026-09-16", "kg": 70},
            "max_metrics": {"watts": 400},
            "morning_body_battery": {"date": "2026-09-19", "value": 72},
            "start": "2026-08-01",
        }
        payload = {
            "synced_at": UTC_NOW,
            "errors": [
                {"source": "daily_stats", "message": "synthetic"},
                {"source": "cycling_ftp", "message": "synthetic"},
            ],
            "provider_sync": {
                "pagination": {
                    "sleep": {"complete": False},
                    "activities": {"complete": True},
                    "daily_stats": {"complete": True},
                    "readiness": {"complete": True},
                    "cycling_ftp": {"complete": True},
                }
            },
            "sleep": [{"id": 2, "calendarDate": "2026-09-20"}],
            "body_battery": [],
            "activities": [{"activityId": 11, "startTimeLocal": "2026-09-19T10:00:00"}],
            "daily_stats": [{"calendarDate": "2026-09-20"}],
            "heart_rate_zones": {"calendarDate": "2026-09-20", "zones": [1, 2]},
            "readiness": {"calendarDate": "2026-09-20", "score": 80},
            "cycling_ftp": {"calendarDate": "2026-09-20", "watts": 300},
            "start": "2026-09-01",
        }

        merge_sources(payload, previous, frozenset(previous))

        self.assertEqual([item["id"] for item in payload["sleep"]], [2])
        self.assertEqual(payload["source_freshness"]["sleep"]["freshness"], "partial")
        self.assertEqual(payload["source_freshness"]["sleep"]["fetched_at"], UTC_NOW)
        self.assertEqual(
            payload["source_freshness"]["sleep"]["observed_at"], "2026-09-20"
        )
        self.assertNotIn("hrv", payload)
        self.assertEqual(payload["source_freshness"]["hrv"]["freshness"], "stale")
        self.assertEqual(payload["source_freshness"]["hrv"]["extra"], "retained")
        self.assertEqual(payload["body_battery"], [])
        self.assertEqual(
            payload["source_freshness"]["body_battery"]["freshness"], "stale"
        )
        self.assertEqual(len(payload["activities"]), 1)
        self.assertEqual(
            payload["source_freshness"]["activities"]["freshness"], "current"
        )
        self.assertEqual(payload["daily_stats"][0]["calendarDate"], "2026-09-20")
        self.assertEqual(
            payload["source_freshness"]["daily_stats"]["freshness"], "partial"
        )
        self.assertEqual(
            payload["heart_rate_zones"], {"calendarDate": "2026-09-20", "zones": [1, 2]}
        )
        self.assertEqual(
            payload["source_freshness"]["readiness"]["freshness"], "current"
        )
        self.assertEqual(payload["cycling_ftp"]["watts"], 300)
        self.assertEqual(
            payload["source_freshness"]["cycling_ftp"]["freshness"], "partial"
        )
        self.assertNotIn("weight", payload)
        self.assertEqual(payload["source_freshness"]["weight"]["freshness"], "stale")
        self.assertNotIn("max_metrics", payload)
        self.assertEqual(
            payload["source_freshness"]["max_metrics"]["freshness"], "stale"
        )
        self.assertNotIn("morning_body_battery", payload)
        self.assertEqual(payload["start"], "2026-08-01")

    def test_collection_completion_truth_table(self):
        self.assertTrue(
            collection_complete(
                {"provider_sync": {"pagination": {"sleep": {"complete": True}}}}
            )
        )
        for payload in (
            {},
            {"provider_sync": {"pagination": {}}},
            {"provider_sync": {"pagination": {"sleep": {"complete": False}}}},
            {"provider_sync": {"pagination": {"sleep": {"complete": 1}}}},
            {
                "errors": [{"source": "sleep"}],
                "provider_sync": {"pagination": {"sleep": {"complete": True}}},
            },
        ):
            with self.subTest(payload=payload):
                self.assertFalse(collection_complete(payload))


class GarminSyncStateServiceTests(unittest.TestCase):
    def setUp(self):
        self.manager = temp_database(self, "garmin-state.db", schema=True)
        self.now = datetime(2026, 9, 20, 10, 30, tzinfo=UTC)
        self.local_now = datetime(
            2026, 9, 20, 12, 30, tzinfo=timezone(timedelta(hours=2))
        )
        self.key_values = KeyValueRepository(lambda: UTC_NOW)
        self.sync_state = SyncStateRepository(
            self.manager, self.key_values, lambda: UTC_NOW
        )
        self.daily_markers = DailySyncMarkerService(
            self.manager, self.key_values, lambda: self.local_now
        )
        self.redactor = Redactor(
            lambda: replace(BASE_CONFIG, garmin_password="synthetic-password")
        )
        self.service = self._service()

    def _service(self, key_values=None, daily_markers=None):
        key_values = key_values or self.key_values
        return GarminSyncStateService(
            self.manager,
            key_values,
            SyncStateRepository(self.manager, key_values, lambda: UTC_NOW),
            daily_markers
            or DailySyncMarkerService(self.manager, key_values, lambda: self.local_now),
            self.redactor,
            lambda: UTC_NOW,
            lambda: self.now,
            snapshot_writer=GarminSnapshotWriter(key_values, lambda: UTC),
        )

    def _get(self, key):
        with self.manager.unit_of_work() as db:
            return self.key_values.get(db, key)

    def _state(self):
        with self.manager.unit_of_work() as db:
            return garmin_store.read_state(db)

    def _set(self, key, value):
        with self.manager.unit_of_work() as db:
            self.key_values.set(db, key, value)

    def test_sdk_threshold_failure_counts_syncs_in_a_row(self):
        failed = {"errors": [{"source": "cycling_ftp", "message": "x"}]}
        for _ in range(2):
            self.service._track_threshold_reads(failed)
        self.assertIsNone(self.service.sdk_threshold_failure())
        # A refresh that skips the daily threshold reads keeps the count.
        self.service._track_threshold_reads({"errors": [], "steps": []})
        self.service._track_threshold_reads(failed)
        self.assertEqual(
            self.service.sdk_threshold_failure(),
            {"reason": "requests_failed", "at": UTC_NOW},
        )
        self.service._track_threshold_reads({"errors": [], "cycling_ftp": {}})
        self.assertIsNone(self.service.sdk_threshold_failure())
        # A read the rate-limit wait held back made no request (#4760).
        held = {"errors": [{"source": "cycling_ftp", "message": "x", "skipped": True}]}
        for _ in range(3):
            self.service._track_threshold_reads(held)
        self.assertIsNone(self.service.sdk_threshold_failure())
        for _ in range(3):
            self.service._track_threshold_reads(failed)
        self.assertEqual(
            self.service.sdk_threshold_failure(),
            {"reason": "requests_failed", "at": UTC_NOW},
        )
        self.service._track_threshold_reads({"errors": [], "running_threshold": {}})
        self.assertIsNone(self.service.sdk_threshold_failure())
        self.assertFalse(self._get("garmin_sdk_threshold_failures"))

    def test_skipped_sdk_login_freezes_thresholds_at_once(self):
        self.service.record_sdk_skipped("mfa_required")
        self.assertEqual(
            self.service.sdk_threshold_failure(),
            {"reason": "mfa_required", "at": UTC_NOW},
        )

    def test_persist_error_redacts_secrets_and_truncates_to_1000_characters(self):
        self.service.persist_error("synthetic-password " + "x" * 1100)

        raw = self._get("last_garmin_error")
        error = json.loads(raw)[0]
        self.assertEqual(error["source"], "sync")
        self.assertEqual(len(error["message"]), 1000)
        self.assertTrue(error["message"].startswith("[REDACTED]"))
        self.assertNotIn("synthetic-password", raw)
        self.assertEqual(
            raw,
            json.dumps(
                [{"source": "sync", "message": error["message"]}], ensure_ascii=False
            ),
        )

    def test_malformed_capability_state_and_pause_values_are_allowed(self):
        self._set("garmin_capability_sleep", "{not json")
        self.assertEqual(self.service.capability_state("sleep"), {})
        self.assertTrue(self.service.capability_allowed("sleep"))
        self._set("garmin_capability_sleep", "[]")
        self.assertEqual(self.service.capability_state("sleep"), {})

        for value in ("", "not-a-time", "2026-09-20T10:30:00"):
            with self.subTest(value=value):
                self._set(
                    "garmin_capability_sleep",
                    json.dumps({"paused_until": value}),
                )
                self.assertTrue(self.service.capability_allowed("sleep"))

        self._set(
            "garmin_capability_sleep",
            json.dumps({"paused_until": "2026-09-20T10:30:01Z"}),
        )
        self.assertFalse(self.service.capability_allowed("sleep"))
        self._set(
            "garmin_capability_sleep",
            json.dumps({"paused_until": "2026-09-20T10:30:00Z"}),
        )
        self.assertTrue(self.service.capability_allowed("sleep"))

    def test_failure_class_changes_reset_count_and_success_clears_existing_state(self):
        limited = AppError(429, "synthetic", reason="rate_limited")
        self.service.record_capability_failure("sleep", limited)
        self.service.record_capability_failure("sleep", limited)
        state = self.service.capability_state("sleep")
        self.assertEqual(state["error_class"], "rate_limited")
        self.assertEqual(state["count"], 2)

        self.service.record_capability_failure("sleep", limited)
        state = self.service.capability_state("sleep")
        self.assertEqual(state["count"], 3)
        self.assertEqual(state["last_failed_at"], UTC_NOW)
        # The third rate limit in a row waits 3 hours (#4735).
        self.assertEqual(
            state["paused_until"],
            (self.now + timedelta(hours=3)).isoformat(),
        )
        self.assertFalse(self.service.capability_allowed("sleep"))

        self.service.record_capability_failure(
            "sleep", AppError(404, "synthetic", reason="not_found")
        )
        state = self.service.capability_state("sleep")
        self.assertEqual(state["error_class"], "not_found")
        self.assertEqual(state["count"], 1)
        self.assertNotIn("paused_until", state)
        self.service.record_capability_success("sleep")
        self.assertEqual(self._get("garmin_capability_sleep"), "")

    def _record(self, source, error, times=1):
        for _ in range(times):
            self.service.record_capability_failure(source, error)

    def test_network_timeout_5xx_and_auth_failures_never_pause(self):
        errors = (
            TimeoutError("synthetic"),
            OSError("synthetic"),
            RuntimeError("synthetic"),
            AppError(
                503, "synthetic", upstream_status=503, reason="provider_http_error"
            ),
            AppError(502, "synthetic", reason="provider_network_error"),
            AppError(401, "synthetic", reason="auth_required"),
            ProviderHTTPError("garmin", "http", 500),
        )
        for source in ("activities", "sleep", "hrv"):
            for error in errors:
                with self.subTest(source=source, error=repr(error)):
                    self._record(source, error, 3)
                    self.assertTrue(self.service.capability_allowed(source))
                    self.assertEqual(self.service.capability_state(source), {})
                    self.assertIsNone(self._get(f"garmin_capability_{source}"))

    def test_a_rate_limit_pauses_at_once_and_backs_off(self):
        # #4735: Garmin limits the account, so the limits in a row wait longer and longer;
        # the end is remembered for the refresh's message.
        limited = AppError(429, "synthetic", reason="rate_limited")
        self.assertIsNone(self.service.rate_limit_until())
        # A read can only fail again once its pause is over: the streak outlives the pause.
        # 15 minutes, 1 hour, 3 hours, 12 hours, then 24 hours stays the cap (athlete, #4735).
        ladder = (15 * 60, 3600, 3 * 3600, 12 * 3600, 24 * 3600, 24 * 3600)
        for wait in (timedelta(seconds=seconds) for seconds in ladder):
            self._record("activities", limited)
            self.assertFalse(self.service.capability_allowed("activities"))
            self.assertEqual(self.service.rate_limit_until(), self.now + wait)
            self.assertEqual(
                self.service.rate_limit_until(["activities", "sleep"]), self.now + wait
            )
            self.assertIsNone(self.service.rate_limit_until(["sleep"]))
            self.now += wait + timedelta(seconds=1)
            self.assertTrue(self.service.capability_allowed("activities"))
        self.assertIsNone(self.service.rate_limit_until())
        # A success clears the streak: the next limit starts at 15 minutes again.
        self.service.record_capability_success("activities")
        self._record("activities", limited)
        self.assertEqual(
            self.service.rate_limit_until(), self.now + timedelta(minutes=15)
        )
        # A new key, login or reconnect clears it with the pauses.
        self.service.clear_capability_state()
        self.assertIsNone(self.service.rate_limit_until())
        # An old streak does not carry on: two days later it starts again.
        self._record("activities", limited)
        self.now += timedelta(days=3)
        self._record("activities", limited)
        self.assertEqual(
            self.service.rate_limit_until(), self.now + timedelta(minutes=15)
        )

    def test_an_old_24_hour_rate_limit_pause_is_mapped_onto_the_ladder(self):
        # #4735: three failures and a pause of a day, as the old rule stored them.
        def legacy(source, failed_ago, error_class="rate_limited"):
            failed = self.now - failed_ago
            self.service._set(
                f"garmin_capability_{source}",
                json.dumps(
                    {
                        "error_class": error_class,
                        "count": 3,
                        "last_failed_at": failed.isoformat(),
                        "paused_until": (failed + timedelta(hours=24)).isoformat(),
                    }
                ),
            )

        # Older than 15 minutes: released, so the source is read once after the update.
        legacy("activities", timedelta(hours=4, minutes=40))
        self.assertTrue(self.service.capability_allowed("activities"))
        self.assertEqual(self.service.capability_state("activities"), {})
        self.assertIsNone(self.service.rate_limit_until())
        # The next limit starts at the first step again.
        self._record("activities", AppError(429, "synthetic", reason="rate_limited"))
        self.assertEqual(
            self.service.rate_limit_until(), self.now + timedelta(minutes=15)
        )
        self.service.record_capability_success("activities")
        # Younger: the first step, ending 15 minutes after its failure.
        legacy("sleep", timedelta(minutes=5))
        self.assertFalse(self.service.capability_allowed("sleep"))
        state = self.service.capability_state("sleep")
        self.assertEqual((state["count"], state["ladder"]), (1, 1))
        self.assertEqual(
            self.service.rate_limit_until(["sleep"]), self.now + timedelta(minutes=10)
        )
        # Other classes and the wellness backfill keep the old rule.
        legacy("hrv", timedelta(hours=5), "not_found")
        self.assertFalse(self.service.capability_allowed("hrv"))
        backfill = WELLNESS_BACKFILL_PREFIX + "sleep"
        legacy(backfill, timedelta(hours=5))
        self.assertFalse(self.service.capability_allowed(backfill))

    def test_a_backfill_rate_limit_does_not_hold_the_regular_sync(self):
        limited = AppError(429, "synthetic", reason="rate_limited")
        self._record(WELLNESS_BACKFILL_PREFIX + "sleep", limited)
        self.assertIsNone(self.service.rate_limit_until())
        self.assertTrue(
            self.service.capability_allowed(WELLNESS_BACKFILL_PREFIX + "sleep")
        )

    def test_not_found_and_unsupported_failures_pause_after_three(self):
        cases = {
            "sleep": ProviderHTTPError("garmin", "http", 404),
            "hrv": NotImplementedError("Unsupported Garmin hrv range"),
        }
        for source, error in cases.items():
            with self.subTest(source=source):
                self._record(source, error, 2)
                self.assertTrue(self.service.capability_allowed(source))
                self._record(source, error)
                self.assertFalse(self.service.capability_allowed(source))

    def test_the_wrapped_provider_error_is_classified_by_its_cause(self):
        for cause in (
            ProviderHTTPError("garmin", "rate_limited", 429),
            ProviderHTTPError("garmin", "http", 404),
        ):
            wrapper = AppError(502, "synthetic", reason="provider_client_error")
            wrapper.__cause__ = cause
            with self.subTest(cause=repr(cause)):
                self._record("sleep", wrapper, 3)
                self.assertFalse(self.service.capability_allowed("sleep"))
                self.service.record_capability_success("sleep")
        wrapper = AppError(502, "synthetic", reason="provider_client_error")
        wrapper.__cause__ = ProviderHTTPError("garmin", "http", 503)
        self._record("sleep", wrapper, 3)
        self.assertTrue(self.service.capability_allowed("sleep"))

    def test_an_ignored_failure_keeps_the_count_of_capability_failures(self):
        limited = AppError(429, "synthetic", reason="rate_limited")
        self._record("sleep", limited, 2)
        self._record("sleep", TimeoutError("synthetic"))
        self.assertEqual(self.service.capability_state("sleep")["count"], 2)
        self._record("sleep", limited)
        self.assertFalse(self.service.capability_allowed("sleep"))

    def test_every_rate_limit_is_remembered_for_the_detail_replay(self):
        # The activity detail backfill pauses after any Garmin 429 (#3208 review).
        self.assertIsNone(self.service.last_rate_limit())
        self._record("sleep", AppError(404, "synthetic", reason="not_found"))
        self._record("sleep", TimeoutError("synthetic"))
        self.assertIsNone(self.service.last_rate_limit())

        self._record("sleep", AppError(429, "synthetic", reason="rate_limited"))
        self.assertEqual(self.service.last_rate_limit(), self.now)
        # A success clears the capability, not the remembered 429.
        self.service.record_capability_success("sleep")
        self.assertEqual(self.service.last_rate_limit(), self.now)

    def test_one_failure_after_an_expired_pause_does_not_pause_again(self):
        limited = ProviderHTTPError("garmin", "http", 404)
        self._record("sleep", limited, 3)
        self.assertFalse(self.service.capability_allowed("sleep"))

        self.now += timedelta(hours=24, seconds=1)
        self.assertTrue(self.service.capability_allowed("sleep"))
        self._record("sleep", limited)

        state = self.service.capability_state("sleep")
        self.assertEqual(state["count"], 1)
        self.assertNotIn("paused_until", state)
        self.assertTrue(self.service.capability_allowed("sleep"))
        self._record("sleep", limited, 2)
        self.assertFalse(self.service.capability_allowed("sleep"))

    def test_a_paused_sdk_detail_part_leaves_the_other_parts_allowed(self):
        limited = AppError(429, "synthetic", reason="rate_limited")
        self._record("activity_power_zones", limited, 3)

        self.assertFalse(self.service.capability_allowed("activity_power_zones"))
        for part in ("activity_details", "activity_splits", "activity_fit"):
            self.assertTrue(self.service.capability_allowed(part))

    def test_clear_capability_state_drops_every_pause_and_only_pauses(self):
        limited = AppError(429, "synthetic", reason="rate_limited")
        self._record("activities", limited, 3)
        self._record(WELLNESS_BACKFILL_PREFIX + "sleep", limited, 3)
        self._set("garmin_sdk_threshold_failures", '{"count":2}')
        self._set("garmin_sdk_skipped", "{}")

        self.service.clear_capability_state()

        self.assertTrue(self.service.capability_allowed("activities"))
        self.assertTrue(self.service.capability_allowed("wellness_backfill_sleep"))
        self.assertIsNone(self._get("garmin_capability_activities"))
        self.assertIsNone(self._get("garmin_capability_wellness_backfill_sleep"))
        self.assertEqual(self._get("garmin_sdk_threshold_failures"), '{"count":2}')
        self.assertEqual(self._get("garmin_sdk_skipped"), "{}")

    def test_wellness_backfill_failures_leave_the_regular_sync_state_alone(self):
        limited = AppError(429, "synthetic", reason="rate_limited")

        class Client:
            def get_sleep_daily(self, *_args):
                raise limited

        def call(_service, _operation, fetch, _details):
            return fetch()

        hooks = _wellness_hooks(self.service, lambda _day: True)
        for _ in range(GARMIN_CAPABILITY_FAILURE_LIMIT):
            with self.assertRaises(AppError):
                collect_wellness_history(
                    Client(),
                    date(2026, 9, 1),
                    date(2026, 9, 7),
                    external_call=call,
                    hooks=hooks,
                )
        with self.assertRaises(WellnessSourcePaused):
            collect_wellness_history(
                Client(),
                date(2026, 9, 1),
                date(2026, 9, 7),
                external_call=call,
                hooks=hooks,
            )

        self.assertTrue(self.service.capability_allowed("sleep"))
        self.assertEqual(self.service.capability_state("sleep"), {})
        self.assertIsNone(self._get("garmin_capability_sleep"))
        self.assertFalse(self.service.capability_allowed("wellness_backfill_sleep"))

    def test_regular_sync_failures_leave_the_wellness_backfill_alone(self):
        limited = AppError(429, "synthetic", reason="rate_limited")
        self._record("sleep", limited, 3)

        hooks = _wellness_hooks(self.service, lambda _day: True)

        self.assertFalse(self.service.capability_allowed("sleep"))
        self.assertTrue(hooks.capability_allowed("sleep"))

    def test_error_entries_filter_non_dicts_and_preserve_compact_unicode_json(self):
        raw_errors = [
            {"source": "body_battery", "message": "morgens"},
            "malformed",
            {"source": "sleep", "message": "Fehler ä"},
        ]
        self.service.set_error_entries(raw_errors)

        self.assertEqual(self.service.error_entries(), [raw_errors[0], raw_errors[2]])
        self.assertEqual(self.service.core_error_entries(), [raw_errors[2]])
        self.assertEqual(
            self._get("last_garmin_error"),
            '[{"source":"body_battery","message":"morgens"},"malformed",'
            '{"source":"sleep","message":"Fehler ä"}]',
        )
        self._set("last_garmin_error", "[not json")
        self.assertEqual(self.service.error_entries(), [])
        self._set("last_garmin_error", "{}")
        self.assertEqual(self.service.error_entries(), [])

    def test_payload_result_counts_records_fetched_by_this_run(self):
        pagination = {
            "activities": {"windows": 1, "records": 2, "complete": True},
            "sleep": {"windows": 1, "records": 1, "complete": True},
            "unrelated": {"records": 50},
        }
        payload = {
            "synced_at": UTC_NOW,
            "end": "2026-09-19T22:00:00Z",
            "errors": [],
            "activities": [{"name": "a"}, {"name": "b"}, {"name": "c"}],
            "provider_sync": {"pagination": pagination},
        }

        result = self.service.persist_payload(
            payload, date(2026, 8, 1), date(2026, 9, 20), source="fixture"
        )

        # Stored history (three activities) does not count, only this run's fetch.
        self.assertEqual(result["window_records"], 3)

    def test_complete_payload_updates_snapshot_markers_errors_and_cursors(self):
        payload = {
            "synced_at": UTC_NOW,
            "end": "2026-09-19T22:00:00Z",
            "errors": [],
            "activities": [{"name": "synthetic ride ä"}],
            "provider_sync": {"pagination": {"activities": {"complete": True}}},
        }

        result = self.service.persist_payload(
            payload,
            date(2026, 8, 1),
            date(2026, 9, 20),
            source="fixture",
            historical_cursor="2026-07-31",
        )

        self.assertEqual(
            result,
            {
                "status": "ok",
                "synced_at": UTC_NOW,
                "errors": 0,
                "activities": 1,
                "window_records": 0,
                "pagination": payload["provider_sync"]["pagination"],
                # The row without an activity id is counted, never stored.
                "canonical": {
                    "written": 0,
                    "updated": 0,
                    "unchanged": 0,
                    "skipped_invalid": 1,
                    "deleted": 0,
                    "linked": 0,
                    "split": 0,
                    "retired": 0,
                },
                "source": "fixture",
            },
        )
        self.assertEqual(self._state()["synced_at"], UTC_NOW)
        self.assertIsNone(self._get("garmin_snapshot"))
        self.assertEqual(self._get("last_garmin_sync_at"), UTC_NOW)
        self.assertEqual(self._get("last_garmin_error"), "")
        self.assertIsNone(self._get("sync_garmin_last_success_at"))
        self.assertEqual(
            self.sync_state.cursor("garmin", "data")["cursor"], "2026-09-19"
        )
        self.assertEqual(
            self.sync_state.cursor("garmin", "historical")["cursor"],
            "2026-07-31",
        )

    def test_partial_payload_keeps_cursors_and_serializes_errors_and_source(self):
        self.sync_state.update_cursor(
            "garmin", "data", "2026-09-10", "2026-09-10T12:00:00+00:00"
        )
        self.sync_state.update_cursor(
            "garmin", "historical", "2026-08-01", "2026-09-10T12:00:00+00:00"
        )
        payload = {
            "synced_at": UTC_NOW,
            "errors": [{"source": "sleep", "message": "Teilweise ä"}],
            "activities": [],
            "provider_sync": {"pagination": {"sleep": {"complete": False}}},
        }

        result = self.service.persist_payload(
            payload,
            date(2026, 8, 1),
            date(2026, 9, 20),
            source="fixture",
            historical_cursor="2026-07-01",
        )

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["activities"], 0)
        self.assertEqual(result["source"], "fixture")
        self.assertEqual(
            self._get("last_garmin_error"),
            json.dumps(payload["errors"], ensure_ascii=False),
        )
        self.assertEqual(
            self.sync_state.cursor("garmin", "data")["cursor"], "2026-09-10"
        )
        self.assertEqual(
            self.sync_state.cursor("garmin", "historical")["cursor"], "2026-08-01"
        )
        self.assertIsNone(self._get("sync_garmin_last_success_at"))

    def test_a_partial_payload_a_rate_limit_cut_short_names_the_code(self):
        # #4735: the result says so, so the refresh waits; another partial run says nothing.
        def run(errors, **stats):
            return self.service.persist_payload(
                {
                    "synced_at": UTC_NOW,
                    "errors": errors,
                    "activities": [],
                    "provider_sync": {
                        "pagination": {"activities": {"complete": False, **stats}}
                    },
                },
                date(2026, 8, 1),
                date(2026, 9, 20),
                source="fixture",
            )

        # The run's own evidence names it, not a limit that happens to be active elsewhere.
        self._record("body_push", AppError(429, "synthetic", reason="rate_limited"))
        self.assertNotIn("error_code", run([{"source": "sleep", "message": "x"}]))
        self._record("activities", AppError(429, "synthetic", reason="rate_limited"))
        limited = run([], paused=True)
        self.assertEqual(limited["status"], "partial")
        self.assertEqual(limited["error_code"], "rate_limited")
        self.assertEqual(
            limited["error_detail"], "Garmin bremst Abrufe gerade (zu viele Anfragen)."
        )
        # The wait the first limit sets: 15 minutes.
        self.assertEqual(limited["retry_after_seconds"], 900)
        # A source without a pause that failed with the code is named too, at the first wait.
        named = run(
            [{"source": "daily_stats", "message": "x", "error_code": "rate_limited"}]
        )
        self.assertEqual(named["error_code"], "rate_limited")
        # Once the wait is over, a run that only found the source paused says nothing of it.
        self.now += timedelta(minutes=16)
        self.assertNotIn("error_code", run([], paused=True))

    def test_the_per_day_reads_follow_the_ladder_after_a_429(self):
        # #4760: after a 429 no per-day read calls Garmin before the ladder time.
        service = self.service

        def collect(client):
            return garmin_provider.collect_garmin_data(
                client,
                [(date(2026, 9, 19), date(2026, 9, 20))],
                start=date(2026, 9, 19),
                today=date(2026, 9, 20),
                synced_at=UTC_NOW,
                external_call=lambda _provider, _source, fetch, _details: fetch(),
                redact=lambda text: text,
                capability_allowed=service.capability_allowed,
                capability_failure=service.record_capability_failure,
                capability_success=service.record_capability_success,
                options=garmin_provider.GarminCollectionOptions(
                    rate_limit_until=service.rate_limit_until
                ),
            )

        day_reads = {
            "get_user_summary",
            "get_heart_rates",
            "get_training_status",
            "get_daily_training_status",
            "get_training_readiness",
            "get_weigh_ins",
            "get_sync_timestamp",
        }

        def run(failing=None):
            client = _DayClient(failing)
            payload = collect(client)
            return client.calls, payload

        # The first day read answers 429: no other read of the day follows, and the
        # sources the run held back are named once each.
        calls, payload = run("get_user_summary")
        self.assertEqual(calls.count("get_user_summary"), 1)
        self.assertEqual(day_reads & set(calls), {"get_user_summary"})
        errors = {error["source"]: error for error in payload["errors"]}
        self.assertTrue(
            {"daily_stats", "resting_hr", "training_status", "weight"} <= set(errors)
        )
        self.assertEqual(len(errors), len(payload["errors"]))
        self.assertNotIn("skipped", errors["daily_stats"])
        self.assertTrue(errors["weight"]["skipped"])
        self.assertTrue(
            all(error["error_code"] == "rate_limited" for error in errors.values())
        )
        self.assertEqual(service.rate_limit_until(), self.now + timedelta(minutes=15))
        self.assertFalse(service.capability_allowed("daily_stats"))
        partial = service._rate_limit_result(payload, False)
        self.assertEqual(partial["retry_after_seconds"], 900)

        # Within the wait the run calls no per-day read at all and says when it may again.
        self.now += timedelta(minutes=5)
        calls, payload = run()
        self.assertEqual(day_reads & set(calls), set())
        self.assertEqual(
            service._rate_limit_result(payload, False)["retry_after_seconds"], 600
        )

        # A second 429 after the wait climbs the ladder, a success clears the streak.
        self.now += timedelta(minutes=11)
        run("get_user_summary")
        self.assertEqual(service.rate_limit_until(), self.now + timedelta(hours=1))
        self.now += timedelta(hours=1, minutes=1)
        calls, payload = run()
        self.assertEqual(day_reads - set(calls), set())
        self.assertEqual(payload["errors"], [])
        self.assertEqual(service.capability_state("daily_stats"), {})
        self.assertIsNone(service.rate_limit_until())
        # A 429 on a later read stops the reads after it, not the ones before.
        calls, _payload = run("get_training_status")
        self.assertEqual(
            day_reads & set(calls),
            {"get_user_summary", "get_heart_rates", "get_training_status"},
        )
        self.assertEqual(service.rate_limit_until(), self.now + timedelta(minutes=15))

    def test_a_read_inside_a_read_records_its_429_once(self):
        # #4760: the gear read calls two reads of its own; the error passes up.
        failures = []
        gate = RateLimitGate(
            lambda _provider, _source, fetch, _details: fetch(),
            capability_failure=lambda source, _error: failures.append(source),
        )

        def inner():
            raise AppError(429, "synthetic", reason="rate_limited")

        with self.assertRaises(AppError):
            gate.call(
                "garmin",
                "outer",
                lambda: gate.call("garmin", "inner", inner, None),
                None,
            )
        self.assertEqual(failures, ["inner"])
        with self.assertRaises(GarminRateLimitSkipped):
            gate.call("garmin", "later", inner, None)
        self.assertEqual(failures, ["inner"])

    def test_current_refresh_marks_success_timestamp(self):
        payload = {
            "synced_at": UTC_NOW,
            "end": "2026-09-20",
            "errors": [],
            "activities": [],
            "provider_sync": {"pagination": {"activities": {"complete": True}}},
        }

        self.service.persist_payload(payload, None, date(2026, 9, 20))

        self.assertEqual(
            self._get("sync_garmin_last_success_at"), self.local_now.isoformat()
        )

    def test_payload_failure_keeps_prior_writes_and_stops_before_cursors(self):
        class FailingKeyValueRepository(KeyValueRepository):
            def __init__(self, events):
                super().__init__(lambda: UTC_NOW)
                self.events = events

            def set(self, db, key, value):
                self.events.append(key)
                super().set(db, key, value)
                if key == "last_garmin_error":
                    raise RuntimeError("synthetic write failure")

        events = []
        repository = FailingKeyValueRepository(events)
        markers = DailySyncMarkerService(
            self.manager, repository, lambda: self.local_now
        )
        service = self._service(repository, markers)
        payload = {
            "synced_at": UTC_NOW,
            "end": "2026-09-19",
            "errors": [],
            "activities": [],
            "provider_sync": {"pagination": {"activities": {"complete": True}}},
        }

        with self.assertRaisesRegex(RuntimeError, "synthetic write failure"):
            service.persist_payload(
                payload,
                date(2026, 8, 1),
                date(2026, 9, 20),
                historical_cursor="2026-07-01",
            )

        self.assertEqual(
            events,
            [
                "canonical_coverage:garmin",
                "last_garmin_sync_at",
                "last_garmin_error",
            ],
        )
        self.assertEqual(self._state()["synced_at"], UTC_NOW)
        self.assertEqual(self._get("last_garmin_sync_at"), UTC_NOW)
        self.assertIsNone(self._get("sync_garmin_last_success_at"))
        self.assertIsNone(self.sync_state.cursor("garmin", "data")["cursor"])
        self.assertIsNone(self.sync_state.cursor("garmin", "historical")["cursor"])


class GarminErrorEntryTests(unittest.TestCase):
    def test_a_rate_limited_read_names_its_code_and_others_do_not(self):
        # #4735: the HTTP 429 is found through the cause chain external_call leaves.
        def failed(error):
            payload = {"errors": []}
            garmin_provider._add_error(
                payload, "activities", error, lambda text: text, None
            )
            return payload["errors"][0]

        limited = AppError(502, "Garmin failed")
        limited.__cause__ = ProviderHTTPError("garmin", "rate_limited", 429)
        self.assertEqual(
            failed(limited),
            {
                "source": "activities",
                "message": "Garmin failed",
                "error_code": "rate_limited",
            },
        )
        self.assertEqual(
            failed(AppError(429, "Slow down")),
            {
                "source": "activities",
                "message": "Slow down",
                "error_code": "rate_limited",
            },
        )
        self.assertEqual(
            failed(AppError(500, "Boom")),
            {"source": "activities", "message": "Boom"},
        )


if __name__ == "__main__":
    unittest.main()
