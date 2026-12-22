"""Garmin Personal API transport and per-read routing with a mocked HTTP opener.

The payloads are small synthetic shapes derived from the sanitized Personal API
probe (2026-11-06): ``data`` daily summaries, ``dailyWeightSummaries`` and activity
list entries. No real account, key or token is used.
"""

from __future__ import annotations

import io
import json
import unittest
from datetime import UTC, date, datetime
from email.message import Message
from typing import Any
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

from backend.providers import http as provider_http
from backend.providers.garmin_personal import (
    PERSONAL_BASE_URL,
    TOKEN_PATH,
    CountedWrites,
    GarminPersonalClient,
    GarminTransportClient,
    RequestPacer,
)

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


class _Response(io.BytesIO):
    status = 200


class FakePersonalApi:
    """Answer Personal API paths from synthetic payloads and record the requests."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, list[str]], dict[str, str]]] = []
        self.tokens = iter(_token(f"t{index}") for index in range(1, 100))
        self.reject_bearer: set[str] = set()
        self.activities = [_activity()]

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
        return _Response(json.dumps(payload).encode())

    def payload(self, path: str, query: dict[str, list[str]]) -> Any:
        if path == "/activitylist-service/activities/search/activities":
            start = int(query["start"][0])
            return self.activities if start == 0 else []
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
        if path.startswith("/weight-service/weight/range/"):
            return {
                "dailyWeightSummaries": [
                    {
                        "summaryDate": DAY,
                        "latestWeight": {"weight": 75000.0, "calendarDate": DAY},
                    }
                ]
            }
        if path.startswith(("/sleep-service/", "/hrv-service/", "/metrics-service/")):
            return {"calendarDate": DAY}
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


class FakeSdk:
    """The unofficial SDK surface: records which methods were called."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def login(self, tokenstore: str | None = None) -> tuple[Any, Any]:
        self.calls.append("login")
        return None, None

    def get_activities_by_date(self, *_args: Any) -> list[dict[str, Any]]:
        self.calls.append("get_activities_by_date")
        return [_activity()]

    def get_user_profile(self) -> dict[str, Any]:
        self.calls.append("get_user_profile")
        return {}


class PersonalClientTests(unittest.TestCase):
    def test_key_is_exchanged_once_and_sent_only_to_the_token_path(self) -> None:
        api = FakePersonalApi()
        client = _client(api)

        client.get_user_summary(DAY)
        client.get_weigh_ins(DAY, DAY)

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
        client.get_daily_summaries(DAY, DAY)
        client.get_user_summary(DAY)
        client.get_weigh_ins(DAY, DAY)
        # The Garmin mirror's reads (#5132), Personal API paths of Garmin's spec.
        client.get_daily_sleep(DAY)
        client.get_hrv_range(DAY, "2026-11-05")
        client.get_max_metrics_range(DAY, "2026-11-05")

        self.assertEqual(
            api.data_paths(),
            [
                "/activitylist-service/activities/search/activities",
                "/activitylist-service/activities/search/activities",
                "/usersummary-service/v2/dailysummaries",
                "/usersummary-service/usersummary/daily",
                f"/weight-service/weight/range/{DAY}/{DAY}",
                "/sleep-service/sleep/dailySleep",
                f"/hrv-service/hrv/daily/{DAY}/2026-11-05",
                f"/metrics-service/metrics/maxmet/daily/{DAY}/2026-11-05",
            ],
        )
        self.assertEqual({"date": [DAY]}, api.requests[-3][2])
        self.assertEqual(PERSONAL_BASE_URL, "https://personal.connectapi.garmin.com")

    def test_ranges_are_split_into_the_personal_api_day_limits(self) -> None:
        api = FakePersonalApi()
        client = _client(api)

        summaries = client.get_daily_summaries("2026-01-01", "2026-03-01")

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


