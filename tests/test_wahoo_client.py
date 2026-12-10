"""Wahoo transport with a mocked HTTP callable: user read, weight write, refresh, failures."""

from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from backend.errors import AppError
from backend.providers.wahoo_client import (
    WahooClient,
    WahooReconnectRequiredError,
    WahooRetryableError,
)

ACCESS = "access-token-SENTINEL"
REFRESHED = "refreshed-token-SENTINEL"


def upstream(status: int, retry_after: int | None = None) -> AppError:
    return AppError(
        502,
        "Upstream failed",
        reason="upstream_rejected",
        upstream_status=status,
        retry_after_seconds=retry_after,
    )


class ClientCase(unittest.TestCase):
    def setUp(self) -> None:
        self.request = Mock()
        self.refresh = Mock(return_value=REFRESHED)
        self.invalidate = Mock()
        self.client = WahooClient(
            request=self.request,
            access_token=lambda: ACCESS,
            refresh_access_token=self.refresh,
            invalidate_access_token=self.invalidate,
        )

    def assertSecretFree(self, error: BaseException) -> None:
        text = f"{error!s} {error!r} {vars(error)!r}"
        for secret in (ACCESS, REFRESHED):
            self.assertNotIn(secret, text)

    def query(self, call: Any) -> dict[str, list[str]]:
        return parse_qs(urlsplit(call.args[1]).query)


class TokenRefreshTests(ClientCase):
    def test_a_401_refreshes_once_and_retries_with_the_new_token(self) -> None:
        self.request.side_effect = [upstream(401), {"id": 3}]

        self.assertEqual({"id": 3}, self.client.user())

        self.refresh.assert_called_once_with(ACCESS)
        headers = [call.kwargs["headers"] for call in self.request.call_args_list]
        self.assertEqual(
            [
                {"Authorization": f"Bearer {ACCESS}"},
                {"Authorization": f"Bearer {REFRESHED}"},
            ],
            headers,
        )

    def test_a_second_401_requires_reconnecting(self) -> None:
        self.request.side_effect = [upstream(401), upstream(401)]

        with self.assertRaises(WahooReconnectRequiredError) as raised:
            self.client.user()

        self.assertEqual(409, raised.exception.status)
        self.assertEqual("wahoo_reconnect_required", raised.exception.reason)
        self.assertEqual(1, self.refresh.call_count)
        self.invalidate.assert_called_once_with(REFRESHED)
        self.assertSecretFree(raised.exception)

    def test_a_rejected_refresh_surfaces_the_connection_error(self) -> None:
        self.refresh.side_effect = WahooReconnectRequiredError()
        self.request.side_effect = [upstream(401)]

        with self.assertRaises(WahooReconnectRequiredError):
            self.client.user()

        self.assertEqual(1, self.request.call_count)

    def test_a_server_error_after_the_refresh_is_retryable(self) -> None:
        self.request.side_effect = [upstream(401), upstream(502)]

        with self.assertRaises(WahooRetryableError):
            self.client.user()


class FailureTests(ClientCase):
    def test_rate_limit_is_retryable_with_the_retry_after_hint(self) -> None:
        self.request.side_effect = upstream(429, retry_after=17)

        with self.assertRaises(WahooRetryableError) as raised:
            self.client.user()

        error = raised.exception
        self.assertEqual(429, error.status)
        self.assertEqual("wahoo_rate_limited", error.reason)
        self.assertEqual(17, error.retry_after_seconds)
        self.assertSecretFree(error)
        self.refresh.assert_not_called()

    def test_timeouts_and_server_errors_are_retryable(self) -> None:
        for status in (408, 500, 502, 503, 504):
            with self.subTest(status=status):
                self.request.side_effect = upstream(status)
                with self.assertRaises(WahooRetryableError) as raised:
                    self.client.user()
                self.assertEqual(503, raised.exception.status)
                self.assertEqual("wahoo_unavailable", raised.exception.reason)
                self.assertEqual(status, raised.exception.upstream_status)

    def test_other_rejections_are_content_free_and_not_retried(self) -> None:
        for status in (400, 403, 404):
            with self.subTest(status=status):
                self.request.side_effect = upstream(status)
                with self.assertRaises(AppError) as raised:
                    self.client.user()
                self.assertNotIsInstance(raised.exception, WahooRetryableError)
                self.assertEqual("wahoo_request_rejected", raised.exception.reason)
                self.assertNotIn("Upstream failed", raised.exception.message)
                self.assertSecretFree(raised.exception)

    def test_no_log_records_are_emitted_and_no_token_is_in_the_url(self) -> None:
        self.request.side_effect = [upstream(401), {"id": 3}]

        with self.assertNoLogs(level="DEBUG"):
            self.client.user()

        for call in self.request.call_args_list:
            self.assertNotIn(ACCESS, call.args[1])
            self.assertNotIn(REFRESHED, call.args[1])


class SingleReadTests(ClientCase):
    def test_user_read_and_weight_write_use_the_user_path(self) -> None:
        self.request.side_effect = [{"id": 3}, {}]

        self.assertEqual({"id": 3}, self.client.user())
        self.client.update_user_weight(81.25)

        reads, writes = self.request.call_args_list
        self.assertEqual("GET", reads.args[0])
        self.assertTrue(reads.args[1].endswith("/v1/user"))
        self.assertEqual("PUT", writes.args[0])
        self.assertTrue(writes.args[1].endswith("/v1/user"))
        self.assertEqual(b"user%5Bweight%5D=81.2", writes.kwargs["raw_body"])

    def test_a_non_object_response_is_invalid(self) -> None:
        self.request.side_effect = [[], "text"]

        for _ in range(2):
            with self.assertRaises(AppError):
                self.client.user()


if __name__ == "__main__":
    unittest.main()
