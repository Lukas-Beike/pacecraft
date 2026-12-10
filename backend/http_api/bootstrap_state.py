"""Build the bounded public bootstrap response from local application state.

Pacecraft sends no plan, analysis or training state (#4866): the profile, the
provider connections and the sync state.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from backend.canonical.vocabulary import ProviderId
from backend.config import Config
from backend.db.manager import DatabaseManager
from backend.provider_credentials import WAHOO_TOKENS_KEY, garmin_tokens_connected
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
from backend.sync.provider_table import CONNECTION_LABELS
from backend.sync.wahoo_connection import connection_status


@dataclass(frozen=True)
class PublicBootstrapDependencies:
    database_manager: Callable[[], DatabaseManager]
    config: Config
    app_name: str
    app_version: str
    key_values: Any
    sync_state_repository: Callable[[], Any]
    profile_service: Callable[[], Any]
    provider_freshness_service: Callable[[], Any]
    garmin_sync_state_service: Callable[[], Any]
    garmin_sync_service: Callable[[], Any]
    sync_job_queue_service: Callable[[], Any]
    state_version_service: Callable[[], Any]
    garmin_projection_service: Callable[[], Any]
    diagnostic_capture: Any
    full_provider_resync_service: Callable[[], Any]
    sync_public_state_service: Callable[[], Any]
    sync_period_defaults: dict[str, int]
    all_sync_days: int
    provider_credentials: Callable[[], Any] | None = None


class PublicBootstrapService:
    """Own the complete, bounded and local-only browser bootstrap projection."""

    def __init__(self, dependencies: PublicBootstrapDependencies) -> None:
        self._dependencies = dependencies

    def read(self) -> dict[str, Any]:
        deps = self._dependencies
        # One read-only WAL snapshot serves every read below, including nested
        # service reads, so the projection is consistent without the writer. A
        # hidden write fails on the query-only
        # connection instead of racing.
        with deps.database_manager().read_snapshot() as db:
            profile = deps.profile_service().get()
            freshness = deps.provider_freshness_service().current(
                profile=profile,
                garmin_has_core_error=bool(
                    deps.garmin_sync_state_service().error_entries()
                ),
                garmin_tokenstore_exists=garmin_tokens_connected(
                    lambda key: deps.key_values.get_in_transaction(db, key),
                    deps.config.garmin_tokenstore,
                ),
                read_only=True,
            )
            jobs = deps.sync_job_queue_service().list()
            state_version_values = deps.state_version_service().versions()
            return {
                "state_versions": state_version_values,
                "app": {"name": deps.app_name, "version": deps.app_version},
                "profile": profile,
                ProviderId.GARMIN.value: deps.garmin_projection_service().public_state(),
                "diagnostic_capture": deps.diagnostic_capture.status(),
                ProviderId.INTERVALS.value: {
                    "configured": bool(deps.config.intervals_api_key)
                },
                "provider_freshness": freshness,
                "provider_ids": {
                    member.name.lower(): member.value for member in ProviderId
                },
                # Every provider card needs its name; only Garmin still syncs
                # through the registry (#4866), the others take their base label.
                "provider_labels": {
                    **CONNECTION_LABELS,
                    **{
                        descriptor.provider_id: descriptor.label
                        for descriptor in DEFAULT_PROVIDER_REGISTRY.all()
                    },
                },
                "garmin_sync": {
                    "running": deps.garmin_sync_service().running(),
                    "status": deps.key_values.get_in_transaction(
                        db, "garmin_sync_status"
                    )
                    or None,
                },
                "provider_resync": {
                    provider_id: deps.full_provider_resync_service().state(
                        provider_id, db
                    )
                    for _, provider_id in DEFAULT_PROVIDER_REGISTRY.full_resync_routes()
                },
                "sync": deps.sync_public_state_service().browser_state(
                    freshness=freshness,
                    jobs=jobs,
                    state_versions=state_version_values,
                ),
                "sync_settings": {
                    f"{provider_id}_days": deps.sync_state_repository().sync_period(
                        provider_id, deps.sync_period_defaults, deps.all_sync_days
                    )
                    for provider_id in DEFAULT_PROVIDER_REGISTRY.sync_period_defaults()
                },
                "configured": {
                    ProviderId.INTERVALS.value: bool(deps.config.intervals_api_key),
                },
                ProviderId.WAHOO.value: connection_status(
                    deps.config,
                    deps.key_values.get_in_transaction(db, WAHOO_TOKENS_KEY),
                ),
                "credentials": (
                    deps.provider_credentials().status()
                    if deps.provider_credentials is not None
                    else None
                ),
            }
