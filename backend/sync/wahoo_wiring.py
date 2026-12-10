"""Build the Wahoo connection and profile-weight write services (#2101).

Each service reads the live configuration, database and domain owners from the
application context when it is used, so Wahoo credentials saved in the app apply
to the next call without a restart. The connection service is shared, so its
refresh lock serializes every caller; every other service is built fresh.
Pacecraft reads no Wahoo workouts (#4866): Wahoo is the profile-weight target.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from backend.app.context import AppContext
from backend.providers.wahoo_client import WahooClient
from backend.providers.wahoo_oauth import WahooOAuthClient
from backend.runtime import clock as runtime_clock
from backend.sync.wahoo_connection import (
    WahooConnectionService,
    WahooSecretRegistry,
)
from backend.sync.wahoo_weight_push import WahooWeightPushService


@dataclass(frozen=True)
class WahooConnectionServices:
    service: Callable[[], WahooConnectionService]


@dataclass(frozen=True)
class WahooSyncServices:
    client: Callable[[], WahooClient]
    weight_push_service: Callable[[], WahooWeightPushService]


def _utc_datetime() -> datetime:
    return datetime.now(UTC)


def build_wahoo_connection(
    ctx: AppContext,
    *,
    secret_registry: WahooSecretRegistry,
) -> WahooConnectionServices:
    """One connection service for the process, so token refreshes stay serialized.

    The composition root passes the secret registry the log redactor reads.
    """
    lock = threading.Lock()
    shared: WahooConnectionService | None = None

    def service() -> WahooConnectionService:
        nonlocal shared
        with lock:
            if shared is None:
                shared = WahooConnectionService(
                    config=ctx.config,
                    oauth=lambda: WahooOAuthClient(
                        ctx.config, ctx.provider_transport.json_http_client().request
                    ),
                    database_manager=ctx.database,
                    key_values=ctx.key_values,
                    utc_now=runtime_clock.utc_now,
                    secret_registry=secret_registry,
                    on_connected=lambda: None,
                )
            return shared

    return WahooConnectionServices(service)


def build_wahoo_sync(
    ctx: AppContext,
    *,
    connection: Callable[[], WahooConnectionService],
) -> WahooSyncServices:
    """The Wahoo client and the profile-weight write over the stored connection."""

    def client() -> WahooClient:
        """A transport bound to the stored, refreshable Wahoo token."""
        current = connection()
        return WahooClient(
            request=ctx.provider_transport.json_http_client().request,
            access_token=current.access_token,
            refresh_access_token=current.refresh_access_token,
            invalidate_access_token=current.invalidate_access_token,
        )

    def weight_push_service() -> WahooWeightPushService:
        """The profile-weight write after an entered weight changes (#3559)."""
        return WahooWeightPushService(
            ctx.database,
            client,
            lambda: connection().status(),
            lambda: _utc_datetime().isoformat(),
        )

    return WahooSyncServices(client, weight_push_service)
