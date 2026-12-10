"""Wahoo Cloud API transport.

Reads the connected user and writes the profile weight after an entered weight
changes (#3559). The bearer token comes from injected callables owned by the
connection use case, so this module never stores, logs or returns a token. Every
request goes through the shared JSON client, which applies the timeout and the
response size cap and records request shapes only. Provider payloads are never
copied into exceptions.

Failure contract:

* A 401 triggers one forced token refresh and one retry. A second 401, or a
  refresh the provider rejects, raises ``WahooReconnectRequiredError``.
* A 429, a 408 or a 5xx raises ``WahooRetryableError``.
* Any other rejection raises a content-free ``AppError``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, Final
from urllib.parse import urlencode

from backend.errors import AppError
from backend.providers.wahoo_oauth import WAHOO_API_BASE, WAHOO_SERVICE

USER_PATH: Final = "/v1/user"
# The scope that allows writing the profile weight (#3559).
USER_WRITE_SCOPE: Final = "user_write"
FORM_CONTENT_TYPE: Final = "application/x-www-form-urlencoded"
REQUEST_TIMEOUT_SECONDS: Final = 30

RECONNECT_REASON: Final = "wahoo_reconnect_required"
RECONNECT_MESSAGE: Final = (
    "Die Wahoo-Verbindung ist abgelaufen. Bitte Wahoo neu verbinden."
)
INVALID_RESPONSE_MESSAGE: Final = "Wahoo hat eine ungültige Antwort gesendet."
REJECTED_MESSAGE: Final = "Wahoo hat die Anfrage abgelehnt."
RETRYABLE_MESSAGE: Final = "Wahoo ist vorübergehend nicht erreichbar."
RATE_LIMITED_MESSAGE: Final = "Wahoo begrenzt die Anfragen vorübergehend."

_RETRYABLE_STATUSES: Final = frozenset({408, 429})

JsonRequest = Callable[..., Any]


class WahooReconnectRequiredError(AppError):
    """The Wahoo authorization is no longer usable and must be renewed."""

    def __init__(self) -> None:
        super().__init__(409, RECONNECT_MESSAGE, reason=RECONNECT_REASON)


class WahooRetryableError(AppError):
    """A temporary Wahoo failure: rate limit, timeout or server error."""

    def __init__(
        self, upstream_status: int, retry_after_seconds: int | None = None
    ) -> None:
        limited = upstream_status == 429
        super().__init__(
            429 if limited else 503,
            RATE_LIMITED_MESSAGE if limited else RETRYABLE_MESSAGE,
            reason="wahoo_rate_limited" if limited else "wahoo_unavailable",
            upstream_status=upstream_status,
            retry_after_seconds=retry_after_seconds,
        )


def _invalid_response() -> AppError:
    return AppError(502, INVALID_RESPONSE_MESSAGE, reason="wahoo_invalid_response")


class WahooClient:
    """Read the Wahoo user and write its weight with an injected, refreshable token."""

    def __init__(
        self,
        *,
        request: JsonRequest,
        access_token: Callable[[], str],
        refresh_access_token: Callable[[str], str],
        invalidate_access_token: Callable[[str], None] | None = None,
    ) -> None:
        self._request = request
        self._access_token = access_token
        self._invalidate_access_token = invalidate_access_token
        self._refresh_access_token = refresh_access_token

    def user(self) -> Mapping[str, Any]:
        """Return the connected Wahoo user."""
        payload = self._get(USER_PATH)
        if not isinstance(payload, dict):
            raise _invalid_response()
        return payload

    def update_user_weight(self, weight_kg: float) -> None:
        """Set the profile weight of the connected Wahoo user (#3559)."""
        self._write("PUT", USER_PATH, {"user[weight]": f"{weight_kg:.1f}"})

    def _get(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        url = f"{WAHOO_API_BASE}{path}"
        if params:
            url = f"{url}?{urlencode(params)}"
        return self._call("GET", url, None)

    def _write(self, method: str, path: str, fields: Mapping[str, str] | None) -> Any:
        body = urlencode(fields).encode("ascii") if fields is not None else None
        return self._call(method, f"{WAHOO_API_BASE}{path}", body)

    def _call(self, method: str, url: str, body: bytes | None) -> Any:
        rejected = self._access_token()
        try:
            return self._send(method, url, rejected, body)
        except AppError as exc:
            if exc.upstream_status != 401:
                raise _translated(exc) from None
        # One forced refresh and one retry; a refresh the provider rejects raises
        # the reconnect error from the connection use case.
        token = self._refresh_access_token(rejected)
        try:
            return self._send(method, url, token, body)
        except AppError as exc:
            if exc.upstream_status == 401:
                # A freshly refreshed token was rejected too: drop the grant so
                # scheduled jobs stop retrying until the athlete reconnects.
                if self._invalidate_access_token is not None:
                    self._invalidate_access_token(token)
                raise WahooReconnectRequiredError from None
            raise _translated(exc) from None

    def _send(self, method: str, url: str, token: str, body: bytes | None) -> Any:
        headers = {"Authorization": f"Bearer {token}"}
        if body is None:
            return self._request(
                method,
                url,
                headers=headers,
                timeout=REQUEST_TIMEOUT_SECONDS,
                service=WAHOO_SERVICE,
            )
        return self._request(
            method,
            url,
            headers=headers,
            raw_body=body,
            content_type=FORM_CONTENT_TYPE,
            timeout=REQUEST_TIMEOUT_SECONDS,
            service=WAHOO_SERVICE,
        )


def _translated(error: AppError) -> AppError:
    """Replace a provider error by a content-free typed error."""
    status = error.upstream_status
    if status is None:
        # Transport failures and oversized responses already carry safe text.
        if isinstance(error, WahooReconnectRequiredError | WahooRetryableError):
            return error
        return AppError(
            error.status, error.message, reason=error.reason or "wahoo_request_failed"
        )
    if status in _RETRYABLE_STATUSES or status >= 500:
        return WahooRetryableError(status, error.retry_after_seconds)
    return AppError(
        502, REJECTED_MESSAGE, reason="wahoo_request_rejected", upstream_status=status
    )
