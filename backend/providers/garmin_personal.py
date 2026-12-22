"""Garmin Connect Personal API transport.

Garmin's official, read-only Personal API serves the Connect service paths and a
subset of the same JSON shapes as the unofficial SDK. This module exposes the
families it serves under the SDK's method names, so the existing collectors and
mappers read either transport, and routes every other method to the SDK when it
is connected.

The Personal API also serves the original FIT file of an activity
(``download_activity_fit``), which the SDK families do not read.

The Personal API key is exchanged for a 24-hour bearer token on demand; there is
no refresh token. Neither the key nor the token is logged, returned or stored.
"""

from __future__ import annotations

import base64
import functools
import json
import threading
import time
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Any, Final
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request

from backend.canonical.vocabulary import GARMIN_ID
from backend.providers import http as provider_http

PERSONAL_BASE_URL: Final = "https://personal.connectapi.garmin.com"
TOKEN_PATH: Final = "/personalapitoken-service/personal-api/personal-api-key/token"
# Garmin documents a 24 h token lifetime; renew a little earlier.
TOKEN_LIFETIME_SECONDS: Final = 24 * 3600
TOKEN_REFRESH_MARGIN_SECONDS: Final = 600
REQUEST_TIMEOUT_SECONDS: Final = 45
MAX_RESPONSE_BYTES: Final = 10_000_000
ACTIVITY_PAGE_SIZE: Final = 20
MAX_ACTIVITY_PAGES: Final = 500
DAILY_SUMMARY_RANGE_DAYS: Final = 31
WEIGHT_RANGE_DAYS: Final = 365
# Garmin publishes no request rate for the Personal API. One request a second per key
# is OUR conservative choice, modelled on open-wearables PR #24, whose burst backfill
# was throttled within minutes and sent no Retry-After.
REQUEST_INTERVAL_SECONDS: Final = 1.0
# AppError reason when Garmin rejected the Personal API key itself.
PERSONAL_KEY_REJECTED_REASON: Final = "personal_key_rejected"

# SDK method names the Personal API serves. With a Personal key these reads
# always use it (athlete rule 2026-11-07: Personal whenever it serves the same
# content).
# Pacecraft-lite reads only the activity list, the daily summaries and the weigh-ins
# (#4866); the SDK serves them when no key is set.
PERSONAL_METHODS: Final = frozenset(
    {
        "get_activities_by_date",
        "get_daily_summaries",
        "get_user_summary",
        "get_weigh_ins",
    }
)

Opener = Callable[[Request, float], Any]
# Told the transport ("personal" or "sdk") and the method name of each Garmin read.
CallCounter = Callable[[str, str], None]


def tell_call(on_call: CallCounter | None, transport: str, name: str) -> None:
    """Report one Garmin read; counting never fails or delays it."""
    if on_call is None:
        return
    try:
        on_call(transport, name)
    except Exception:  # noqa: BLE001 - a counter must not break a Garmin read.
        return


def _windows(start: str, end: str, days: int) -> Iterator[tuple[str, str]]:
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if last < first:
        raise ValueError("Garmin range ends before it starts")
    while first <= last:
        chunk_end = min(first + timedelta(days=days - 1), last)
        yield first.isoformat(), chunk_end.isoformat()
        first = chunk_end + timedelta(days=1)


def _day(value: str) -> str:
    return date.fromisoformat(value).isoformat()


def _within(start: str, end: str, cap: int) -> None:
    """Refuse a range the Personal API does not serve in one request."""
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    if days > cap:
        raise ValueError(f"Garmin range of {days} days exceeds the {cap}-day limit")


