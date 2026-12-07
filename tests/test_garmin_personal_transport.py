"""Garmin Personal API transport and per-family routing with a mocked HTTP opener.

The payloads are small synthetic shapes derived from the sanitized Personal API
probe (2026-11-06): flat ``dailySleep`` rows, ``hrvSummaries``, ``data`` daily
summaries, ``dailyWeightSummaries`` and activity list entries. No real account,
key or token is used.
"""

from __future__ import annotations

import io
import json
import unittest
import zipfile
from datetime import UTC, date, datetime, timedelta
from email.message import Message
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from support import load_provider_fixture

from backend.canonical.garmin_payload import MERGE_SECTIONS, REPLACE_SECTIONS
from backend.canonical.section_items import merge_records, record_identity
from backend.providers import http as provider_http
from backend.providers.garmin import (
    GARMIN_DAILY_METRIC_SOURCES,
    GarminCollectionOptions,
    collect_garmin_activity_detail,
    collect_garmin_data,
)
from backend.providers.garmin_activity_mapping import map_garmin_activities
from backend.providers.garmin_daily_families import (
    EMPTY_DAYS_BEFORE_SKIP,
    FAMILIES,
    FAMILY_SECTIONS,
    REPROBE_AFTER_DAYS,
    collect_daily_families,
)
from backend.providers.garmin_health_mapping import map_garmin_health
from backend.providers.garmin_personal import (
    NOT_SERVED,
    PERSONAL_BASE_URL,
    PERSONAL_METHODS,
    TOKEN_PATH,
    CountedWrites,
    GarminPersonalClient,
    GarminTransportClient,
    RequestPacer,
    fit_from_archive,
    wrap_daily_sleep,
)
from backend.sync.garmin import collection_complete
from tests.test_garmin_activity_detail_mapping import _synthetic_fit

SYNTHETIC_KEY = "synthetic-personal-key"
DAY = "2026-11-03"


def _token(label: str) -> str:
    return f"header.{label}.signature"


def _activity(activity_id: int = 900001) -> dict[str, Any]:
    return {
        "activityId": activity_id,
        "activityName": "Synthetic run",
        "startTimeLocal": f"{DAY} 11:47:18",
        "startTimeGMT": f"{DAY} 10:47:18",
        "activityType": {"typeId": 1, "typeKey": "running", "parentTypeId": 17},
        "distance": 9780.0,
        "duration": 2975.0,
        "elapsedDuration": 2975.0,
        "movingDuration": 2966.0,
        "averageHR": 142.0,
        "maxHR": 169.0,
    }


def _flat_sleep(day: str = DAY, sleep_id: int = 1) -> dict[str, Any]:
    return {
        "id": sleep_id,
        "calendarDate": day,
        "sleepTimeSeconds": 25440,
        "sleepStartTimestampGMT": 1793656244000,
        "sleepEndTimestampGMT": 1793681744000,
        "averageSpO2Value": 96.0,
        "averageRespirationValue": 15.0,
        "avgHeartRate": 49.0,
        "sleepScores": {"overall": {"value": 84}},
    }


def _personal_heart_rate_zones() -> Any:
    return load_provider_fixture("garmin/personal/heart_rate_zones.json")


