"""The public projection of the Garmin connection and sync status."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from backend.canonical.vocabulary import GARMIN_ID
from backend.config import Config
from backend.db.manager import DatabaseManager
from backend.db.repositories import KeyValueRepository
from backend.observability import Redactor
from backend.performance import freshness as performance_freshness
from backend.performance.freshness import GarminSyncStatus
from backend.provider_credentials import garmin_tokens_connected
from backend.providers.garmin import GarminClientFactory
from backend.sync.garmin import (
    GarminPayloadService,
    GarminSyncStateService,
)
from backend.sync.garmin_personal_status import personal_key_state
from backend.sync.garmin_service import GarminSyncService
from backend.sync.state import last_sync_key


class GarminProjectionService:
    """Build the read-only Garmin state view from explicitly owned dependencies."""

    def __init__(
        self,
        config: Config,
        garmin_payload_service: GarminPayloadService,
        garmin_sync_service: GarminSyncService,
        garmin_sync_state_service: GarminSyncStateService,
        garmin_client_factory: GarminClientFactory,
        database_manager: DatabaseManager,
        key_value_repository: KeyValueRepository,
        redactor: Redactor,
        local_now: Callable[[], datetime],
    ) -> None:
        self._config = config
        self._garmin_payload_service = garmin_payload_service
        self._garmin_sync_service = garmin_sync_service
        self._garmin_sync_state_service = garmin_sync_state_service
        self._garmin_client_factory = garmin_client_factory
        self._database_manager = database_manager
        self._key_value_repository = key_value_repository
        self._redactor = redactor
        self._local_now = local_now

    def _personal_api_state(self, today: date) -> dict[str, Any]:
        """Personal API key state; absent without a key (bounded bootstrap)."""
        if not self._config.garmin_personal_api_key:
            return {}
        return {
            "personal_api": personal_key_state(
                self._config,
                today,
                rejected=self._garmin_sync_state_service.personal_key_rejected(),
            )
        }

    def public_state(self, status: GarminSyncStatus | None = None) -> dict[str, Any]:
        """Project the Garmin card: ``status`` is the caller's own read of the sync status."""
        if status is None:
            status = self._garmin_payload_service.sync_status()
        today = self._local_now().date()
        parsed_error = self._garmin_sync_state_service.error_entries() or None
        parsed_error = self._redactor.sanitize_log_value(parsed_error)
        with self._database_manager.reader() as db:
            last_sync_at = self._key_value_repository.get(db, last_sync_key(GARMIN_ID))
            tokens_connected = garmin_tokens_connected(
                lambda key: self._key_value_repository.get(db, key),
                self._config.garmin_tokenstore,
            )

        return {
            "available": self._garmin_sync_service.available(),
            "configured": bool(
                self._config.garmin_fixture_path
                or self._config.garmin_email
                or self._config.garmin_personal_api_key
                or tokens_connected
            ),
            "source": status.source
            or ("library" if self._garmin_client_factory.available() else None),
            "last_sync_at": last_sync_at,
            "last_error": parsed_error,
            **self._personal_api_state(today),
            "pagination": dict(status.pagination),
            "source_freshness": performance_freshness.garmin_source_freshness(
                status, today
            ),
        }