class RequestPacer:
    """A minimum interval between the requests of one Personal API key."""

    def __init__(
        self,
        interval: float,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.interval = interval
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        """Block until the next request may start; threads queue behind each other."""
        with self._lock:
            now = self._monotonic()
            if self._next > now:
                self._sleep(self._next - now)
                now = self._next
            self._next = now + self.interval


# One key, one athlete: every Personal client of the process shares this pacer.
PERSONAL_PACER: Final = RequestPacer(REQUEST_INTERVAL_SECONDS)


def _token_expiry(token: str, now: float) -> float:
    """Return the JWT ``exp`` claim, or the documented lifetime when unreadable.

    The signature is not verified; the claim only schedules the next exchange.
    """
    parts = token.split(".")
    if len(parts) == 3:
        try:
            padded = parts[1] + "=" * (-len(parts[1]) % 4)
            claims = json.loads(base64.urlsafe_b64decode(padded))
            exp = float(claims["exp"])
            if exp > now:
                return exp
        except ValueError, KeyError, TypeError:
            pass
    return now + TOKEN_LIFETIME_SECONDS


class GarminPersonalClient:
    """Read Garmin data through the official Personal API under SDK method names."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = PERSONAL_BASE_URL,
        opener: Opener | None = None,
        clock: Callable[[], float] = time.time,
        user_agent: str = "Pacecraft",
        key_result: Callable[[bool], None] | None = None,
        on_call: CallCounter | None = None,
        pacer: RequestPacer | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("The Garmin Personal API key is empty.")
        self._api_key = api_key.strip()
        self._base_url = base_url.rstrip("/")
        self._opener = opener or provider_http.urlopen
        self._clock = clock
        self._user_agent = user_agent
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._lock = threading.Lock()
        # Told whether each key exchange was accepted (True) or rejected (False).
        self._key_result = key_result
        # Told ("personal", method) for each HTTP request, for the Garmin call counts
        # (#4765); the method is the one this thread is running.
        self._on_call = on_call
        self._running = threading.local()
        self._pacer = pacer

    def __repr__(self) -> str:
        return "GarminPersonalClient()"

    # -- transport -------------------------------------------------------------

    def _open(
        self,
        request: Request,
        max_bytes: int = MAX_RESPONSE_BYTES,
        label: str | None = None,
    ) -> bytes:
        tell_call(
            self._on_call,
            "personal",
            label or getattr(self._running, "method", None) or "other",
        )
        if self._pacer is not None:
            self._pacer.wait()
        try:
            response = self._opener(request, REQUEST_TIMEOUT_SECONDS)
        except HTTPError as error:
            headers = error.headers
            retry_after = provider_http.parse_retry_after(
                headers.get("Retry-After") if headers is not None else None
            )
            error.close()
            # The body may echo request data; only the status and the named wait
            # leave this module.
            raise provider_http.classify_provider_status(
                int(error.code), GARMIN_ID, retry_after=retry_after
            ) from None
        try:
            return provider_http.read_bounded_response(response, max_bytes)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()

    def _bearer(self, *, renew: bool = False) -> str:
        with self._lock:
            now = self._clock()
            if (
                renew
                or self._token is None
                or now >= self._token_expires_at - TOKEN_REFRESH_MARGIN_SECONDS
            ):
                request = Request(
                    self._base_url + TOKEN_PATH,
                    data=b"",
                    method="POST",
                    headers={
                        "Authorization": f"ApiKey {self._api_key}",
                        "Accept": "*/*",
                        "User-Agent": self._user_agent,
                    },
                )
                try:
                    raw = self._open(request, label="api_key_exchange").decode(
                        "utf-8", "replace"
                    )
                except provider_http.ProviderHTTPError as error:
                    if error.status in {401, 403} and self._key_result is not None:
                        self._key_result(False)
                    raise
                token = raw.strip().strip('"')
                if not token or any(char.isspace() for char in token):
                    raise provider_http.ProviderInvalidResponse(
                        "Garmin Personal API returned no access token"
                    )
                self._token = token
                self._token_expires_at = _token_expiry(token, now)
                if self._key_result is not None:
                    self._key_result(True)
            return self._token

    def verify_key(self) -> None:
        """Exchange the key for a fresh token; a rejection raises HTTP 401/403."""
        self._bearer(renew=True)

    def _read(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        accept: str = "application/json",
        max_bytes: int = MAX_RESPONSE_BYTES,
    ) -> bytes:
        url = self._base_url + path
        if params:
            url += "?" + urlencode(params)
        for attempt in (0, 1):
            request = Request(
                url,
                method="GET",
                headers={
                    "Authorization": f"Bearer {self._bearer(renew=attempt == 1)}",
                    "Accept": accept,
                    "User-Agent": self._user_agent,
                },
            )
            try:
                return self._open(request, max_bytes)
            except provider_http.ProviderHTTPError as error:
                # One fresh exchange when a cached token was rejected early.
                if error.status == 401 and attempt == 0:
                    continue
                raise
        raise AssertionError("unreachable")

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        raw = self._read(path, params)
        if not raw.strip():
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except UnicodeDecodeError, json.JSONDecodeError:
            raise provider_http.ProviderInvalidResponse(
                "Garmin Personal API response is not valid JSON"
            ) from None

    # -- activities ------------------------------------------------------------

    def get_activities_by_date(
        self,
        startdate: str,
        enddate: str | None = None,
        activitytype: str | None = None,
        sortorder: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"startDate": _day(startdate)}
        if enddate:
            params["endDate"] = _day(enddate)
        if activitytype:
            params["activityType"] = activitytype
        if sortorder:
            params["sortOrder"] = sortorder
        activities: list[dict[str, Any]] = []
        for page in range(MAX_ACTIVITY_PAGES):
            rows = self._get(
                "/activitylist-service/activities/search/activities",
                {
                    **params,
                    "start": page * ACTIVITY_PAGE_SIZE,
                    "limit": ACTIVITY_PAGE_SIZE,
                },
            )
            if not rows:
                return activities
            if not isinstance(rows, list):
                raise provider_http.ProviderInvalidResponse(
                    "Invalid Garmin activity page"
                )
            activities.extend(rows)
        raise provider_http.ProviderInvalidResponse("Garmin activity paging exceeded")

    def newest_activity_ids(self, startdate: str, enddate: str) -> list[str]:
        """The ids of the newest activity page in the range, in one request.

        Not an SDK method: the change check reads it to spot a new activity.
        """
        rows = self._get(
            "/activitylist-service/activities/search/activities",
            {
                "startDate": _day(startdate),
                "endDate": _day(enddate),
                "start": 0,
                "limit": ACTIVITY_PAGE_SIZE,
            },
        )
        if rows is None:
            return []
        if not isinstance(rows, list):
            raise provider_http.ProviderInvalidResponse("Invalid Garmin activity page")
        return [
            str(row["activityId"])
            for row in rows
            if isinstance(row, dict) and row.get("activityId") is not None
        ]

    # -- wellness --------------------------------------------------------------

    def get_daily_summaries(self, start: str, end: str) -> dict[str, Any]:
        rows: list[Any] = []
        for first, last in _windows(start, end, DAILY_SUMMARY_RANGE_DAYS):
            value = self._get(
                "/usersummary-service/v2/dailysummaries",
                {"startDate": first, "endDate": last},
            )
            data = value.get("data") if isinstance(value, dict) else value
            if data is None:
                continue
            if not isinstance(data, list):
                raise provider_http.ProviderInvalidResponse(
                    "Invalid Garmin daily summaries"
                )
            rows.extend(data)
        return {"data": rows}

    def get_user_summary(self, cdate: str) -> Any:
        return self._get(
            "/usersummary-service/usersummary/daily", {"calendarDate": _day(cdate)}
        )

    def get_weigh_ins(self, startdate: str, enddate: str) -> Any:
        _within(startdate, enddate, WEIGHT_RANGE_DAYS)
        return self._get(
            f"/weight-service/weight/range/{_day(startdate)}/{_day(enddate)}",
            {"includeAll": "true"},
        )

    # -- the Garmin mirror to Intervals.icu (#5132), Personal API only ------------
    # Not in ``PERSONAL_METHODS``: the mirror reads them from this client only,
    # never through the SDK.

    def get_daily_sleep(self, cdate: str) -> Any:
        return self._get("/sleep-service/sleep/dailySleep", {"date": _day(cdate)})

    def get_hrv_range(self, start: str, end: str) -> Any:
        return self._get(f"/hrv-service/hrv/daily/{_day(start)}/{_day(end)}")

    def get_max_metrics_range(self, start: str, end: str) -> Any:
        return self._get(
            f"/metrics-service/metrics/maxmet/daily/{_day(start)}/{_day(end)}"
        )

    # -- raw reads of the once-a-day set (#4800) ---------------------------------
    # No response shape is recorded for these paths; each answer is kept as it is.
    # A 404 reads as no answer (None).


def _counted(name: str, method: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(method)
    def counted(self: GarminPersonalClient, *args: Any, **kwargs: Any) -> Any:
        # Names the method for the requests it makes (``_open`` counts them).
        outer = getattr(self._running, "method", None)
        self._running.method = name
        try:
            return method(self, *args, **kwargs)
        finally:
            self._running.method = outer

    return counted


for _name in (
    *PERSONAL_METHODS,
    "newest_activity_ids",
    "get_daily_sleep",
    "get_hrv_range",
    "get_max_metrics_range",
):
    setattr(
        GarminPersonalClient,
        _name,
        _counted(_name, getattr(GarminPersonalClient, _name)),
    )


class CountedWrites:
    """An SDK client of a write session that counts each mutating method call as a
    write (#4787); its ``get_`` reads (the workout lookups, the weigh-in list) count
    as plain SDK reads."""

    def __init__(self, sdk: Any, on_call: CallCounter | None) -> None:
        self._sdk = sdk
        self._on_call = on_call

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        target = getattr(self._sdk, name)
        if not callable(target) or self._on_call is None:
            return target

        transport = "sdk" if name.startswith("get_") else "sdk_write"

        @functools.wraps(target)
        def counted(*args: Any, **kwargs: Any) -> Any:
            tell_call(self._on_call, transport, name)
            return target(*args, **kwargs)

        return counted


class GarminTransportClient:
    """Route each SDK read to the Personal API or the unofficial SDK.

    Reads in ``PERSONAL_METHODS`` use the Personal client when a key is
    configured. Every other method goes to the SDK client when one is connected;
    otherwise it is absent, so collectors treat it as an unsupported capability.
    """

    def __init__(
        self,
        personal: GarminPersonalClient | None,
        sdk: Any | None,
        on_call: CallCounter | None = None,
    ) -> None:
        if personal is None and sdk is None:
            raise ValueError("A Garmin transport needs the Personal API or the SDK.")
        self.personal = personal
        self.sdk = sdk
        # The Personal client counts its own reads; the SDK's are counted here.
        self._on_call = on_call

    def __repr__(self) -> str:
        return (
            f"GarminTransportClient(personal={self.personal is not None}, "
            f"sdk={self.sdk is not None})"
        )

    def login(self, tokenstore: str | None = None) -> tuple[Any, Any]:
        """Log the SDK in when present; the Personal API needs no login."""
        if self.sdk is None:
            return None, None
        return self.sdk.login(tokenstore)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if self.personal is not None and name in PERSONAL_METHODS:
            return getattr(self.personal, name)
        if self.sdk is not None:
            target = getattr(self.sdk, name)
            if callable(target) and self._on_call is not None:
                return self._counted_sdk(name, target)
            return target
        raise AttributeError(name)

    def _counted_sdk(self, name: str, target: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(target)
        def counted(*args: Any, **kwargs: Any) -> Any:
            tell_call(self._on_call, "sdk", name)
            # SDK reads share the Personal key's 1 request/s pacing.
            pacer = getattr(self.personal, "_pacer", None)
            if pacer is not None:
                pacer.wait()
            return target(*args, **kwargs)

        return counted
