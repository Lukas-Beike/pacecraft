"""Local privacy deletion, the privacy export and their builder."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.athlete.profile import DEFAULT_PROFILE, ProfileService
from backend.backup.automatic import AutomaticBackups
from backend.backup.database import EXPORT_TIME_LIMIT_SECONDS, MIN_EXPORT_FREE_BYTES
from backend.backup.export import (
    PrivacyArchiveExportConfig,
    PrivacyArchiveExportService,
)
from backend.backup.recovery_copies import RecoveryCopies
from backend.db.manager import DatabaseManager, secure_deletion
from backend.db.repositories import KeyValueRepository
from backend.diagnostics.logs import RecentLogEntriesService
from backend.errors import AppError
from backend.provider_credentials import (
    GARMIN_TOKENSTORE_DISCONNECTED,
    GARMIN_TOKENSTORE_STATE_KEY,
)
from backend.runtime import clock as runtime_clock
from backend.runtime import maintenance as runtime_maintenance
from backend.runtime.maintenance import MaintenanceGate

MAX_PRIVACY_EXPORT_BYTES = 100_000_000
PRIVACY_DELETE_CONFIRMATION_TEXT = "LOKALE DATEN LÖSCHEN"

PRIVACY_DELETE_SCOPE = (
    ("chats", "Coach-Werkzeug- und Aktionsprotokolle", ("coach_commands",)),
    ("snapshots", "Provider-Snapshots", ("snapshots",)),
    (
        "nutrition",
        "Ernährungsprotokolle und Kalorientracking",
        (
            "nutrition_logs",
            "nutrition_sync_dates",
            "nutrition_templates",
            "nutrition_products",
            # The race fuelling plans (#4913).
            "race_fuelling_plans",
            # The gut tolerance of fuelled sessions (#4925).
            "session_tolerance",
            # The athlete's marks of diary days (#4922).
            "diary_day_marks",
            # The cook of each saved pot (#5000).
            "pot_cooks",
        ),
    ),
    ("sessions", "Anmeldesitzungen", ("sessions",)),
    (
        "settings",
        "Profil, Einstellungen, Zugangsdaten, Garmin-Verbindung und Garmin-Tokens, Syncstatus und lokale Caches",
        ("kv",),
    ),
    ("history", "Lokale Änderungshistorie", ("change_history",)),
    (
        "provider_status",
        "Bereinigter Provider-Refresh-Verlauf",
        (
            "provider_refresh_history",
            "sync_job_items",
            "sync_jobs",
            "provider_sync_cursors",
        ),
    ),
    (
        "provider_data",
        "Garmin-Aktivitäten, Beobachtungen, Provider-Records und Körperwert-Verknüpfungen",
        (
            "observations",
            "garmin_activities",
            "provider_records",
            # The weight and body fat links to Garmin and Wahoo (#3403, #3559).
            "remote_links",
        ),
    ),
)
# Not a database table: files beside the database, reported next to the categories.
RECOVERY_COPIES_CATEGORY = "recovery_copies"
RECOVERY_COPIES_LABEL = (
    "Wiederherstellungskopien der Datenbank und Bereinigungsmarkierung"
)
# The automatic nightly and pre-migration copies (athlete, 2026-11-20, #3760).
AUTOMATIC_BACKUPS_CATEGORY = "automatic_backups"
AUTOMATIC_BACKUPS_LABEL = "Automatische Datenbanksicherungen"
# The server log files beside the database, erased last (#2137, G-209).
LOG_FILES_CATEGORY = "server_logs"
LOG_FILES_LABEL = "Server-Protokolldateien"
PRIVACY_REMOTE_SCOPE = (
    "Intervals.icu-Trainings-, Kalender- und Bibliotheksdaten bleiben unverändert.",
    (
        "Garmin-Konto und Garmin-Daten bleiben unverändert. Eine ältere "
        "Garmin-Token-Datei im Datenverzeichnis bleibt erhalten, wird aber nicht "
        "mehr verwendet."
    ),
    (
        "Wahoo-Konto und Wahoo-Daten bleiben unverändert; der Zugriff dieser "
        "App wird bei Wahoo widerrufen."
    ),
    "Eine bei OpenAI gespeicherte Konversation bleibt dort; diese App löscht sie nicht.",
)


@dataclass(frozen=True)
class PrivacyDeleteDependencies:
    database_manager: DatabaseManager
    key_value_repository: KeyValueRepository
    maintenance_gate: MaintenanceGate
    profile_mutation_coordinator: AbstractContextManager[Any]
    logger: logging.Logger
    diagnostics_suspended: Callable[[], AbstractContextManager[None]]
    # Re-derives the runtime configuration once stored credentials are wiped.
    refresh_credentials: Callable[[], Any] | None = None
    # Discards a pending Garmin MFA login so it cannot store tokens afterwards.
    cancel_garmin_login: Callable[[], None] | None = None
    # Best-effort Wahoo disconnect: bumps the connection generation and revokes
    # the grant at Wahoo before the stored tokens are wiped.
    disconnect_wahoo: Callable[[], dict[str, Any]] | None = None
    # Copies saved by a restore or by the Intervals.icu purge of an earlier
    # release; erased with the data.
    recovery_copies: RecoveryCopies | None = None
    # The automatic database copies; erased with the data (#3760).
    automatic_backups: AutomaticBackups | None = None
    # The server log files; erased after everything else, so no later warning
    # of this erasure is lost.
    log_files: RecentLogEntriesService | None = None
    utc_now: Callable[[], str] = lambda: datetime.now(UTC).isoformat()


class PrivacyDeleteService:
    """Own the preview and maintenance-gated deletion of local user data."""

    def __init__(self, dependencies: PrivacyDeleteDependencies):
        self._dependencies = dependencies

    @staticmethod
    def _counts(db: Any) -> dict[str, int]:
        counts: dict[str, int] = {}
        for category, _label, tables in PRIVACY_DELETE_SCOPE:
            counts[category] = sum(
                int(
                    db.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()[
                        "count"
                    ]
                )
                for table in tables
            )
        return counts

    def preview(self) -> dict[str, Any]:
        dependencies = self._dependencies
        with dependencies.database_manager.read_snapshot() as db:
            counts = self._counts(db)
        categories = [
            {"id": category, "label": label, "records": counts[category]}
            for category, label, _tables in PRIVACY_DELETE_SCOPE
        ]
        if dependencies.recovery_copies is not None:
            categories.append(
                {
                    "id": RECOVERY_COPIES_CATEGORY,
                    "label": RECOVERY_COPIES_LABEL,
                    "records": dependencies.recovery_copies.count(),
                }
            )
        if dependencies.automatic_backups is not None:
            categories.append(
                {
                    "id": AUTOMATIC_BACKUPS_CATEGORY,
                    "label": AUTOMATIC_BACKUPS_LABEL,
                    "records": len(dependencies.automatic_backups.copies()),
                }
            )
        if dependencies.log_files is not None:
            categories.append(
                {
                    "id": LOG_FILES_CATEGORY,
                    "label": LOG_FILES_LABEL,
                    "records": dependencies.log_files.count(),
                }
            )
        return {
            "status": "preview",
            "confirmation_text": PRIVACY_DELETE_CONFIRMATION_TEXT,
            "categories": categories,
            "remote_untouched": list(PRIVACY_REMOTE_SCOPE),
        }

    def _reclaim_after_commit(self) -> None:
        """Drop the deleted pages from the database file and the WAL.

        Runs after the commit under the held maintenance gate. The delete is
        already durable, so a failure is logged and never fails the request;
        both statements are atomic and leave the data unchanged on error. The
        manager's writer excludes every other write; VACUUM cannot run inside a
        unit of work, so no lock or outer transaction wraps it.
        """
        dependencies = self._dependencies
        try:
            complete = dependencies.database_manager.reclaim_space()
        except Exception as exc:  # noqa: BLE001 - the committed delete stands
            dependencies.logger.warning(
                "Deleted database pages could not be reclaimed",
                extra={
                    "event": "privacy_space_reclaim_failed",
                    "context": {"error_class": type(exc).__name__},
                },
            )
            return
        if complete is False:
            dependencies.logger.warning(
                "Deleted database pages stay in the write-ahead log",
                extra={"event": "privacy_space_reclaim_incomplete"},
            )

    def _erase_copies(self, deleted_counts: dict[str, int]) -> tuple[int, int]:
        """Erase the recovery copies and the automatic backups (#3760).

        Returns how many of each could not be removed; a failure is logged,
        never raised.
        """
        failed = {RECOVERY_COPIES_CATEGORY: 0, AUTOMATIC_BACKUPS_CATEGORY: 0}
        owners = (
            (RECOVERY_COPIES_CATEGORY, self._dependencies.recovery_copies),
            (AUTOMATIC_BACKUPS_CATEGORY, self._dependencies.automatic_backups),
        )
        for category, owner in owners:
            if owner is None:
                continue
            erased = owner.erase()
            deleted_counts[category] = erased.removed
            failed[category] = erased.failed
            if erased.failed:
                self._dependencies.logger.warning(
                    "Recovery copies could not be deleted",
                    extra={
                        "event": "privacy_recovery_copy_delete_failed",
                        "context": {"category": category, "failed": erased.failed},
                    },
                )
        return failed[RECOVERY_COPIES_CATEGORY], failed[AUTOMATIC_BACKUPS_CATEGORY]

    def _erase_log_files(self, deleted_counts: dict[str, int]) -> bool:
        """Erase the server log files last; report a failure, never raise it."""
        log_files = self._dependencies.log_files
        if log_files is None:
            return False
        try:
            count = log_files.count()
            log_files.clear()
        except OSError as exc:
            self._dependencies.logger.warning(
                "Server log files could not be deleted",
                extra={
                    "event": "privacy_log_files_delete_failed",
                    "context": {"error_class": type(exc).__name__},
                },
            )
            return True
        deleted_counts[LOG_FILES_CATEGORY] = count
        return False

    def delete(self, confirm: Any) -> dict[str, Any]:
        if confirm != PRIVACY_DELETE_CONFIRMATION_TEXT:
            raise AppError(
                400,
                "Zum Löschen muss LOKALE DATEN LÖSCHEN bestätigt werden.",
            )
        dependencies = self._dependencies
        with (
            dependencies.maintenance_gate.restore(),
            dependencies.profile_mutation_coordinator,
        ):
            if dependencies.cancel_garmin_login is not None:
                dependencies.cancel_garmin_login()
            wahoo_revoke_attempted = False
            wahoo_revoked = False
            if dependencies.disconnect_wahoo is not None:
                try:
                    outcome = dependencies.disconnect_wahoo()
                    wahoo_revoke_attempted = bool(
                        outcome.get("remote_revoke_attempted")
                    )
                    wahoo_revoked = bool(outcome.get("remote_revoked"))
                except Exception:
                    # The purge completes; the kv wipe below drops the tokens anyway.
                    wahoo_revoke_attempted = True
                    dependencies.logger.warning(
                        "Wahoo grant could not be revoked",
                        extra={"event": "privacy_wahoo_revoke_failed"},
                        exc_info=True,
                    )
            # Flushes stay blocked from before the delete until the cache is dropped,
            # so deleted diagnostics are neither served nor written back.
            with (
                dependencies.diagnostics_suspended(),
                dependencies.database_manager.unit_of_work() as db,
                secure_deletion(db),
            ):
                deleted_counts = self._counts(db)
                deleted_tables = dict.fromkeys(
                    table
                    for _category, _label, tables in PRIVACY_DELETE_SCOPE
                    for table in tables
                )
                for table in deleted_tables:
                    db.execute(f"DELETE FROM {table}")
                db.execute("DELETE FROM kv")
                # Keep a preserved legacy Garmin token file from being re-imported.
                dependencies.key_value_repository.set(
                    db, GARMIN_TOKENSTORE_STATE_KEY, GARMIN_TOKENSTORE_DISCONNECTED
                )
                dependencies.key_value_repository.set(
                    db, "profile", json.dumps(DEFAULT_PROFILE)
                )
            self._reclaim_after_commit()
            # After the commit: a failed erase never leaves a half-wiped database.
            recovery_copies_failed, automatic_backups_failed = self._erase_copies(
                deleted_counts
            )
            if dependencies.refresh_credentials is not None:
                dependencies.refresh_credentials()
            log_files_failed = self._erase_log_files(deleted_counts)
            return {
                "status": "ok",
                "local_data_deleted": True,
                "deleted_categories": deleted_counts,
                "recovery_copies_failed": recovery_copies_failed,
                "automatic_backups_failed": automatic_backups_failed,
                "log_files_failed": log_files_failed,
                "wahoo_revoke_attempted": wahoo_revoke_attempted,
                "wahoo_revoked": wahoo_revoked,
                "remote_untouched": list(PRIVACY_REMOTE_SCOPE),
            }


@dataclass(frozen=True)
class PrivacyServices:
    delete_service: Callable[[], PrivacyDeleteService]
    archive_export_service: Callable[[], PrivacyArchiveExportService]


def build_privacy(
    *,
    database_manager: Callable[[], DatabaseManager],
    profile_service: Callable[[], ProfileService],
    local_now: Callable[[], datetime],
    diagnostics_suspended: Callable[[], AbstractContextManager[None]],
    refresh_credentials: Callable[[], Any],
    cancel_garmin_login: Callable[[], None],
    disconnect_wahoo: Callable[[], dict[str, Any]],
    files_beside_database: Callable[
        [], tuple[RecentLogEntriesService, AutomaticBackups | None]
    ],
) -> PrivacyServices:
    """The privacy export and the maintenance-gated local data purge.

    The database path and its directory come from the live database manager,
    and the lock, gate, key-value store and clock are the process-wide owners.

    Every owner is read when a service is built, so a restore, a swapped data
    directory or a replaced gate is seen by the next call. The late owners
    (diagnostics, Garmin, Wahoo) are only reached when the purge runs.
    """

    key_values = KeyValueRepository(runtime_clock.utc_now)
    logger = logging.getLogger("intervals_coach")

    def database_path() -> Path:
        return database_manager().path

    def data_dir() -> Path:
        return database_path().parent

    def delete_service() -> PrivacyDeleteService:
        log_files, automatic_backups = files_beside_database()
        return PrivacyDeleteService(
            PrivacyDeleteDependencies(
                database_manager=database_manager(),
                key_value_repository=key_values,
                maintenance_gate=runtime_maintenance.MAINTENANCE_GATE,
                profile_mutation_coordinator=profile_service().mutation_coordinator,
                logger=logger,
                diagnostics_suspended=diagnostics_suspended,
                refresh_credentials=refresh_credentials,
                cancel_garmin_login=cancel_garmin_login,
                disconnect_wahoo=disconnect_wahoo,
                recovery_copies=RecoveryCopies(data_dir(), database_path().name),
                automatic_backups=automatic_backups,
                log_files=log_files,
                utc_now=runtime_clock.utc_now,
            )
        )

    def archive_export_service() -> PrivacyArchiveExportService:
        return PrivacyArchiveExportService(
            database_manager(),
            key_values,
            profile_service(),
            PrivacyArchiveExportConfig(
                data_dir(),
                database_path(),
                lambda: local_now().date(),
                runtime_clock.utc_now,
                maximum_bytes=MAX_PRIVACY_EXPORT_BYTES,
                minimum_free_bytes=MIN_EXPORT_FREE_BYTES,
                time_limit_seconds=EXPORT_TIME_LIMIT_SECONDS,
            ),
        )

    return PrivacyServices(delete_service, archive_export_service)
