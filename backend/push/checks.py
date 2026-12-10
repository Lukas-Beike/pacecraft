"""Periodic push checks over durable local state (#3914).

The daily loop calls ``check`` every few minutes. Each check derives its events
from state that already exists (provider refresh history, the server state, the
day's MCP removals) and claims them through ``PushService``, which sends each
event key once. Reads and claims run inside the maintenance operation; the
network calls to the push services run outside it, so they never hold up a
restore. Nothing is sent at night: an event found then waits for the morning,
because the state it comes from is still there.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from typing import Any, Final

from backend.canonical.vocabulary import ProviderId
from backend.push.events import (
    MCP_DIGEST_HOUR,
    MCP_STATE_KEY,
    mcp_digest_event,
    server_event,
)
from backend.push.service import Notification, PushService
from backend.sync.retry_hold import ATHLETE_ACTION_ERROR_CODES

_LOGGER = logging.getLogger("intervals_coach")

# Local hours in which notifications are sent.
DAY_START_HOUR: Final = 7
DAY_END_HOUR: Final = 22
# Consecutive failed refreshes that count as a repeated sync failure.
REPEATED_FAILURES: Final = 3
_PROVIDERS: Final = tuple(provider.value for provider in ProviderId)
_HISTORY_ROWS: Final = 20


class PushChecks:
    """Derive the state-based notifications and send the new ones."""

    def __init__(
        self,
        push: PushService,
        database: Callable[[], Any],
        local_now: Callable[[], datetime],
        *,
        server_state: Callable[[], Any] = lambda: None,
        operation: Callable[[], AbstractContextManager[Any]] = nullcontext,
    ) -> None:
        self._push = push
        self._database = database
        self._local_now = local_now
        self._server_state = server_state
        self._operation = operation

    def check(self) -> int:
        """Send the new events; the number delivered."""
        local = self._local_now()
        if not DAY_START_HOUR <= local.hour < DAY_END_HOUR:
            return 0
        with self._operation():
            events = self._events(local)
        return sum(self.notify(event) for event in events)

    def notify(self, event: Notification) -> bool:
        """Claim, deliver and settle one event; True when a device received it.

        Each event is claimed, delivered and settled on its own, so a failure
        never leaves an earlier claim recorded as sent without its settle, and
        no push service call runs inside the maintenance operation.
        """
        with self._operation():
            claim = self._push.claim(event)
        if claim is None:
            return False
        try:
            statuses = self._push.deliver(claim)
        except Exception:  # noqa: BLE001 - an unsettled claim must be retried
            statuses = dict.fromkeys(
                (item["endpoint"] for item in claim.subscriptions), 0
            )
        with self._operation():
            return self._push.settle(claim, statuses)

    def _events(self, local: datetime) -> list[Notification]:
        since = self._push.subscribed_since()
        if since is None:
            return []
        today = local.date()
        with self._database().reader() as db:
            # The day's MCP deletes and archives, once, in the evening (#4432).
            digest = (
                mcp_digest_event(self._push.stored(db, MCP_STATE_KEY, {}), today)
                if local.hour >= MCP_DIGEST_HOUR
                else None
            )
            found = [*provider_problems(db, since), digest]
        found.append(server_event(self._source(self._server_state), today))
        return [event for event in found if event is not None]

    @staticmethod
    def _source(read: Callable[..., Any], *args: Any) -> Any:
        try:
            return read(*args)
        except Exception:  # noqa: BLE001 - the other checks still run
            _LOGGER.warning(
                "Push check source failed", extra={"event": "push_check_source_failed"}
            )
            return None


def _parse(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def provider_problems(db: Any, since: datetime) -> list[Notification]:
    """One notification per provider for an expired sign-in or a failure streak.

    A streak is the run of failed refreshes since the last success of an area;
    skipped runs neither end nor extend it. Its key is that last success, which
    stays put however long the streak lasts, so a streak is announced once. Only a streak whose latest
    failure came after the subscription is announced.
    """
    events: dict[str, Notification] = {}
    for provider in _PROVIDERS:
        areas = db.execute(
            "SELECT DISTINCT area FROM provider_refresh_history WHERE provider=?",
            (provider,),
        ).fetchall()
        problems = [_area_problem(db, provider, row["area"], since) for row in areas]
        found = sorted(problem for problem in problems if problem is not None)
        if not found:
            continue
        # An expired sign-in ("auth") wins over a failure streak ("failing").
        kind, began = found[0]
        events[provider] = Notification(
            "provider_problem",
            f"provider:{provider}:{kind}:{began}",
            "Anbindung braucht Aufmerksamkeit",
            "Eine Anmeldung ist abgelaufen."
            if kind == "auth"
            else "Eine Synchronisierung schlägt wiederholt fehl.",
            "#more/connections",
        )
    return list(events.values())


def _area_problem(
    db: Any, provider: str, area: str, since: datetime
) -> tuple[str, str] | None:
    """The area's problem kind and its last success before the streak; None without one."""
    rows = db.execute(
        "SELECT status, error_code, started_at, finished_at "
        "FROM provider_refresh_history WHERE provider=? AND area=? "
        "AND status != 'skipped' ORDER BY started_at DESC LIMIT ?",
        (provider, area, _HISTORY_ROWS),
    ).fetchall()
    streak = _streak(rows)
    if not streak:
        return None
    latest = _parse(streak[0]["finished_at"] or streak[0]["started_at"])
    if latest is None or latest <= since:
        return None
    expired = any(row["error_code"] in ATHLETE_ACTION_ERROR_CODES for row in streak)
    if not expired and len(streak) < REPEATED_FAILURES:
        return None
    last_success = db.execute(
        "SELECT MAX(started_at) AS at FROM provider_refresh_history "
        "WHERE provider=? AND area=? AND status IN ('success', 'partial')",
        (provider, area),
    ).fetchone()["at"]
    return ("auth" if expired else "failing"), f"{area}:{last_success or 'never'}"


def _streak(rows: Iterable[Any]) -> list[Any]:
    streak = []
    for row in rows:
        if row["status"] != "error":
            break
        streak.append(row)
    return streak
