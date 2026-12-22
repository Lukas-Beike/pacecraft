"""Build the bounded database backup and validated restore services."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.app.context import AppContext
from backend.athlete.profile import DEFAULT_PROFILE
from backend.backup.automatic import (
    DEFAULT_DIRECTORY,
    FAILURE_KEY,
    AutomaticBackups,
    backup_directory,
)
from backend.backup.database import (
    EXPORT_TIME_LIMIT_SECONDS,
    MAX_BACKUP_BYTES,
    MIN_EXPORT_FREE_BYTES,
    DatabaseBackupConfig,
    DatabaseBackupService,
)
from backend.backup.restore import (
    DatabaseRestoreConfig,
    DatabaseRestoreService,
    RestoreDependencies,
)
from backend.backup.restore_validation import (
    DatabaseRestoreValidationConfig,
    DatabaseRestoreValidationService,
)
from backend.db import row_factory
from backend.db.bootstrap import apply_startup_invariants
from backend.db.schema import configure_cipher, database_schema_is_current
from backend.runtime import clock as runtime_clock
from backend.runtime import maintenance as runtime_maintenance
from backend.sync.garmin_intervals_mirror import (
    keep_registry_after_restore,
    registry_before_restore,
)
from backend.sync.state import settle_interrupted_sync_state
from backend.sync.worker import shared_sync_job_wake_event


@dataclass(frozen=True)
class BackupServices:
    backup_service: Callable[[], DatabaseBackupService]
    restore_validation_service: Callable[[], DatabaseRestoreValidationService]
    restore_service: Callable[[], DatabaseRestoreService]
    # None when ``BACKUP_DIR=off`` (#3760).
    automatic_backups: Callable[[], AutomaticBackups | None]
    # Every directory that may hold automatic copies, also when switched off:
    # the confirmed purge (#3760).
    automatic_backup_copies: Callable[[], AutomaticBackups]
    # The nightly copy when due; the periodic loop runs it (#3760).
    run_nightly: Callable[[], None]
    # The automatic copies' state and the free disk space, for the push checks.
    server_state: Callable[[], dict[str, Any]]


def build_backup(ctx: AppContext) -> BackupServices:
    """Backup and restore over the live database; each call builds a fresh service."""

    def backup_service(directory: Path | None = None) -> DatabaseBackupService:
        return DatabaseBackupService(
            ctx.database(),
            DatabaseBackupConfig(
                database_path=ctx.database_path(),
                data_dir=directory or ctx.data_dir(),
                maximum_bytes=MAX_BACKUP_BYTES,
                minimum_free_bytes=MIN_EXPORT_FREE_BYTES,
                time_limit_seconds=EXPORT_TIME_LIMIT_SECONDS,
            ),
            ctx.logger,
            ctx.key_values,
        )

    def startup_invariants(db: Any) -> None:
        apply_startup_invariants(
            db,
            key_values=ctx.key_values,
            now=runtime_clock.utc_now(),
            default_profile_json=json.dumps(DEFAULT_PROFILE),
            settle_interrupted=settle_interrupted_sync_state,
        )

    def restore_validation_service() -> DatabaseRestoreValidationService:
        return DatabaseRestoreValidationService(
            DatabaseRestoreValidationConfig(
                data_dir=ctx.data_dir(),
                maximum_bytes=MAX_BACKUP_BYTES,
                app_password=ctx.config().app_password,
                sqlcipher_available=ctx.sqlcipher_available(),
                sqlite_backend=ctx.sqlite_backend,
                configure_cipher=configure_cipher,
                row_factory=row_factory,
                schema_is_current=database_schema_is_current,
                startup_invariants=startup_invariants,
            )
        )

    def nutrition_resend() -> Callable[[], Any]:
        # Before the swap: the days only the replaced diary holds (#4876), and
        # the Garmin mirror's live field registry (#5132).
        push = ctx.nutrition.intervals_push()
        replaced = push.days_before_restore()
        registry = registry_before_restore(ctx.database())

        def after_restore() -> None:
            push.resend_after_restore(replaced)
            keep_registry_after_restore(
                ctx.database(), registry, lambda: runtime_clock.utc_now()
            )

        return after_restore

    def restore_service() -> DatabaseRestoreService:
        return DatabaseRestoreService(
            RestoreDependencies(
                validation=restore_validation_service(),
                backup=backup_service(),
                database_manager=ctx.database,
                # Read live, like the maintenance decorators.
                maintenance_gate=runtime_maintenance.MAINTENANCE_GATE,
                profile_mutation_coordinator=ctx.profile_mutation_coordinator,
                sync_jobs=ctx.sync_job_queue.service(),
                sync_wake=shared_sync_job_wake_event(),
                config=DatabaseRestoreConfig(ctx.data_dir(), ctx.database_path()),
                redact=ctx.redactor.redact_text,
                diagnostics_suspended=lambda: ctx.diagnostic_capture.suspended(),
                logger=ctx.logger,
                refresh_credentials=ctx.refresh_config,
                nutrition_resend=nutrition_resend,
            )
        )

    def automatic_backups() -> AutomaticBackups | None:
        directory = backup_directory(ctx.config().backup_dir, ctx.data_dir())
        if directory is None:
            return None
        return AutomaticBackups(
            directory, ctx.database_path().name, backup_service, ctx.logger
        )

    def automatic_backup_copies() -> AutomaticBackups:
        default = ctx.data_dir() / DEFAULT_DIRECTORY
        directory = backup_directory(ctx.config().backup_dir, ctx.data_dir())
        return AutomaticBackups(
            directory or default,
            ctx.database_path().name,
            backup_service,
            ctx.logger,
            earlier=(default,),
        )

    def run_nightly() -> None:
        automatic = automatic_backups()
        if automatic is None:
            return
        with ctx.database().reader() as db:
            last_failure = ctx.key_values.get(db, FAILURE_KEY)
        automatic.run_nightly(ctx.clock.now(), last_failure, record_failure)

    def record_failure(value: dict[str, Any]) -> None:
        with ctx.database().unit_of_work() as db:
            ctx.key_values.set(db, FAILURE_KEY, json.dumps(value))

    def server_state() -> dict[str, Any]:
        """The automatic copies' summary and the data directory's free bytes (#3914)."""
        automatic = automatic_backups()
        with ctx.database().reader() as db:
            failure = ctx.key_values.get(db, FAILURE_KEY)
        try:
            free = shutil.disk_usage(ctx.data_dir()).free
        except OSError:
            free = None
        return {
            "automatic": {"enabled": False}
            if automatic is None
            else automatic.summary(datetime.now(UTC), failure),
            "free_bytes": free,
        }

    return BackupServices(
        backup_service,
        restore_validation_service,
        restore_service,
        automatic_backups,
        automatic_backup_copies,
        run_nightly,
        server_state,
    )