class TransportRoutingTests(unittest.TestCase):
    def test_personal_families_use_the_personal_api_and_others_the_sdk(self) -> None:
        api = FakePersonalApi()
        sdk = FakeSdk()
        client = GarminTransportClient(_client(api), sdk)

        client.get_activities_by_date(DAY, DAY)
        client.get_user_profile()

        self.assertEqual(sdk.calls, ["get_user_profile"])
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
        client.get_user_profile()
        client.get_user_profile()

        self.assertEqual(
            calls,
            [
                # One request per HTTP call, the key exchange first, the list as pages.
                ("personal", "api_key_exchange"),
                ("personal", "get_activities_by_date"),
                ("personal", "get_activities_by_date"),
                ("personal", "get_user_summary"),
                ("sdk", "get_user_profile"),
                ("sdk", "get_user_profile"),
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
        paced_client.get_user_profile()
        paced_client.get_user_profile()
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
        client.get_weigh_ins(DAY, DAY)
        # The key exchange and two reads: every request after the first waits.
        self.assertEqual(slept, [1.0, 1.0])
        clock[0] += 5
        client.get_user_summary(DAY)
        self.assertEqual(slept, [1.0, 1.0])
        self.assertEqual(garmin_personal.REQUEST_INTERVAL_SECONDS, 1.0)

        caps = {
            "daily summaries": (garmin_personal.DAILY_SUMMARY_RANGE_DAYS, 31),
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
            client.get_weigh_ins("2025-01-01", "2026-11-03")

    def test_sdk_only_families_stay_on_the_sdk_with_a_key(self) -> None:
        sdk = FakeSdk()
        client = GarminTransportClient(_client(FakePersonalApi()), sdk)

        self.assertEqual(client.get_user_profile, sdk.get_user_profile)

    def test_without_the_sdk_its_families_are_absent(self) -> None:
        client = GarminTransportClient(_client(FakePersonalApi()), None)

        self.assertIsNone(getattr(client, "get_user_profile", None))
        self.assertEqual(client.login("synthetic"), (None, None))

    def test_without_a_key_every_family_uses_the_sdk(self) -> None:
        sdk = FakeSdk()
        client = GarminTransportClient(None, sdk)

        client.get_activities_by_date(DAY, DAY)
        client.get_user_profile()

        self.assertEqual(sdk.calls, ["get_activities_by_date", "get_user_profile"])


def _external_call(_service: str, _operation: str, call: Any, _details: Any) -> Any:
    return call()


class RemoteReaderTransportTests(unittest.TestCase):
    """The reader reads through the Personal API with a key and the SDK without."""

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

    def test_a_key_reads_through_the_personal_api_without_an_sdk_login(self) -> None:
        factory = self._factory(lambda _argument: (None, None))
        reader = self._reader(factory)

        client, _argument = reader._authenticated_client(_external_call)

        self.assertIsNone(client.sdk)
        self.assertIsNotNone(client.personal)
        factory.create.assert_not_called()

    def test_without_a_key_the_sdk_logs_in_and_serves_the_reads(self) -> None:
        factory = self._factory(lambda _argument: (None, None))
        reader = self._reader(factory, garmin_personal_api_key="")

        client, _argument = reader._authenticated_client(_external_call)

        self.assertIsNone(client.personal)
        self.assertIs(client.sdk, factory.create.return_value)

    def test_without_a_key_a_failed_login_pending_mfa_and_cancellation_stop(
        self,
    ) -> None:
        from backend.errors import AppError

        def cancel(_argument: Any) -> Any:
            raise AppError(499, "cancelled", reason="chat_cancelled")

        def broken(_argument: Any) -> Any:
            raise RuntimeError("synthetic")

        def pending_mfa(_argument: Any) -> Any:
            return ("needs_mfa", {})

        for login in (cancel, pending_mfa, broken):
            with self.subTest(login=login):
                reader = self._reader(self._factory(login), garmin_personal_api_key="")
                with self.assertRaises((AppError, RuntimeError)):
                    reader._authenticated_client(_external_call)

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


if __name__ == "__main__":
    unittest.main()