def _zip(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


_FIT = _synthetic_fit()
_ARCHIVE = _zip({"900001_ACTIVITY.fit": _FIT})


class _Response(io.BytesIO):
    status = 200


class FakePersonalApi:
    """Answer Personal API paths from synthetic payloads and record the requests."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, list[str]], dict[str, str]]] = []
        self.tokens = iter(_token(f"t{index}") for index in range(1, 100))
        self.reject_bearer: set[str] = set()
        self.activities = [_activity()]
        # Daily VO2max rows (client v1.1.0); None answers 404 like an account without.
        self.maxmet: Any = None
        # An HTTP status the workouts of an activity answer with (#4797).
        self.workouts_error = 0
        # Answers of the raw daily reads by path, and the HTTP status of a failing one (#4800).
        self.raw: dict[str, Any] = {}
        self.failing: dict[str, int] = {}

    def __call__(self, request: Any, timeout: float) -> _Response:
        parsed = urlparse(request.full_url)
        headers = {key.lower(): value for key, value in request.header_items()}
        query = parse_qs(parsed.query)
        self.requests.append((request.get_method(), parsed.path, query, headers))
        if parsed.path == TOKEN_PATH:
            if headers.get("authorization") != f"ApiKey {SYNTHETIC_KEY}":
                raise HTTPError(
                    request.full_url, 401, "Unauthorized", Message(), io.BytesIO()
                )
            return _Response(f'"{next(self.tokens)}"'.encode())
        bearer = headers.get("authorization", "").removeprefix("Bearer ")
        if bearer in self.reject_bearer:
            raise HTTPError(
                request.full_url, 401, "Unauthorized", Message(), io.BytesIO()
            )
        payload = self.payload(parsed.path, query)
        if isinstance(payload, bytes):
            return _Response(payload)
        return _Response(json.dumps(payload).encode())

    def payload(self, path: str, query: dict[str, list[str]]) -> Any:
        if path in self.failing:
            raise HTTPError(path, self.failing[path], "Error", Message(), io.BytesIO())
        if path in self.raw:
            return self.raw[path]
        if path == "/activitylist-service/activities/search/activities":
            start = int(query["start"][0])
            return self.activities if start == 0 else []
        if path == "/download-service/files/activity/900001":
            return _ARCHIVE
        if path == "/activity-service/activity/900001":
            return {
                "activityId": 900001,
                "summaryDTO": {
                    "directWorkoutRpe": 60,
                    "directWorkoutFeel": 75,
                    "minHR": 97,
                },
            }
        if path == "/activity-service/activity/900001/workouts":
            if self.workouts_error:
                raise HTTPError(
                    path, self.workouts_error, "Error", Message(), io.BytesIO()
                )
            return [{"workoutId": 77, "workoutName": "Synthetic tempo"}]
        if path.startswith("/activity-service/activity/") and path.endswith("/details"):
            return {
                "activityId": 900001,
                "metricDescriptors": [],
                "activityDetailMetrics": [],
            }
        if path == "/sleep-service/sleep/dailySleepSummariesByDate":
            return [_flat_sleep(query["startDate"][0])]
        if path == "/sleep-service/sleep/dailySleep":
            return _flat_sleep(query["date"][0])
        if path.startswith("/hrv-service/hrv/daily/"):
            return {
                "hrvSummaries": [
                    {"calendarDate": DAY, "lastNightAvg": 57, "weeklyAvg": 55}
                ]
            }
        if path == "/usersummary-service/v2/dailysummaries":
            return {
                "data": [
                    {
                        "calendarDate": query["startDate"][0],
                        "heartRate": {"restingHeartRate": 45},
                    }
                ]
            }
        if path == "/usersummary-service/usersummary/daily":
            return {"calendarDate": query["calendarDate"][0], "bmrKilocalories": 1700}
        if path == "/wellness-service/wellness/dailyHeartRate":
            return {"calendarDate": query["date"][0], "restingHeartRate": 45}
        if path == "/biometric-service/heartRateZones/v2":
            return _personal_heart_rate_zones()
        if path == "/wellness-service/wellness/bodyBattery/reports/daily":
            return [{"date": query["startDate"][0], "charged": 71}]
        if path.startswith("/metrics-service/metrics/maxmet/daily/") and self.maxmet:
            return self.maxmet
        if path.startswith("/weight-service/weight/range/"):
            return {
                "dailyWeightSummaries": [
                    {
                        "summaryDate": DAY,
                        "latestWeight": {"weight": 75000.0, "calendarDate": DAY},
                    }
                ]
            }
        raise HTTPError(path, 404, "Not Found", Message(), io.BytesIO())

    def data_paths(self) -> list[str]:
        return [
            path
            for _method, path, _query, _headers in self.requests
            if path != TOKEN_PATH
        ]


def _throttled(headers: Message) -> Any:
    """An opener answering every request with HTTP 429 and these headers."""

    def opener(request: Any, timeout: float) -> Any:
        raise HTTPError(request.full_url, 429, "Too Many", headers, io.BytesIO())

    return opener


def _client(
    api: FakePersonalApi, clock: list[float] | None = None
) -> GarminPersonalClient:
    now = clock or [1_000.0]
    return GarminPersonalClient(SYNTHETIC_KEY, opener=api, clock=lambda: now[0])


# SDK methods the app calls that the Personal API does not serve (#1767 probe).
SDK_ONLY_METHODS = frozenset(
    {
        "get_user_profile",
        "get_gear",
        "get_gear_stats",
        "get_gear_activities",
        "get_training_load_activities",
        "get_endurance_score",
        "get_race_predictions",
        "get_personal_record",
        "get_running_tolerance",
        "get_training_four_week_load_balance",
        "get_weekly_training_status",
        "get_daily_training_status",
        "get_training_readiness",
        "get_training_readiness_range",
        "get_training_status",
        "get_cycling_ftp",
        "get_functional_threshold_power_range",
        "get_lactate_threshold",
        "get_activity_splits",
        "get_activity_hr_in_timezones",
        "get_activity_power_in_timezones",
    }
)


class FakeSdk:
    """The unofficial SDK surface: records which methods were called."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def login(self, tokenstore: str | None = None) -> tuple[Any, Any]:
        self.calls.append("login")
        return None, None

    def get_training_readiness(self, day: str) -> list[dict[str, Any]]:
        self.calls.append("get_training_readiness")
        return [{"calendarDate": day, "score": 70}]

    def get_activities_by_date(self, *_args: Any) -> list[dict[str, Any]]:
        self.calls.append("get_activities_by_date")
        return [_activity()]

    def get_heart_rate_zones(self) -> list[dict[str, Any]]:
        self.calls.append("get_heart_rate_zones")
        return [{"sport": "DEFAULT", "maxHeartRateUsed": 190}]

    def __getattr__(self, name: str) -> Any:
        # The other SDK families the app calls are recorded no-ops, so routing
        # can be asserted; any other name stays absent like on the real SDK.
        if name in SDK_ONLY_METHODS:
            method = lambda *_args, **_kwargs: self.calls.append(name)
            self.__dict__[name] = method
            return method
        raise AttributeError(name)


class PersonalClientTests(unittest.TestCase):
    def test_key_is_exchanged_once_and_sent_only_to_the_token_path(self) -> None:
        api = FakePersonalApi()
        client = _client(api)

        client.get_user_summary(DAY)
        client.get_heart_rates(DAY)

        token_requests = [r for r in api.requests if r[1] == TOKEN_PATH]
        self.assertEqual(len(token_requests), 1)
        self.assertEqual(token_requests[0][0], "POST")
        for _method, path, _query, headers in api.requests:
            if path == TOKEN_PATH:
                continue
            self.assertEqual(headers["authorization"], f"Bearer {_token('t1')}")
            self.assertNotIn(SYNTHETIC_KEY, json.dumps(headers))
        self.assertTrue(all(r[1].startswith("/") for r in api.requests))
        self.assertNotIn(SYNTHETIC_KEY, repr(client))

    def test_expired_or_rejected_token_is_exchanged_again(self) -> None:
        api = FakePersonalApi()
        clock = [1_000.0]
        client = _client(api, clock)
        client.get_user_summary(DAY)
        clock[0] += 24 * 3600
        client.get_user_summary(DAY)
        api.reject_bearer.add(_token("t2"))
        client.get_user_summary(DAY)

        self.assertEqual(sum(r[1] == TOKEN_PATH for r in api.requests), 3)

    def test_rejected_key_raises_a_safe_authentication_error(self) -> None:
        api = FakePersonalApi()
        client = GarminPersonalClient("wrong-synthetic-key", opener=api)

        with self.assertRaises(provider_http.ProviderHTTPError) as raised:
            client.get_user_summary(DAY)

        self.assertEqual(raised.exception.status, 401)
        self.assertEqual(raised.exception.category, "authentication")
        self.assertNotIn("wrong-synthetic-key", str(raised.exception))

    def test_throttling_carries_the_named_wait_and_ids_take_one_request(
        self,
    ) -> None:
        api = FakePersonalApi()
        client = _client(api)
        self.assertEqual(["900001"], client.newest_activity_ids(DAY, DAY))
        self.assertEqual(
            ["/activitylist-service/activities/search/activities"], api.data_paths()
        )

        for header, wait in (
            ("120", 120.0),
            ("99999999999", 86400.0),
            ("²", None),
            ("soon", None),
            (None, None),
        ):
            with self.subTest(header=header):
                headers = Message()
                if header is not None:
                    headers["Retry-After"] = header

                with self.assertRaises(provider_http.ProviderHTTPError) as raised:
                    GarminPersonalClient(
                        SYNTHETIC_KEY, opener=_throttled(headers)
                    ).verify_key()
                self.assertEqual("rate_limited", raised.exception.category)
                self.assertEqual(wait, raised.exception.retry_after)
        self.assertEqual(
            30.0,
            provider_http.parse_retry_after(
                "Thu, 12 Nov 2026 10:00:30 GMT",
                now=datetime(2026, 11, 12, 10, tzinfo=UTC).timestamp(),
            ),
        )

    def test_families_use_the_personal_paths(self) -> None:
        api = FakePersonalApi()
        client = _client(api)

        self.assertEqual(client.get_activities_by_date(DAY, DAY), [_activity()])
        client.get_activity_details("900001", maxchart=2000)
        client.get_hrv_data_range(DAY, DAY)
        client.get_body_battery(DAY, DAY)
        client.get_weigh_ins(DAY, DAY)
        client.get_heart_rate_zones()

        self.assertEqual(
            api.data_paths(),
            [
                "/activitylist-service/activities/search/activities",
                "/activitylist-service/activities/search/activities",
                "/activity-service/activity/900001/details",
                f"/hrv-service/hrv/daily/{DAY}/{DAY}",
                "/wellness-service/wellness/bodyBattery/reports/daily",
                f"/weight-service/weight/range/{DAY}/{DAY}",
                "/biometric-service/heartRateZones/v2",
            ],
        )
        self.assertEqual(PERSONAL_BASE_URL, "https://personal.connectapi.garmin.com")

    def test_ranges_are_split_into_the_personal_api_day_limits(self) -> None:
        api = FakePersonalApi()
        client = _client(api)

        summaries = client.get_daily_summaries("2026-01-01", "2026-03-01")
        sleep = client.get_sleep_daily("2026-01-01", "2026-03-01")

        summary_windows = [
            (q["startDate"][0], q["endDate"][0])
            for _m, path, q, _h in api.requests
            if path == "/usersummary-service/v2/dailysummaries"
        ]
        self.assertEqual(
            summary_windows,
            [
                ("2026-01-01", "2026-01-31"),
                ("2026-02-01", "2026-03-01"),
            ],
        )
        self.assertEqual(len(summaries["data"]), 2)
        self.assertEqual(
            [night["calendarDate"] for night in sleep], ["2026-01-01", "2026-02-01"]
        )

    def test_flat_daily_sleep_is_wrapped_like_the_sdk(self) -> None:
        api = FakePersonalApi()
        client = _client(api)

        self.assertEqual(client.get_sleep_data(DAY), {"dailySleepDTO": _flat_sleep()})
        self.assertEqual(
            client.get_sleep_daily(DAY, DAY),
            [{"calendarDate": DAY, "dailySleepDTO": _flat_sleep()}],
        )
        self.assertIsNone(wrap_daily_sleep({"id": 3}))


class TransportRoutingTests(unittest.TestCase):
    def test_personal_families_use_the_personal_api_and_others_the_sdk(self) -> None:
        api = FakePersonalApi()
        sdk = FakeSdk()
        client = GarminTransportClient(_client(api), sdk)

        client.get_activities_by_date(DAY, DAY)
        client.get_training_readiness(DAY)

        self.assertEqual(sdk.calls, ["get_training_readiness"])
        self.assertIn(
            "/activitylist-service/activities/search/activities", api.data_paths()
        )
        self.assertEqual(client.login("synthetic"), (None, None))
        self.assertEqual(sdk.calls[-1], "login")

    def test_every_read_is_counted_once_under_its_transport(self) -> None:
        # #4765: the diagnostics tell how many calls each transport makes.
        calls: list[tuple[str, str]] = []
        api, sdk = FakePersonalApi(), FakeSdk()
        personal = GarminPersonalClient(
            SYNTHETIC_KEY,
            opener=api,
            clock=lambda: 1_000.0,
            on_call=lambda transport, name: calls.append((transport, name)),
        )
        client = GarminTransportClient(
            personal, sdk, lambda transport, name: calls.append((transport, name))
        )

        client.get_activities_by_date(DAY, DAY)
        client.get_user_summary(DAY)
        client.get_training_readiness(DAY)
        client.get_training_readiness(DAY)

        self.assertEqual(
            calls,
            [
                # One request per HTTP call, the key exchange first, the list as pages.
                ("personal", "api_key_exchange"),
                ("personal", "get_activities_by_date"),
                ("personal", "get_activities_by_date"),
                ("personal", "get_user_summary"),
                ("sdk", "get_training_readiness"),
                ("sdk", "get_training_readiness"),
            ],
        )

        # An SDK read waits behind the Personal key's one-second pacer (#4801).
        clock = [0.0]
        slept: list[float] = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            clock[0] += seconds

        paced = GarminPersonalClient(
            SYNTHETIC_KEY,
            opener=api,
            pacer=RequestPacer(1.0, lambda: clock[0], sleep),
            clock=lambda: 1_000.0,
        )
        paced_client = GarminTransportClient(paced, sdk, lambda *_args: None)
        paced_client.get_training_readiness(DAY)
        paced_client.get_training_readiness(DAY)
        self.assertEqual(slept, [1.0])

        def failing(transport: str, name: str) -> None:
            raise RuntimeError("counter down")

        # A broken counter never fails a Garmin read.
        quiet = GarminPersonalClient(
            SYNTHETIC_KEY, opener=api, clock=lambda: 1_000.0, on_call=failing
        )
        self.assertIsNotNone(GarminTransportClient(quiet, None).get_user_summary(DAY))

    def test_every_write_of_a_write_session_is_counted_under_writes(self) -> None:
        # #4787: the workout and body pushes count per method, not as reads.
        calls: list[tuple[str, str]] = []
        sdk = mock.Mock()
        sdk.upload_workout.return_value = {"workoutId": 1}
        counted = CountedWrites(
            sdk, lambda transport, name: calls.append((transport, name))
        )

        self.assertEqual(counted.upload_workout({"x": 1}), {"workoutId": 1})
        counted.delete_workout(1)
        counted.get_workout_by_id(1)  # a read in a write session stays a read
        sdk.client = "not callable, not counted"
        self.assertEqual(counted.client, "not callable, not counted")

        self.assertEqual(
            calls,
            [
                ("sdk_write", "upload_workout"),
                ("sdk_write", "delete_workout"),
                ("sdk", "get_workout_by_id"),
            ],
        )
        sdk.delete_workout.assert_called_once_with(1)

    def test_the_daily_vo2max_comes_from_the_personal_api_with_the_sdk_as_fallback(
        self,
    ) -> None:
        # #4765: client v1.1.0 serves it; the SDK answers only when Personal has none.
        from backend.providers.garmin_personal import NOT_SERVED

        self.addCleanup(NOT_SERVED.clear)
        row = {"generic": {"calendarDate": DAY, "vo2MaxPreciseValue": 54.3}}
        api, sdk = FakePersonalApi(), FakeSdk()
        sdk.get_max_metrics_range = lambda *_args: [{"from": "sdk"}]  # type: ignore[attr-defined]
        client = GarminTransportClient(_client(api), sdk)

        api.maxmet = [row]
        self.assertEqual(client.get_max_metrics_range(DAY, DAY), [row])
        self.assertIn(
            f"/metrics-service/metrics/maxmet/daily/{DAY}/{DAY}", api.data_paths()
        )
        # A 404, an empty or another answer falls back to the SDK ...
        answers: list[Any] = [None, [], {"data": []}, ["not a row"]]
        for answer in answers:
            with self.subTest(answer=answer):
                api.maxmet = answer
                NOT_SERVED.clear()
                self.assertEqual(
                    client.get_max_metrics_range(DAY, DAY), [{"from": "sdk"}]
                )
        # ... and once known not to be served it is not asked again (no paced request).
        api.maxmet = None
        NOT_SERVED.clear()
        client.get_max_metrics_range(DAY, DAY)
        self.assertIn("get_max_metrics_range", NOT_SERVED)
        asked = len(api.data_paths())
        self.assertEqual(client.get_max_metrics_range(DAY, DAY), [{"from": "sdk"}])
        self.assertEqual(len(api.data_paths()), asked)
        NOT_SERVED.clear()
        # ... a rate limit does not (the ladder handles it) ...
        api.maxmet = [row]
        limited = provider_http.ProviderHTTPError("garmin", "rate_limited", 429)
        with (
            mock.patch.object(
                client.personal, "get_max_metrics_range", side_effect=limited
            ),
            self.assertRaises(provider_http.ProviderHTTPError),
        ):
            client.get_max_metrics_range(DAY, DAY)
        # ... and without an SDK "not served" raises once, then the method is absent,
        # so a read never mistakes it for "no rows" (a refresh would prune the stored).
        api.maxmet = None
        NOT_SERVED.clear()
        personal_only = GarminTransportClient(_client(api), None)
        with self.assertRaises(provider_http.ProviderHTTPError):
            personal_only.get_max_metrics_range(DAY, DAY)
        self.assertIsNone(getattr(personal_only, "get_max_metrics_range", None))
        self.assertIsNotNone(getattr(client, "get_max_metrics_range", None))
        self.assertEqual(
            GarminTransportClient(None, sdk).get_max_metrics_range(DAY, DAY),
            [{"from": "sdk"}],
        )

    def test_personal_requests_keep_a_second_apart_and_the_ranges_stay_in_the_caps(
        self,
    ) -> None:
        # #4765: Garmin publishes no rate; one request a second is our choice. The caps
        # are the Personal API's per request (client guides); the app stays below them.
        from backend.providers import garmin_personal
        from backend.providers.garmin_personal import RequestPacer
        from backend.sync.windows import split_date_windows

        clock = [0.0]
        slept: list[float] = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            clock[0] += seconds

        pacer = RequestPacer(1.0, lambda: clock[0], sleep)
        client = GarminPersonalClient(
            SYNTHETIC_KEY, opener=FakePersonalApi(), pacer=pacer, clock=lambda: 1_000.0
        )
        client.get_user_summary(DAY)
        client.get_heart_rates(DAY)
        # The key exchange and three reads: every request after the first waits.
        self.assertEqual(slept, [1.0, 1.0])
        clock[0] += 5
        client.get_user_summary(DAY)
        self.assertEqual(slept, [1.0, 1.0])
        self.assertEqual(garmin_personal.REQUEST_INTERVAL_SECONDS, 1.0)

        caps = {
            "sleep": (garmin_personal.SLEEP_RANGE_DAYS, 31),
            "daily summaries": (garmin_personal.DAILY_SUMMARY_RANGE_DAYS, 31),
            "body battery": (garmin_personal.BODY_BATTERY_RANGE_DAYS, 31),
            "HRV": (garmin_personal.HRV_RANGE_DAYS, 365),
            "weight": (garmin_personal.WEIGHT_RANGE_DAYS, 365),
        }
        for name, (used, published) in caps.items():
            with self.subTest(range=name):
                self.assertEqual(used, published)
        windows = split_date_windows(
            -1,
            end_date=date(2026, 11, 3),
            earliest_date=date(2000, 1, 1),
            chunk_days=90,
            all_days=-1,
        )
        self.assertTrue(all((end - start).days + 1 <= 90 for start, end in windows))
        with self.assertRaises(ValueError):
            client.get_hrv_data_range("2025-01-01", "2026-11-03")
        with self.assertRaises(ValueError):
            client.get_weigh_ins("2025-01-01", "2026-11-03")

    def test_heart_rate_zones_use_the_personal_api_when_a_key_exists(self) -> None:
        api = FakePersonalApi()
        sdk = FakeSdk()

        zones = GarminTransportClient(_client(api), sdk).get_heart_rate_zones()

        self.assertEqual(zones, _personal_heart_rate_zones())
        self.assertEqual(api.data_paths(), ["/biometric-service/heartRateZones/v2"])
        self.assertEqual(sdk.calls, [])

    def test_sdk_only_families_stay_on_the_sdk_with_a_key(self) -> None:
        sdk = FakeSdk()
        client = GarminTransportClient(_client(FakePersonalApi()), sdk)

        for name in sorted(SDK_ONLY_METHODS):
            with self.subTest(name=name):
                self.assertEqual(getattr(client, name), getattr(sdk, name))

    def test_sdk_only_names_are_the_collector_calls_and_not_personal(self) -> None:
        collector = (
            Path(__file__).resolve().parents[1] / "backend/providers/garmin.py"
        ).read_text(encoding="utf-8")

        self.assertFalse(SDK_ONLY_METHODS & PERSONAL_METHODS)
        for name in sorted(SDK_ONLY_METHODS | {"get_heart_rate_zones"}):
            with self.subTest(name=name):
                self.assertRegex(collector, rf"\b{name}\b")

    def test_without_the_sdk_its_families_are_absent(self) -> None:
        client = GarminTransportClient(_client(FakePersonalApi()), None)

        self.assertIsNone(getattr(client, "get_training_readiness", None))
        self.assertIsNone(getattr(client, "get_activity_splits", None))
        self.assertEqual(client.login("synthetic"), (None, None))

    def test_without_a_key_every_family_uses_the_sdk(self) -> None:
        sdk = FakeSdk()
        client = GarminTransportClient(None, sdk)

        client.get_activities_by_date(DAY, DAY)
        client.get_heart_rate_zones()

        self.assertEqual(sdk.calls, ["get_activities_by_date", "get_heart_rate_zones"])


def _external_call(_service: str, _operation: str, call: Any, _details: Any) -> Any:
    return call()


class PersonalOnlyCollectionTests(unittest.TestCase):
    def test_personal_key_alone_syncs_every_personal_family_without_errors(
        self,
    ) -> None:
        from backend.providers.garmin_personal import NOT_SERVED

        NOT_SERVED.clear()
        self.addCleanup(NOT_SERVED.clear)
        api = FakePersonalApi()
        client = GarminTransportClient(_client(api), None)
        day = date.fromisoformat(DAY)

        payload = collect_garmin_data(
            client,
            [(day, day)],
            start=day,
            today=day,
            synced_at="2026-11-06T08:00:00Z",
            external_call=_external_call,
            redact=str,
            options=GarminCollectionOptions(),
        )

        # A Personal API without the VO2max endpoint answers 404 once; the source is
        # then absent (never an empty answer that a refresh would prune with).
        self.assertEqual(
            [error["source"] for error in payload["errors"]], ["max_metrics"]
        )
        self.assertNotIn("max_metrics", payload)
        self.assertEqual([row["activityId"] for row in payload["activities"]], [900001])
        self.assertEqual(
            payload["activity_ratings"],
            [
                {
                    "activityId": "900001",
                    "startTimeLocal": f"{DAY} 11:47:18",
                    "directWorkoutRpe": 60,
                    "directWorkoutFeel": 75,
                    "minHR": 97,
                }
            ],
        )
        self.assertEqual(
            payload["sleep"], [{"calendarDate": DAY, "dailySleepDTO": _flat_sleep()}]
        )
        self.assertEqual(payload["hrv"][0]["lastNightAvg"], 57)
        self.assertEqual(payload["daily_stats"][0]["calendarDate"], DAY)
        self.assertEqual(payload["resting_hr"][0]["restingHeartRate"], 45)
        self.assertIn("dailyWeightSummaries", payload["weight"])
        self.assertEqual(payload["heart_rate_zones"], _personal_heart_rate_zones())
        for absent in (
            "readiness",
            "race_predictions",
            "training_status",
        ):
            self.assertNotIn(absent, payload)

    def test_activity_detail_without_the_sdk_is_complete_with_its_details(self) -> None:
        client = GarminTransportClient(_client(FakePersonalApi()), None)

        detail = collect_garmin_activity_detail(
            client, "900001", external_call=_external_call, redact=str, workouts=True
        )

        self.assertEqual(set(detail), {"activity_id", "details", "workouts", "fit"})
        self.assertEqual(detail["fit"], _FIT)
        # The workouts the activity ran (#4797); a 404 answers None, never an error.
        self.assertEqual(
            detail["workouts"], [{"workoutId": 77, "workoutName": "Synthetic tempo"}]
        )
        self.assertIsNone(_client(FakePersonalApi()).get_activity_workouts("900002"))
        # Another failure of the optional workouts is no answer, never incomplete.
        failing = FakePersonalApi()
        failing.workouts_error = 500
        detail = collect_garmin_activity_detail(
            GarminTransportClient(_client(failing), None),
            "900001",
            external_call=_external_call,
            redact=str,
            workouts=True,
        )
        self.assertEqual(set(detail), {"activity_id", "details", "fit"})

    def test_activity_detail_with_only_the_sdk_reads_no_fit(self) -> None:
        sdk = FakeSdk()
        client = GarminTransportClient(None, sdk)

        self.assertIsNone(getattr(client, "download_activity_fit", None))


# The raw reads of the once-a-day set (#4800): section, method, call arguments, paths.
RAW_READS = (
    ("hrv_readings", "get_hrv_night", (DAY,), [f"/hrv-service/hrv/{DAY}"]),
    (
        "spo2_acclimation",
        "get_spo2_acclimation",
        (DAY,),
        [f"/wellness-service/wellness/daily/spo2acclimation/{DAY}"],
    ),
    (
        "user_settings",
        "get_profile_settings",
        (),
        ["/userprofile-service/userprofile/settings"],
    ),
    (
        "fitness_age",
        "get_fitness_age",
        (DAY,),
        [f"/fitnessage-service/fitnessage/v2/{DAY}"],
    ),
    (
        "weight_goal",
        "get_weight_goal",
        (DAY, DAY),
        [f"/goal-service/goal/user/effective/weightgoal/{DAY}/{DAY}"],
    ),
    (
        "wellness_activities",
        "get_wellness_activities",
        ("2026-10-28", DAY),
        [f"/wellnessactivity-service/activity/summary/range/2026-10-28/{DAY}"],
    ),
    # Yesterday's log: the first read of a day is in the morning.
    (
        "food_logs",
        "get_food_logs",
        ("2026-11-02",),
        ["/nutrition-service/food/logs/2026-11-02"],
    ),
    (
        "menstrual_cycle",
        "get_menstrual_cycle",
        (DAY,),
        [
            f"/periodichealth-service/menstrualcycle/summary/{DAY}",
            f"/periodichealth-service/menstrualcycle/dayview/{DAY}",
        ],
    ),
)
PERSONAL_SECTIONS = [section for section, *_rest in RAW_READS]
RAW_PATHS = [path for *_head, paths in RAW_READS for path in paths]
RAW_VALUE = 7654321


def _answer_raw(api: FakePersonalApi, *, unanswered: tuple[str, ...] = ()) -> None:
    """Synthetic answers for every raw read except the sections left unanswered."""
    for section, _method, _args, paths in RAW_READS:
        for path in paths:
            if section not in unanswered:
                api.raw[path] = {"sampleKey": RAW_VALUE, "rows": [{"inner": "x"}]}


def _collect_raw(
    client: Any, options: GarminCollectionOptions | None = None, day: str = DAY
) -> dict[str, Any]:
    return collect_garmin_data(
        client,
        [(date.fromisoformat(day), date.fromisoformat(day))],
        start=date.fromisoformat(day),
        today=date.fromisoformat(day),
        synced_at="2026-11-06T08:00:00Z",
        external_call=_external_call,
        redact=str,
        options=options or GarminCollectionOptions(),
    )


class RawDailyReadTests(unittest.TestCase):
    def setUp(self) -> None:
        # A run's 404 on the VO2max endpoint is remembered process-wide.
        NOT_SERVED.clear()
        self.addCleanup(NOT_SERVED.clear)

    def test_each_read_has_its_path_goes_through_personal_and_is_counted(self) -> None:
        api = FakePersonalApi()
        _answer_raw(api)
        calls: list[tuple[str, str]] = []
        personal = GarminPersonalClient(
            SYNTHETIC_KEY,
            opener=api,
            clock=lambda: 1_000.0,
            on_call=lambda transport, name: calls.append((transport, name)),
        )
        client = GarminTransportClient(personal, None)

        for _section, method, args, _paths in RAW_READS:
            self.assertIn(method, PERSONAL_METHODS)
            getattr(client, method)(*args)

        self.assertEqual(api.data_paths(), RAW_PATHS)
        # One request per path, counted under its method; the cycle makes two.
        self.assertEqual(
            calls,
            [("personal", "api_key_exchange")]
            + [
                ("personal", method)
                for _section, method, _args, paths in RAW_READS
                for _path in paths
            ],
        )
        self.assertTrue(all(not path.count("?") for path in api.data_paths()))

    def test_a_404_is_no_answer_and_no_other_failure_is_hidden(self) -> None:
        api = FakePersonalApi()
        client = _client(api)
        for _section, method, args, _paths in RAW_READS:
            self.assertIsNone(getattr(client, method)(*args))
        api.failing[RAW_PATHS[0]] = 500
        with self.assertRaises(provider_http.ProviderHTTPError):
            client.get_hrv_night(DAY)

    def test_the_sections_are_registered_as_latest_answers_of_the_daily_set(
        self,
    ) -> None:
        personal = [family for family in FAMILIES if not family.sdk]
        self.assertEqual([family.section for family in personal], PERSONAL_SECTIONS)
        self.assertEqual(
            [family.method for family in personal],
            [method for _section, method, *_rest in RAW_READS],
        )
        # The Personal families come first, then the SDK ones (#4801).
        self.assertEqual(list(FAMILIES[: len(personal)]), personal)
        for section in FAMILY_SECTIONS:
            # The hand-logged stress is mapped, so it accumulates by day.
            self.assertIn(
                section,
                MERGE_SECTIONS if section == "manual_stress" else REPLACE_SECTIONS,
            )
            self.assertIn(section, GARMIN_DAILY_METRIC_SOURCES)

    def test_a_daily_run_reads_the_families_and_keeps_only_real_answers(self) -> None:
        api = FakePersonalApi()
        _answer_raw(api, unanswered=("user_settings",))
        api.raw[RAW_READS[6][3][0]] = []
        # A date shell is no answer either (Gitar on #4817).
        api.raw[RAW_READS[0][3][0]] = {"calendarDate": DAY, "hrvReadings": [{}]}
        empty = ("user_settings", "food_logs", RAW_READS[0][0])
        client = GarminTransportClient(_client(api), None)

        payload = _collect_raw(client)

        self.assertEqual(api.data_paths().count(RAW_PATHS[0]), 1)
        self.assertLessEqual(set(RAW_PATHS), set(api.data_paths()))
        # The families come last, after every read the app maps (#4800).
        self.assertEqual(api.data_paths()[-len(RAW_PATHS) :], RAW_PATHS)
        # Only the max metrics endpoint fails here, as without the families.
        self.assertEqual(
            [error["source"] for error in payload["errors"]], ["max_metrics"]
        )
        for section in PERSONAL_SECTIONS:
            if section in empty:
                self.assertNotIn(section, payload)
            else:
                self.assertEqual(
                    payload[section]["sampleKey"]
                    if section != "menstrual_cycle"
                    else payload[section]["summary"]["sampleKey"],
                    RAW_VALUE,
                )
        self.assertEqual(
            payload["provider_sync"]["daily_families"],
            {
                section: {
                    "empty": int(section in empty),
                    "on": DAY,
                }
                for section in PERSONAL_SECTIONS
            },
        )

    def test_a_failed_family_is_logged_and_counted_but_never_fails_the_run(
        self,
    ) -> None:
        api = FakePersonalApi()
        _answer_raw(api)
        api.maxmet = [{"generic": {"calendarDate": DAY, "vo2MaxPreciseValue": 54.3}}]
        api.failing[RAW_PATHS[0]] = 500
        warnings: list[tuple[str, str]] = []

        payload = collect_garmin_data(
            GarminTransportClient(_client(api), None),
            [(date.fromisoformat(DAY), date.fromisoformat(DAY))],
            start=date.fromisoformat(DAY),
            today=date.fromisoformat(DAY),
            synced_at="2026-11-06T08:00:00Z",
            external_call=_external_call,
            redact=str,
            warn=lambda source, message, _exc: warnings.append((source, message)),
            options=GarminCollectionOptions(),
        )

        # No error of the run: it stays complete, so its cursor advances.
        self.assertEqual(payload["errors"], [])
        self.assertTrue(collection_complete(payload))
        self.assertEqual(warnings, [("hrv_readings", "Garmin raw read failed")])
        self.assertNotIn("hrv_readings", payload)
        self.assertEqual(payload["fitness_age"]["sampleKey"], RAW_VALUE)
        # The count of failed reads in a row and the day of the attempt, so it is
        # read again tomorrow, not on every run of today (Gitar, #4817).
        self.assertEqual(
            payload["provider_sync"]["daily_families"]["hrv_readings"],
            {"on": "2026-11-03", "failed": 1},
        )
        self.assertNotIn("daily_metrics_retry", payload["provider_sync"])

    def test_a_rate_limited_family_is_an_error_of_the_run(self) -> None:
        api = FakePersonalApi()
        _answer_raw(api)
        api.failing[RAW_PATHS[0]] = 429
        payload = _collect_raw(GarminTransportClient(_client(api), None))

        self.assertIn(
            ("hrv_readings", "rate_limited"),
            [(e["source"], e.get("error_code")) for e in payload["errors"]],
        )

    def test_a_family_is_read_once_a_day_and_a_failed_one_the_next_day(self) -> None:
        api = FakePersonalApi()
        _answer_raw(api)
        api.failing[RAW_PATHS[0]] = 500
        client = GarminTransportClient(_client(api), None)
        day = date.fromisoformat(DAY)

        def read(state: dict[str, Any], on: date = day) -> dict[str, Any]:
            return collect_daily_families(
                client,
                on,
                {},
                state,
                _external_call,
                lambda *_args: None,
                None,
                daily=True,
                current=True,
            )["daily_families"]

        state = read({})
        self.assertEqual(len(api.data_paths()), len(RAW_PATHS))
        self.assertEqual(state["hrv_readings"], {"on": DAY, "failed": 1})
        # The same day again: nothing is asked, the failed family neither.
        del api.failing[RAW_PATHS[0]]
        state = read(state)
        self.assertEqual(len(api.data_paths()), len(RAW_PATHS))
        # The next day every family is read once, the failed one included.
        next_day = day + timedelta(days=1)
        state = read(state, next_day)
        self.assertEqual(len(api.data_paths()), 2 * len(RAW_PATHS))
        # (The fake answers only DAY's dated paths, so the dated reads count empty.)
        self.assertEqual(state["hrv_readings"]["on"], next_day.isoformat())
        self.assertNotIn("failed", state["hrv_readings"])

    def test_a_run_outside_the_daily_set_reads_none(self) -> None:
        api = FakePersonalApi()
        _answer_raw(api)
        client = GarminTransportClient(_client(api), None)

        payload = _collect_raw(
            client,
            GarminCollectionOptions(
                include_daily_metrics=False, known_activity_ids=frozenset({"900001"})
            ),
        )

        self.assertFalse(set(RAW_PATHS) & set(api.data_paths()))
        self.assertNotIn("daily_families", payload["provider_sync"])
        self.assertTrue(
            set(FAMILY_SECTIONS) <= set(payload["provider_sync"]["skipped_sources"])
        )
        # A new activity makes the run a daily one.
        _collect_raw(
            client,
            GarminCollectionOptions(
                include_daily_metrics=False, known_activity_ids=frozenset()
            ),
        )
        self.assertLessEqual(set(RAW_PATHS), set(api.data_paths()))

    def test_without_a_personal_key_none_is_read_and_the_sdk_is_not_logged_in(
        self,
    ) -> None:
        sdk = FakeSdk()
        for _section, method, _args, _paths in RAW_READS:
            # Even an SDK that has a method of that name is never asked.
            setattr(sdk, method, lambda *_a, name=method: sdk.calls.append(name))
        payload = _collect_raw(
            GarminTransportClient(None, sdk),
            GarminCollectionOptions(include_recovery=False),
        )

        self.assertNotIn("login", sdk.calls)
        self.assertFalse({method for _s, method, *_r in RAW_READS} & set(sdk.calls))
        self.assertFalse(set(FAMILY_SECTIONS) & set(payload))
        self.assertNotIn("daily_families", payload["provider_sync"])

    def test_seven_empty_days_skip_a_family_and_a_week_later_it_is_probed_once(
        self,
    ) -> None:
        api = FakePersonalApi()
        client = GarminTransportClient(_client(api), None)
        first = date.fromisoformat(DAY)
        state: dict[str, Any] = {}
        errors: list[str] = []

        def read(day: date) -> dict[str, Any]:
            payload: dict[str, Any] = {}
            return collect_daily_families(
                client,
                day,
                payload,
                state,
                _external_call,
                lambda source, _exc: errors.append(source),
                None,
                daily=True,
                current=True,
            )["daily_families"]

        for offset in range(EMPTY_DAYS_BEFORE_SKIP):
            # A second read of the same day asks nothing and counts no empty day.
            state = read(first + timedelta(days=offset))
            state = read(first + timedelta(days=offset))
        self.assertEqual({entry["empty"] for entry in state.values()}, {7})
        before = len(api.data_paths())
        self.assertEqual(before, 7 * len(RAW_PATHS))

        # Skipped from now on: no request on the following days up to the probe.
        for offset in range(EMPTY_DAYS_BEFORE_SKIP, EMPTY_DAYS_BEFORE_SKIP + 6):
            state = read(first + timedelta(days=offset))
        self.assertEqual(len(api.data_paths()), before)

        probe = first + timedelta(days=6 + REPROBE_AFTER_DAYS)
        state = read(probe)
        self.assertEqual(len(api.data_paths()), before + len(RAW_PATHS))
        self.assertEqual({entry["empty"] for entry in state.values()}, {8})
        # The probe restarts the week.
        read(probe + timedelta(days=1))
        self.assertEqual(len(api.data_paths()), before + len(RAW_PATHS))

        # An answer ends the skip at the next probe and clears the count.
        later = probe + timedelta(days=REPROBE_AFTER_DAYS)
        api.raw[f"/hrv-service/hrv/{later.isoformat()}"] = {"sampleKey": 1}
        state = read(later)
        self.assertEqual(state["hrv_readings"], {"empty": 0, "on": later.isoformat()})
        self.assertEqual(state["fitness_age"]["empty"], 9)
        self.assertEqual(errors, [])


SDK_VALUE = 8765432
SDK_DAY = "2031-04-05"
# The SDK reads of the daily set (#4801): section, method, the arguments of a run
# on DAY (2026-11-03: 28 days from 2026-10-07, 7 days from 2026-10-28).
SDK_READS = (
    ("health_status", "get_health_status", (DAY,)),
    ("stamina_curve", "get_stamina_curve_change", ("2026-10-07", DAY)),
    ("body_battery_message", "get_body_battery_message", ()),
    ("manual_stress", "get_manual_stress_levels", ("2026-10-28", DAY)),
    (
        "exercise_stats",
        "get_exercise_stats",
        ("2026-10-07", DAY, "daily", "strength_training"),
    ),
)
SDK_ANSWERS: dict[str, Any] = {
    "get_health_status": {"calendarDate": DAY, "metrics": [{"value": SDK_VALUE}]},
    "get_stamina_curve_change": {"latest": {"curve": [{"stamina": SDK_VALUE}]}},
    "get_body_battery_message": {"calendarDate": DAY, "deltaValue": SDK_VALUE},
    "get_manual_stress_levels": [
        {"calendarDate": "2026-11-02", "manualStressLevel": 40}
    ],
    "get_exercise_stats": [
        {
            "calendarDate": "2026-11-01",
            "exerciseSummaries": [{"category": "BENCH_PRESS", "totalSets": 3}],
        }
    ],
}


class GarminConnectNotFoundError(Exception):
    """Named like the SDK's 404 error, which the capability rules read by name."""


class RateLimitedError(Exception):
    status = 429


class RawSdk(FakeSdk):
    """The SDK's five daily reads of #4801: records each call and its arguments."""

    def __init__(
        self,
        answers: dict[str, Any] | None = None,
        failing: dict[str, Exception] | None = None,
    ) -> None:
        super().__init__()
        self.answers = {**SDK_ANSWERS, **(answers or {})}
        self.failing = failing or {}
        self.arguments: dict[str, tuple[Any, ...]] = {}

    def _read(self, name: str, *args: Any) -> Any:
        self.calls.append(name)
        self.arguments[name] = args
        if name in self.failing:
            raise self.failing[name]
        return self.answers[name]

    def get_health_status(self, *args: Any) -> Any:
        return self._read("get_health_status", *args)

    def get_stamina_curve_change(self, *args: Any) -> Any:
        return self._read("get_stamina_curve_change", *args)

    def get_body_battery_message(self, *args: Any) -> Any:
        return self._read("get_body_battery_message", *args)

    def get_manual_stress_levels(self, *args: Any) -> Any:
        return self._read("get_manual_stress_levels", *args)

    def get_exercise_stats(self, *args: Any) -> Any:
        return self._read("get_exercise_stats", *args)


class SdkDailyReadTests(unittest.TestCase):
    """The SDK reads join the day's SDK read; Personal first, no login for them (#4801)."""

    def setUp(self) -> None:
        NOT_SERVED.clear()
        self.addCleanup(NOT_SERVED.clear)
        self.log: list[tuple[str, str]] = []

    def transport(self, sdk: Any, *, login: Any = None) -> GarminTransportClient:
        api = FakePersonalApi()
        _answer_raw(api)
        personal = GarminPersonalClient(
            SYNTHETIC_KEY,
            opener=api,
            clock=lambda: 1_000.0,
            on_call=lambda transport, name: self.log.append((transport, name)),
        )
        return GarminTransportClient(
            personal,
            sdk,
            lambda transport, name: self.log.append((transport, name)),
            sdk_login=login,
        )

    def test_a_daily_run_reads_them_last_with_their_windows_counted_as_sdk_reads(
        self,
    ) -> None:
        sdk = RawSdk()

        payload = _collect_raw(self.transport(sdk))

        for section, method, arguments in SDK_READS:
            self.assertEqual(sdk.arguments[method], arguments)
            self.assertEqual(payload[section], SDK_ANSWERS[method])
        self.assertEqual(
            self.log[-5:], [("sdk", method) for _s, method, _a in SDK_READS]
        )
        self.assertEqual(
            [
                name
                for kind, name in self.log
                if kind == "sdk" and name in sdk.arguments
            ],
            [method for _s, method, _a in SDK_READS],
        )
        self.assertEqual(
            {
                section: state
                for section, state in payload["provider_sync"]["daily_families"].items()
                if section in {s for s, *_rest in SDK_READS}
            },
            {section: {"empty": 0, "on": DAY} for section, *_rest in SDK_READS},
        )

    def test_they_wait_for_a_daily_run_and_for_an_sdk_login(self) -> None:
        sdk = RawSdk()
        logins: list[bool] = []

        def login() -> RawSdk:
            logins.append(True)
            return sdk

        client = self.transport(sdk, login=login)
        client.sdk = None

        # A refresh outside the daily set neither logs the SDK in nor reads.
        payload = _collect_raw(
            client,
            GarminCollectionOptions(
                include_daily_metrics=False, known_activity_ids=frozenset({"900001"})
            ),
        )
        self.assertEqual((logins, sdk.calls), ([], []))
        self.assertFalse({s for s, *_rest in SDK_READS} & set(payload))

        # Without an SDK (no login set up) the Personal families still run.
        bare = self.transport(None)
        payload = _collect_raw(bare)
        self.assertEqual(sdk.calls, [])
        self.assertFalse({s for s, *_rest in SDK_READS} & set(payload))
        self.assertEqual(
            set(payload["provider_sync"]["daily_families"]), set(PERSONAL_SECTIONS)
        )

        # The day's SDK read logs in once and then reads them.
        _collect_raw(client)
        self.assertEqual(logins, [True])
        self.assertEqual(sdk.calls[-5:], [method for _s, method, _a in SDK_READS])

    def test_each_is_read_once_a_day(self) -> None:
        sdk = RawSdk()
        client = self.transport(sdk)
        day = date.fromisoformat(DAY)

        def read(state: dict[str, Any], on: date) -> dict[str, Any]:
            return collect_daily_families(
                client,
                on,
                {},
                state,
                _external_call,
                lambda *_args: None,
                None,
                daily=True,
                current=True,
            )["daily_families"]

        state = read({}, day)
        state = read(state, day)
        self.assertEqual(len(sdk.calls), 5)
        read(state, day + timedelta(days=1))
        self.assertEqual(len(sdk.calls), 10)

    def test_a_failure_never_fails_the_run_but_a_rate_limit_does(self) -> None:
        warnings: list[tuple[str, str]] = []
        sdk = RawSdk(failing={"get_health_status": RuntimeError("SYNTHETIC-SECRET")})

        payload = collect_garmin_data(
            self.transport(sdk),
            [(date.fromisoformat(DAY), date.fromisoformat(DAY))],
            start=date.fromisoformat(DAY),
            today=date.fromisoformat(DAY),
            synced_at="2026-11-06T08:00:00Z",
            external_call=_external_call,
            redact=str,
            warn=lambda source, message, _exc: warnings.append((source, message)),
            options=GarminCollectionOptions(),
        )

        self.assertEqual(
            [item for item in warnings if item[1] == "Garmin raw read failed"],
            [("health_status", "Garmin raw read failed")],
        )
        self.assertNotIn("health_status", payload)
        self.assertEqual(payload["exercise_stats"], SDK_ANSWERS["get_exercise_stats"])
        self.assertEqual(
            payload["provider_sync"]["daily_families"]["health_status"],
            {"on": DAY, "failed": 1},
        )
        self.assertNotIn("health_status", [e["source"] for e in payload["errors"]])

        limited = _collect_raw(
            self.transport(RawSdk(failing={"get_exercise_stats": RateLimitedError()}))
        )
        self.assertIn(
            ("exercise_stats", "rate_limited"),
            [(e["source"], e.get("error_code")) for e in limited["errors"]],
        )

    def test_an_sdk_404_or_an_empty_answer_counts_an_empty_day_and_skips_after_seven(
        self,
    ) -> None:
        sdk = RawSdk(
            answers={"get_manual_stress_levels": [], "get_body_battery_message": {}},
            failing={"get_health_status": GarminConnectNotFoundError()},
        )
        client = self.transport(sdk)
        state: dict[str, Any] = {}
        first = date.fromisoformat(DAY)
        for offset in range(EMPTY_DAYS_BEFORE_SKIP + 3):
            state = collect_daily_families(
                client,
                first + timedelta(days=offset),
                {},
                state,
                _external_call,
                lambda *_args: None,
                None,
                daily=True,
                current=True,
            )["daily_families"]

        for section in ("health_status", "manual_stress", "body_battery_message"):
            self.assertEqual(state[section]["empty"], EMPTY_DAYS_BEFORE_SKIP)
            self.assertNotIn("failed", state[section])
            method = {s: m for s, m, _a in SDK_READS}[section]
            # Read on each of the first 7 days, then skipped until its probe.
            self.assertEqual(sdk.calls.count(method), EMPTY_DAYS_BEFORE_SKIP)
        self.assertEqual(sdk.calls.count("get_exercise_stats"), 10)


class FitDownloadTests(unittest.TestCase):
    def test_fit_is_extracted_from_the_activity_archive(self) -> None:
        api = FakePersonalApi()

        self.assertEqual(_client(api).download_activity_fit("900001"), _FIT)
        download = [r for r in api.requests if r[1].startswith("/download-service/")]
        self.assertEqual(download[0][3]["accept"], "*/*")

    def test_activity_without_a_fit_file_has_no_fit_part(self) -> None:
        api = FakePersonalApi()
        client = _client(api)
        # 404 (no file) and a GPX upload are not failures of the detail fetch.
        self.assertIsNone(client.download_activity_fit("900002"))
        original = api.payload

        def gpx_upload(path: str, query: dict[str, list[str]]) -> Any:
            if path.startswith("/download-service/"):
                return _zip({"900001_ACTIVITY.gpx": b"<gpx/>"})
            return original(path, query)

        api.payload = gpx_upload  # type: ignore[method-assign]
        detail = collect_garmin_activity_detail(
            GarminTransportClient(client, None),
            "900001",
            external_call=_external_call,
            redact=str,
        )
        self.assertNotIn("errors", detail)
        self.assertIsNone(detail["fit"])

    def test_bare_fit_is_accepted_and_other_archives_are_rejected(self) -> None:
        self.assertEqual(fit_from_archive(_FIT), _FIT)
        for data in (_zip({"notes.txt": b"x"}), _zip({"a.fit": b"not fit"}), b"junk"):
            with (
                self.subTest(data=data[:8]),
                self.assertRaises(provider_http.ProviderInvalidResponse),
            ):
                fit_from_archive(data)


class TransportParityTests(unittest.TestCase):
    def test_one_activity_from_both_transports_maps_to_one_identity(self) -> None:
        sdk_row = {**_activity(), "vO2MaxValue": 55.0, "timeZoneId": 124}
        personal_row = _activity()
        retrieved = datetime(2026, 11, 6, tzinfo=UTC)
        zone = ZoneInfo("Europe/Berlin")

        sdk = map_garmin_activities([sdk_row], zone=zone, retrieved_at=retrieved)
        personal = map_garmin_activities(
            [personal_row], zone=zone, retrieved_at=retrieved
        )

        self.assertEqual(
            {record.activity_id for record in sdk.records},
            {record.activity_id for record in personal.records},
        )
        self.assertEqual(record_identity(sdk_row), record_identity(personal_row))
        self.assertEqual(len(merge_records([personal_row], [sdk_row])), 1)

    def test_one_night_from_both_transports_is_stored_once(self) -> None:
        # The SDK morning read stores the night keyed by its date; the sleep id
        # differs on purpose and must not split the night.
        sdk_night = {"calendarDate": DAY, "dailySleepDTO": _flat_sleep(sleep_id=111)}
        personal_night = wrap_daily_sleep(_flat_sleep(sleep_id=222))

        self.assertEqual(record_identity(sdk_night), record_identity(personal_night))
        merged = merge_records([personal_night], [sdk_night])
        self.assertEqual(merged, [personal_night])

    def test_wrapped_personal_night_maps_sleep_duration_and_score(self) -> None:
        result = map_garmin_health(
            {"sleep": [wrap_daily_sleep(_flat_sleep())]},
            zone=ZoneInfo("Europe/Berlin"),
            retrieved_at=datetime(2026, 11, 6, tzinfo=UTC),
        )

        kinds = {
            observation.kind.value: observation.value.value
            for observation in result.records
        }
        self.assertEqual(kinds.get("sleep_duration"), 25440)
        self.assertEqual(kinds.get("sleep_score"), 84)


if __name__ == "__main__":
    unittest.main()


class RemoteReaderTransportTests(unittest.TestCase):
    """The reader keeps the Personal API families when the SDK login fails."""

    def _reader(self, factory: Any, **changes: Any) -> Any:
        from unittest.mock import Mock

        from support import make_config

        from backend.sync.garmin_service import GarminRemoteReader

        settings: dict[str, Any] = {
            "intervals_athlete_id": "",
            "data_retention_days": 30,
            "garmin_email": "athlete@example.invalid",
            "garmin_password": "synthetic",
            "garmin_tokenstore": "missing-tokenstore",
            "garmin_personal_api_key": SYNTHETIC_KEY,
        }
        config = make_config(**{**settings, **changes})
        return GarminRemoteReader(
            config,
            factory,
            Mock(),
            Mock(),
            lambda value: value,
            Mock(),
            lambda: "2026-11-06T08:00:00+00:00",
            lambda: date(2026, 11, 6),
            date(2000, 1, 1),
            90,
            -1,
        )

    def _factory(self, login: Any) -> Any:
        from unittest.mock import Mock

        sdk = Mock()
        sdk.login.side_effect = login
        factory = Mock()
        factory.available.return_value = True
        factory.create.return_value = sdk
        return factory

    def test_failed_sdk_login_keeps_the_personal_families(self) -> None:
        def fail(_argument: Any) -> Any:
            raise RuntimeError("synthetic SDK login failure")

        reader = self._reader(self._factory(fail))

        client, _argument = reader._authenticated_client(_external_call)

        self.assertIsNone(client.sdk)
        self.assertIsNotNone(client.personal)
        # #4765: a run without its SDK keeps the day's SDK read due.
        self.assertTrue(reader._sdk_unavailable(client))
        self.assertFalse(reader._sdk_unavailable(object()))

    def test_pending_mfa_keeps_the_personal_families(self) -> None:
        reader = self._reader(self._factory(lambda _argument: ("needs_mfa", {})))

        client, _argument = reader._authenticated_client(_external_call)

        self.assertIsNone(client.sdk)

    def test_cancellation_during_sdk_login_still_stops(self) -> None:
        from backend.errors import AppError

        def cancel(_argument: Any) -> Any:
            raise AppError(499, "cancelled", reason="chat_cancelled")

        reader = self._reader(self._factory(cancel))

        with self.assertRaises(AppError):
            reader._authenticated_client(_external_call)

    def test_key_only_needs_no_sdk_login(self) -> None:
        factory = self._factory(lambda _argument: (None, None))
        reader = self._reader(factory, garmin_email="", garmin_password="")

        client, _argument = reader._authenticated_client(_external_call)

        self.assertTrue(reader.configured())
        self.assertIsNone(client.sdk)
        factory.create.assert_not_called()
        # No SDK is set up, so none is missing.
        self.assertFalse(reader._sdk_unavailable(client))

    def test_the_sdk_login_with_stored_tokens_makes_two_garmin_requests(self) -> None:
        # #4787, recorded against the pinned garminconnect: even with tokens at hand
        # login() reads the social profile and the user settings from Garmin.
        from garminconnect import Garmin

        sdk = Garmin("a@example.invalid", "synthetic", return_on_mfa=True)
        paths: list[str] = []

        def connectapi(path: str, **_kwargs: Any) -> dict[str, Any]:
            paths.append(path)
            if "socialProfile" in path:
                return {"displayName": "x", "fullName": "y", "profileId": 1}
            return {"userData": {"measurementSystem": "metric"}}

        with (
            mock.patch.object(sdk.client, "loads"),
            mock.patch.object(sdk.client, "di_refresh_token", None),
            mock.patch.object(sdk.client, "connectapi", connectapi),
        ):
            self.assertEqual(sdk.login('{"synthetic": true}'), (None, None))
        self.assertEqual(
            paths,
            [
                "/userprofile-service/socialProfile",
                "/userprofile-service/userprofile/user-settings",
            ],
        )

    def test_the_sdk_logs_in_only_when_a_read_needs_it(self) -> None:
        # #4787: a lazy transport connects once, on ensure_sdk.
        factory = self._factory(lambda _argument: (None, None))
        reader = self._reader(factory)

        client, _argument = reader._authenticated_client(_external_call, lazy=True)

        self.assertIsNone(client.sdk)
        factory.create.assert_not_called()
        # A login nothing asked for is no failed login (no retry state is set).
        self.assertTrue(client.sdk_login_pending)
        self.assertFalse(reader._sdk_unavailable(client))
        client.ensure_sdk()
        client.ensure_sdk()
        self.assertFalse(client.sdk_login_pending)
        self.assertIs(client.sdk, factory.create.return_value)
        factory.create.assert_called_once()
        # A login that was tried and left no SDK is one.
        with mock.patch.object(reader, "_login_sdk", return_value=None):
            failed, _argument = reader._authenticated_client(_external_call, lazy=True)
            failed.ensure_sdk()
        self.assertTrue(reader._sdk_unavailable(failed))
        # An eager client (activity details, writes) logs in at once, as before.
        factory.create.reset_mock()
        eager, _argument = reader._authenticated_client(_external_call)
        self.assertIsNotNone(eager.sdk)
        factory.create.assert_called_once()


class FitCapabilityTests(unittest.TestCase):
    def test_a_personal_only_transport_asks_for_no_sdk_part(self) -> None:
        asked: list[str] = []

        def allowed(capability: str) -> bool:
            asked.append(capability)
            return True

        detail = collect_garmin_activity_detail(
            GarminTransportClient(_client(FakePersonalApi()), None),
            "900001",
            external_call=_external_call,
            redact=str,
            capability_allowed=allowed,
        )

        self.assertEqual(asked, ["activity_details", "activity_fit"])
        self.assertIn("details", detail)
        self.assertNotIn("skipped", detail)

    def test_a_paused_fit_part_does_not_gate_the_other_detail_parts(self) -> None:
        from backend.sync.garmin_activity_details import DETAIL_CAPABILITIES

        self.assertNotIn("activity_fit", DETAIL_CAPABILITIES)
        self.assertEqual(DETAIL_CAPABILITIES, ("activity_details",))
        detail = collect_garmin_activity_detail(
            GarminTransportClient(_client(FakePersonalApi()), None),
            "900001",
            external_call=_external_call,
            redact=str,
            capability_allowed=lambda capability: capability != "activity_fit",
        )
        self.assertIn("details", detail)
        self.assertEqual(detail["skipped"], ["activity_fit"])
