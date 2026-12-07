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
import io
import json
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from datetime import date, timedelta
from typing import Any, Final
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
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
# An activity archive and the FIT file in it; long rides stay far below this.
MAX_ACTIVITY_FILE_BYTES: Final = 50_000_000
_FIT_SIGNATURE: Final = b".FIT"
ACTIVITY_PAGE_SIZE: Final = 20
MAX_ACTIVITY_PAGES: Final = 500
# Per-request day limits of the Personal API ranges (inclusive days).
SLEEP_RANGE_DAYS: Final = 31
DAILY_SUMMARY_RANGE_DAYS: Final = 31
BODY_BATTERY_RANGE_DAYS: Final = 31
# One request, not split: the app's windows (at most 90 days) stay far below these.
HRV_RANGE_DAYS: Final = 365
WEIGHT_RANGE_DAYS: Final = 365
# Garmin publishes no request rate for the Personal API. One request a second per key
# is OUR conservative choice, modelled on open-wearables PR #24, whose burst backfill
# was throttled within minutes and sent no Retry-After.
REQUEST_INTERVAL_SECONDS: Final = 1.0
# AppError reason when Garmin rejected the Personal API key itself.
PERSONAL_KEY_REJECTED_REASON: Final = "personal_key_rejected"

# SDK method names the Personal API serves. With a Personal key these families
# always use it; every other method stays on the SDK (athlete rule 2026-11-07:
# Personal whenever it serves the same content).
#
# Routing table, probed against the Personal API on 2026-11-06/07 (#1767):
#   Personal  activities (list, single, details), FIT download, sleep (range,
#             night), HRV, daily summaries, user summary, heart rates, body
#             battery, weigh-ins, heart-rate zones (``/heartRateZones/v2``: the
#             SDK fields plus resting HR, LTHR and training method).
#   SDK       404 on the Personal API: gear (inventory, stats, activities),
#             user settings (``user-settings``; Personal ``settings`` has no
#             profile id, which the gear reads need), training load activities,
#             endurance score, race predictions, running tolerance, load
#             balance, daily/weekly/aggregated training status, training
#             readiness, max metrics, cycling FTP (latest and range), lactate
#             threshold, activity splits, activity HR/power time in zones.
PERSONAL_METHODS: Final = frozenset(
    {
        "get_activities_by_date",
        "get_activity",
        "get_activity_details",
        # The workouts an activity ran (#4797); the SDK of 0.3.22 serves them too.
        "get_activity_workouts",
        "get_sleep_daily",
        "get_sleep_data",
        "get_hrv_data_range",
        "get_daily_summaries",
        "get_user_summary",
        "get_heart_rates",
        "get_heart_rate_zones",
        "get_body_battery",
        "get_weigh_ins",
        # garmin/connect-personal-api-python v1.1.0 (2026-11-20) serves the daily VO2max
        # (``/metrics-service/metrics/maxmet/daily``); the SDK is the fallback on a 404
        # (``GarminTransportClient.get_max_metrics_range``, #4765).
        "get_max_metrics_range",
        # Not an SDK method: the original FIT file is read only through Personal.
        "download_activity_fit",
        # Raw reads of the once-a-day set (#4800), read only through Personal.
        "get_hrv_night",
        "get_spo2_acclimation",
        "get_profile_settings",
        "get_fitness_age",
        "get_weight_goal",
        "get_wellness_activities",
        "get_food_logs",
        "get_menstrual_cycle",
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
# Personal methods whose endpoint answered 404 or an empty list; without an SDK they
# are absent until the next start, so "not served" is never read as "no rows".
NOT_SERVED: Final[set[str]] = set()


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


def wrap_daily_sleep(value: Any) -> dict[str, Any] | None:
    """Return one flat Personal ``dailySleep`` record in the SDK element shape.

    The Personal API returns the ``dailySleepDTO`` fields at top level. Wrapping
    them as ``{"calendarDate": ..., "dailySleepDTO": ...}`` keys the night by its
    date, as the SDK sleep reads do, so the Garmin sleep id never decides the
    record identity and both transports write one element per night.
    """
    if not isinstance(value, dict) or not value:
        return None
    day = value.get("calendarDate")
    if not isinstance(day, str) or not day:
        return None
    return {"calendarDate": day[:10], "dailySleepDTO": value}


def _is_fit(data: bytes) -> bool:
    return len(data) >= 12 and data[8:12] == _FIT_SIGNATURE


def fit_from_archive(data: bytes) -> bytes:
    """Return the FIT file of a Garmin activity download.

    Garmin answers with a zip archive that holds the original upload; a bare FIT
    file is accepted as is. An archive without a FIT member, or one whose FIT
    member exceeds the size limit, raises ``ProviderInvalidResponse``.
    """
    if _is_fit(data):
        return data
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for member in archive.infolist():
                if member.is_dir() or not member.filename.lower().endswith(".fit"):
                    continue
                if member.file_size > MAX_ACTIVITY_FILE_BYTES:
                    break
                with archive.open(member) as handle:
                    content = handle.read(MAX_ACTIVITY_FILE_BYTES + 1)
                if len(content) <= MAX_ACTIVITY_FILE_BYTES and _is_fit(content):
                    return content
                break
    except zipfile.BadZipFile, OSError, ValueError, EOFError:
        pass
    raise provider_http.ProviderInvalidResponse(
        "Garmin activity download holds no FIT file"
    )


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

    def _get_or_none(self, path: str) -> Any:
        """The answer of a raw read; a 404 is no answer (None), not a failure."""
        try:
            return self._get(path)
        except provider_http.ProviderHTTPError as error:
            if error.status == 404:
                return None
            raise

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

    def get_activity(self, activity_id: str) -> Any:
        return self._get(f"/activity-service/activity/{quote(str(int(activity_id)))}")

    def get_activity_details(
        self, activity_id: str, maxchart: int = 2000, maxpoly: int = 4000
    ) -> Any:
        return self._get(
            f"/activity-service/activity/{quote(str(int(activity_id)))}/details",
            {"maxChartSize": int(maxchart), "maxPolylineSize": int(maxpoly)},
        )

    def get_activity_workouts(self, activity_id: str) -> Any:
        """The workouts the activity was recorded from (#4797); empty without one.

        A 404 returns None, so an activity Garmin serves no list for never makes
        the detail fetch incomplete.
        """
        try:
            return self._get(
                f"/activity-service/activity/{quote(str(int(activity_id)))}/workouts"
            )
        except provider_http.ProviderHTTPError as error:
            if error.status == 404:
                return None
            raise

    def download_activity_fit(self, activity_id: str) -> bytes | None:
        """Return the original FIT file of one activity, or None when it has none.

        An activity without a file (404) or whose original upload is not FIT
        (GPX, TCX) has no FIT part; that is not a failure of the download.
        """
        try:
            raw = self._read(
                f"/download-service/files/activity/{quote(str(int(activity_id)))}",
                accept="*/*",
                max_bytes=MAX_ACTIVITY_FILE_BYTES,
            )
        except provider_http.ProviderHTTPError as error:
            if error.status == 404:
                return None
            raise
        try:
            return fit_from_archive(raw)
        except provider_http.ProviderInvalidResponse:
            return None

    # -- wellness --------------------------------------------------------------

    def get_sleep_daily(self, start: str, end: str) -> list[dict[str, Any]]:
        """Return one wrapped sleep element per night (see ``wrap_daily_sleep``)."""
        nights: dict[str, dict[str, Any]] = {}
        for first, last in _windows(start, end, SLEEP_RANGE_DAYS):
            rows = self._get(
                "/sleep-service/sleep/dailySleepSummariesByDate",
                {"startDate": first, "endDate": last},
            )
            if rows is None:
                continue
            if not isinstance(rows, list):
                raise provider_http.ProviderInvalidResponse(
                    "Invalid Garmin sleep range"
                )
            for row in rows:
                element = wrap_daily_sleep(row)
                if element is not None:
                    nights.setdefault(element["calendarDate"], element)
        return [nights[day] for day in sorted(nights)]

    def get_sleep_data(self, cdate: str) -> dict[str, Any]:
        """Return the night of ``cdate`` as ``{"dailySleepDTO": ...}`` like the SDK."""
        value = self._get("/sleep-service/sleep/dailySleep", {"date": _day(cdate)})
        if isinstance(value, dict) and value:
            return {"dailySleepDTO": value}
        return {}

    def get_hrv_data_range(self, start: str, end: str) -> Any:
        _within(start, end, HRV_RANGE_DAYS)
        return self._get(f"/hrv-service/hrv/daily/{_day(start)}/{_day(end)}")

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

    def get_heart_rates(self, cdate: str) -> Any:
        return self._get(
            "/wellness-service/wellness/dailyHeartRate", {"date": _day(cdate)}
        )

    def get_heart_rate_zones(self) -> Any:
        """Return the heart-rate zones per sport, in the SDK's list shape.

        The Personal API serves them under ``/v2``; the SDK path is not served.
        """
        value = self._get("/biometric-service/heartRateZones/v2")
        if value is not None and not isinstance(value, list):
            raise provider_http.ProviderInvalidResponse(
                "Invalid Garmin heart-rate zones"
            )
        return value

    def get_body_battery(self, startdate: str, enddate: str | None = None) -> list[Any]:
        rows: list[Any] = []
        for first, last in _windows(
            startdate, enddate or startdate, BODY_BATTERY_RANGE_DAYS
        ):
            value = self._get(
                "/wellness-service/wellness/bodyBattery/reports/daily",
                {"startDate": first, "endDate": last},
            )
            if value is None:
                continue
            if not isinstance(value, list):
                raise provider_http.ProviderInvalidResponse(
                    "Invalid Garmin body battery range"
                )
            rows.extend(value)
        return rows

    def get_weigh_ins(self, startdate: str, enddate: str) -> Any:
        _within(startdate, enddate, WEIGHT_RANGE_DAYS)
        return self._get(
            f"/weight-service/weight/range/{_day(startdate)}/{_day(enddate)}",
            {"includeAll": "true"},
        )

    def get_max_metrics_range(self, start: str, end: str) -> Any:
        """The daily VO2max rows of a range (client v1.1.0 ``get_daily_vo2_max``).

        Expected in the SDK's maxmet shape: a list of daily rows, each with its sport
        objects. Anything else raises, so a different answer never replaces the stored
        values; a 404 or an empty answer marks the endpoint as not served (#4765).
        """
        try:
            value = self._get(
                f"/metrics-service/metrics/maxmet/daily/{_day(start)}/{_day(end)}"
            )
        except provider_http.ProviderHTTPError as error:
            if error.status == 404:
                NOT_SERVED.add("get_max_metrics_range")
            raise
        if not isinstance(value, list) or any(
            not isinstance(row, dict) for row in value
        ):
            raise provider_http.ProviderInvalidResponse("Invalid Garmin VO2max range")
        if not value:
            NOT_SERVED.add("get_max_metrics_range")
            raise provider_http.ProviderInvalidResponse("Garmin VO2max range is empty")
        return value

    # -- raw reads of the once-a-day set (#4800) ---------------------------------
    # No response shape is recorded for these paths; each answer is kept as it is.
    # A 404 reads as no answer (None).

    def get_hrv_night(self, cdate: str) -> Any:
        """The overnight HRV readings of one night."""
        return self._get_or_none(f"/hrv-service/hrv/{_day(cdate)}")

    def get_spo2_acclimation(self, cdate: str) -> Any:
        return self._get_or_none(
            f"/wellness-service/wellness/daily/spo2acclimation/{_day(cdate)}"
        )

    def get_profile_settings(self) -> Any:
        return self._get_or_none("/userprofile-service/userprofile/settings")

    def get_fitness_age(self, cdate: str) -> Any:
        return self._get_or_none(f"/fitnessage-service/fitnessage/v2/{_day(cdate)}")

    def get_weight_goal(self, start: str, end: str) -> Any:
        """The weight goal in effect between two days."""
        return self._get_or_none(
            f"/goal-service/goal/user/effective/weightgoal/{_day(start)}/{_day(end)}"
        )

    def get_wellness_activities(self, start: str, end: str) -> Any:
        """The wellness activity summaries (not workouts) of a day range."""
        return self._get_or_none(
            f"/wellnessactivity-service/activity/summary/range/{_day(start)}/{_day(end)}"
        )

    def get_food_logs(self, cdate: str) -> Any:
        return self._get_or_none(f"/nutrition-service/food/logs/{_day(cdate)}")

    def get_menstrual_cycle(self, cdate: str) -> dict[str, Any] | None:
        """The cycle summary and day view of one day, one request each.

        Returns the parts Garmin answered as ``{"summary": ..., "dayview": ...}``;
        None when it answered neither.
        """
        day = _day(cdate)
        parts = {
            "summary": self._get_or_none(
                f"/periodichealth-service/menstrualcycle/summary/{day}"
            ),
            "dayview": self._get_or_none(
                f"/periodichealth-service/menstrualcycle/dayview/{day}"
            ),
        }
        return {name: part for name, part in parts.items() if part} or None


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


for _name in (*PERSONAL_METHODS, "newest_activity_ids"):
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
    """Route each SDK method to the Personal API or the unofficial SDK.

    Families in ``PERSONAL_METHODS`` use the Personal client when a key is
    configured. Every other method goes to the SDK client when one is connected;
    otherwise it is absent, so collectors treat it as an unsupported capability.
    """

    def __init__(
        self,
        personal: GarminPersonalClient | None,
        sdk: Any | None,
        on_call: CallCounter | None = None,
        sdk_login: Callable[[], Any | None] | None = None,
    ) -> None:
        if personal is None and sdk is None:
            raise ValueError("A Garmin transport needs the Personal API or the SDK.")
        self.personal = personal
        self.sdk = sdk
        # The Personal client counts its own reads; the SDK's are counted here.
        self._on_call = on_call
        # The SDK login (which reads the profile and settings from Garmin, so it
        # costs requests) runs only when a read needs the SDK (#4787).
        self._sdk_login = sdk_login

    @property
    def sdk_login_pending(self) -> bool:
        """Whether the lazy SDK login was never asked for in this run."""
        return self._sdk_login is not None

    def ensure_sdk(self) -> None:
        """Log the SDK in now, once, when this transport was made without it."""
        login, self._sdk_login = self._sdk_login, None
        if login is not None and self.sdk is None:
            self.sdk = login()

    def __repr__(self) -> str:
        return (
            f"GarminTransportClient(personal={self.personal is not None}, "
            f"sdk={self.sdk is not None})"
        )

    @property
    def get_max_metrics_range(self) -> Callable[[str, str], Any]:
        """The daily VO2max rows: the Personal API first, the SDK when it does not
        serve them (404, an empty or another answer, any error but a rate limit).

        Without an SDK, an endpoint known not to be served is absent like any
        SDK-only method, so a read never mistakes "not served" for "no rows".
        """
        if self.sdk is None and "get_max_metrics_range" in NOT_SERVED:
            raise AttributeError("get_max_metrics_range")
        return self._max_metrics

    def _max_metrics(self, start: str, end: str) -> Any:
        # An endpoint known not to be served is not asked again with an SDK at hand.
        if self.personal is not None and (
            self.sdk is None or "get_max_metrics_range" not in NOT_SERVED
        ):
            try:
                return self.personal.get_max_metrics_range(start, end)
            except (
                provider_http.ProviderHTTPError,
                provider_http.ProviderInvalidResponse,
            ) as error:
                rate_limited = getattr(error, "status", None) == 429
                if rate_limited or self.sdk is None:
                    raise
        if self.sdk is None:
            raise AttributeError("get_max_metrics_range")
        return self._counted_sdk(
            "get_max_metrics_range", self.sdk.get_max_metrics_range
        )(start, end)

    def login(self, tokenstore: str | None = None) -> tuple[Any, Any]:
        """Log the SDK in when present; the Personal API needs no login."""
        if self.sdk is None:
            return None, None
        return self.sdk.login(tokenstore)

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if (
            self.personal is not None
            and name in PERSONAL_METHODS
            and name not in NOT_SERVED
        ):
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
