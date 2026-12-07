"""Garmin capability pause state: which failures count and how it is cleared.

The state is one ``garmin_capability_<source>`` key/value row per source (or
detail part). A source is paused for a day after ``GARMIN_CAPABILITY_FAILURE_LIMIT``
failures in a row of the same capability class. The wellness history backfill
keeps its own rows (``WELLNESS_BACKFILL_PREFIX``) so it cannot pause the regular
sync.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

GARMIN_CAPABILITY_KEY_PREFIX: Final = "garmin_capability_"
# When Garmin last answered any call with a rate limit; the activity detail
# backfill pauses a day from it (#2220). Not a pause itself, so it survives a
# new key or login.
GARMIN_LAST_RATE_LIMIT_KEY: Final = "garmin_last_rate_limit_at"
# Until when a rate limit keeps every Garmin read of the sync waiting (#4735). Under the
# capability prefix, so a new key, a login or a reconnect clears it with the pauses.
GARMIN_RATE_LIMIT_UNTIL_KEY: Final = (
    f"{GARMIN_CAPABILITY_KEY_PREFIX}_rate_limited_until"
)
# The wait after the first, second, third, fourth and every further rate limit in a row
# (15 minutes, 1 hour, 3 hours, 12 hours, 24 hours): Garmin limits the account, so one
# more call would only extend it.
RATE_LIMIT_BACKOFF_SECONDS: Final = (
    15 * 60,
    60 * 60,
    3 * 60 * 60,
    12 * 60 * 60,
    24 * 60 * 60,
)
# Prefix of the source name the wellness history backfill pauses under.
WELLNESS_BACKFILL_PREFIX: Final = "wellness_backfill_"

RATE_LIMITED: Final = "rate_limited"
NOT_FOUND: Final = "not_found"
UNSUPPORTED: Final = "unsupported"

_SDK_RATE_LIMITED: Final = "GarminConnectTooManyRequestsError"
_SDK_NOT_FOUND: Final = "GarminConnectNotFoundError"
# ``external_call`` re-raises every provider error as one generic error with the
# original as ``__cause__``; the chain is short, but bound the walk anyway.
_MAX_CAUSE_DEPTH: Final = 5


def capability_key(source: str) -> str:
    return f"{GARMIN_CAPABILITY_KEY_PREFIX}{source}"


def _http_status(error: BaseException) -> int | None:
    for name in ("upstream_status", "status"):
        value = getattr(error, name, None)
        if type(value) is int:
            return value
    return None


def _failure_class(error: BaseException) -> str | None:
    status = _http_status(error)
    name = type(error).__name__
    if status == 429 or name == _SDK_RATE_LIMITED:
        return RATE_LIMITED
    if status == 404 or name == _SDK_NOT_FOUND:
        return NOT_FOUND
    if isinstance(error, NotImplementedError):
        return UNSUPPORTED
    reason = str(getattr(error, "reason", "") or "").casefold()
    message = str(getattr(error, "message", "") or "").casefold()
    if reason == RATE_LIMITED or "rate limit" in message:
        return RATE_LIMITED
    return None


def capability_failure_class(error: BaseException) -> str | None:
    """The capability class of a failure, or None when it must not count.

    Only failures that say the endpoint is limited, missing or unsupported by
    the connected transport count toward a pause: rate limited (HTTP 429), not
    found (HTTP 404) and unsupported (``NotImplementedError``). Network errors,
    timeouts, server errors (5xx), rejected logins (401/403) and unreadable
    answers say nothing about the capability; a rejected login is fixed by a new
    key, which clears the state instead.
    """
    current: BaseException | None = error
    for _ in range(_MAX_CAUSE_DEPTH):
        if current is None:
            return None
        failure = _failure_class(current)
        if failure is not None:
            return failure
        current = current.__cause__
    return None


class GarminRateLimitSkipped(Exception):
    """A read the rate-limit ladder held back; it made no Garmin call (#4760)."""

    reason = RATE_LIMITED


class RateLimitGate:
    """Per-day reads without a capability of their own follow the rate-limit ladder (#4760).

    ``call`` wraps ``external_call`` for those reads. A run starts ``waiting`` while
    the account-wide ladder time lies ahead, and a 429 on any read of the run
    (``failure`` also hears the reads that have a capability) starts the wait: later
    reads raise ``GarminRateLimitSkipped`` without a call. A 429 is recorded once on
    its source, so the ladder grows; a success clears that source's streak.
    """

    def __init__(
        self,
        external_call: Callable[..., Any],
        *,
        waiting: bool = False,
        capability_failure: Callable[[str, BaseException], None] | None = None,
        capability_success: Callable[[str], None] | None = None,
    ) -> None:
        self._external_call = external_call
        self._capability_failure = capability_failure
        self._capability_success = capability_success
        self.waiting = waiting
        self._recorded: list[BaseException] = []
        self._cleared: set[str] = set()

    def holding(self, allowed: Callable[[str], bool] | None) -> Callable[[str], bool]:
        """``allowed`` extended so no read starts while a rate limit holds the run."""

        def check(source: str) -> bool:
            return not self.waiting and (allowed is None or allowed(source))

        return check

    def failure(self, source: str, error: BaseException) -> None:
        """Hook for reads with a capability: a rate limit starts the wait."""
        if capability_failure_class(error) == RATE_LIMITED:
            self.waiting = True
        if self._capability_failure is not None:
            self._capability_failure(source, error)

    def call(
        self, provider: str, source: str, fetch: Callable[[], Any], details: Any
    ) -> Any:
        if self.waiting:
            raise GarminRateLimitSkipped("Garmin rate limit: the read waits.")
        try:
            value = self._external_call(provider, source, fetch, details)
        except Exception as exc:
            if capability_failure_class(exc) == RATE_LIMITED and not self._known(exc):
                self._recorded.append(exc)
                self.failure(source, exc)
            raise
        if self._capability_success is not None and source not in self._cleared:
            self._cleared.add(source)
            self._capability_success(source)
        return value

    def _known(self, error: BaseException) -> bool:
        """Whether the error, or a cause of it, was recorded or skipped already (a
        read inside a read passes its error up)."""
        link: BaseException | None = error
        for _ in range(_MAX_CAUSE_DEPTH):
            if link is None:
                return False
            if isinstance(link, GarminRateLimitSkipped) or any(
                link is seen for seen in self._recorded
            ):
                return True
            link = link.__cause__
        return False


def clear_capability_state(db: Any, key_values: Any) -> None:
    """Drop every Garmin capability pause, the wellness backfill's included.

    Runs inside the caller's transaction: a new key or login, a passed stored
    login check and a reconnect all start with no inherited pause.
    """
    key_values.delete_prefix(db, GARMIN_CAPABILITY_KEY_PREFIX)
