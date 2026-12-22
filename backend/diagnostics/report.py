"""Privacy-safe projection of the application's diagnostic report."""

from __future__ import annotations

import functools
import logging
import platform
import re
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from backend.athlete.profile import ProfileService, timezone_name
from backend.backup.automatic import FAILURE_KEY, AutomaticBackups
from backend.backup.database import backup_summary
from backend.backup.recovery_copies import RecoveryCopies
from backend.canonical.garmin_payload import RETIRED_SNAPSHOT_KEY, STATE_KEY
from backend.canonical.vocabulary import ProviderId
from backend.coach.mcp_credentials import stored_scope_counts
from backend.coach.mcp_surface import SKILL_VERSION
from backend.config import Config
from backend.db.manager import DatabaseManager, kept_read_counts
from backend.db.repositories import KeyValueRepository
from backend.diagnostics.history import CoachDiagnosticHistoryService
from backend.diagnostics.logs import RecentLogEntriesService
from backend.diagnostics.provider_sync import (
    summarize_garmin_errors,
    summarize_provider_sync,
)
from backend.diagnostics.wahoo_state import summarize_wahoo
from backend.observability import (
    DIAGNOSTIC_CAPTURE_ENTRIES_KEY,
    DiagnosticCapture,
    Redactor,
)
from backend.provider_credentials import garmin_tokens_connected
from backend.providers.garmin import GarminClientFactory
from backend.push.service import diagnostics as push_diagnostics
from backend.runtime.memory import process_memory, process_settings
from backend.sync.freshness import ProviderFreshnessService
from backend.sync.garmin import (
    GarminFixtureLoader,
    GarminSyncStateService,
)
from backend.sync.garmin_body_push import summarize_body_push
from backend.sync.garmin_call_counts import summarize_calls
from backend.sync.garmin_intervals_mirror import summarize_garmin_mirror
from backend.sync.garmin_projection_service import GarminProjectionService
from backend.sync.garmin_summary_keys import summarize_summary_keys
from backend.sync.garmin_wellness_history import summarize_daily_calories
from backend.sync.intervals_nutrition_push import summarize_nutrition_push
from backend.sync.wahoo_weight_push import summarize_weight_push

LOGGER = logging.getLogger("intervals_coach")


@dataclass(frozen=True)
class DiagnosticReportDependencies:
    """Concrete application owners required to compose a diagnostic report."""

    database_manager: DatabaseManager
    key_values: KeyValueRepository
    config: Config
    app_name: str
    app_version: str
    utc_now: Callable[[], str]
    garmin_projection: GarminProjectionService
    garmin_client_factory: GarminClientFactory
    garmin_fixture_loader: GarminFixtureLoader
    coach_history: CoachDiagnosticHistoryService
    redactor: Redactor
    provider_freshness: ProviderFreshnessService
    profile: ProfileService
    garmin_sync_state: GarminSyncStateService
    recent_logs: RecentLogEntriesService
    diagnostic_capture: DiagnosticCapture
    # The Garmin change check's counts and times (#2372).
    garmin_change_check: Callable[[], dict[str, Any]] | None = None
    # The slowest API routes by pattern since start (#3017).
    slowest_routes: Callable[[], list[dict[str, Any]]] | None = None
    # MCP calls, sizes, denials and revisions since start (#4401).
    mcp_usage: Callable[[], dict[str, Any]] | None = None
    # Waits of the heavy view reads for their gate, counts only (#3029).
    heavy_read_gate: Callable[[], dict[str, Any]] | None = None
    # The adaptive expenditure's basis in the read snapshot, counts only (#3100).
    energy_balance: Callable[[Any], dict[str, Any]] | None = None
    # Garmin day steps of the last week and today's state, counts only (#4457).
    garmin_day_steps: Callable[[Any], dict[str, Any]] = lambda _db: {}
    # Why closed days lack a Verlauf expenditure, counts only (#3157).
    expenditure_gaps: Callable[[Any], dict[str, Any]] | None = None
    # The database file: its sizes, free space and recovery copies (#2848).
    database_path: Callable[[], Path] | None = None
    # The automatic database copies, None when switched off (#3760).
    automatic_backups: Callable[[], AutomaticBackups | None] | None = None


# Large kv values whose stored size the report shows: the Garmin state, the
# retired Garmin snapshot a migrated database keeps, and the diagnostic capture.
_PAYLOAD_KEYS = (STATE_KEY, RETIRED_SNAPSHOT_KEY, DIAGNOSTIC_CAPTURE_ENTRIES_KEY)
_VERSION = re.compile(r"\d{1,5}(?:\.\d{1,5}){1,3}")


def _mcp_summary(deps: DiagnosticReportDependencies, db: Any) -> dict[str, Any]:
    """MCP use since start, the stored accesses per level (#4519) and the skill
    version (#4401)."""
    usage = deps.mcp_usage() if deps.mcp_usage else {}
    return {
        **usage,
        "credentials_by_scope": stored_scope_counts(deps.key_values, db),
        "skill_version": SKILL_VERSION,
    }


class DiagnosticReportService:
    """Orchestrate existing local projections into the diagnostics API shape."""

    def __init__(self, dependencies: DiagnosticReportDependencies) -> None:
        self._deps = dependencies

    def _get_value(self, db: Any, key: str) -> str | None:
        return self._deps.key_values.get(db, key)

    def _database_counts(self, db: Any) -> dict[str, Any]:
        def count(table: str) -> int:
            return db.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()[
                "count"
            ]

        counts: dict[str, Any] = {
            "change_history": count("change_history"),
            # Eaten diary entries, so a release shows the diary kept its rows (#3234);
            # draft meals expire and are no kept data (#4932).
            "nutrition_logs": count("nutrition_logs WHERE planned = 0"),
            # Weights the athlete entered by hand that reads serve (#3252).
            "entered_weights": count(
                "observations WHERE metric = 'weight' AND provider IS NULL "
                "AND source_kind = 'athlete_entered' AND state = 'active'"
            ),
            # Body fats the athlete entered as a percentage (#3402).
            "entered_body_fats": count(
                "observations WHERE metric = 'body_fat' AND provider IS NULL "
                "AND source_kind = 'athlete_entered' AND state = 'active'"
            ),
        }
        counts["stored_payload_bytes"] = self._stored_payload_bytes(db)
        return counts | self._storage()

    def _storage(self) -> dict[str, int | None]:
        """Database and write-ahead log sizes and free space beside them (stat only).

        Unknown (``None``) without a database path, so a reader sees the gap.
        """
        if self._deps.database_path is None:
            return dict.fromkeys(("file_bytes", "wal_bytes", "data_dir_free_bytes"))
        path = self._deps.database_path()

        def size(file: Path) -> int | None:
            try:
                return int(file.stat().st_size)
            except OSError:
                return None

        try:
            free: int | None = shutil.disk_usage(path.parent).free
        except OSError:
            free = None
        return {
            "file_bytes": size(path),
            "wal_bytes": size(path.with_name(path.name + "-wal")),
            "data_dir_free_bytes": free,
        }

    @staticmethod
    def _stored_payload_bytes(db: Any) -> dict[str, int]:
        # octet_length uses stored byte lengths without fetching the payloads.
        rows = db.execute(
            "SELECT key, octet_length(value) AS bytes FROM kv "
            f"WHERE key IN ({', '.join('?' for _ in _PAYLOAD_KEYS)})",
            _PAYLOAD_KEYS,
        ).fetchall()
        stored = {row["key"]: row["bytes"] for row in rows}
        return {key: stored.get(key, 0) for key in _PAYLOAD_KEYS}

    def _local_today(self, profile: dict[str, Any]) -> str:
        """The athlete's local day, as the Garmin past-workout removal uses it."""
        zone = ZoneInfo(timezone_name(profile.get("timezone")))
        return (
            datetime.fromisoformat(self._deps.utc_now())
            .astimezone(zone)
            .date()
            .isoformat()
        )

    def _backup(self, db: Any, now: datetime) -> dict[str, Any]:
        """The newest downloaded backup and the automatic copies (#3760)."""
        automatic = (
            self._deps.automatic_backups() if self._deps.automatic_backups else None
        )
        return {
            **backup_summary(self._deps.key_values, db, now),
            "automatic": {"enabled": False}
            if automatic is None
            else automatic.summary(now, self._deps.key_values.get(db, FAILURE_KEY)),
        }

    def _recovery_copies(self) -> dict[str, Any]:
        if self._deps.database_path is None:
            return {"available": False}
        path = self._deps.database_path()
        return RecoveryCopies(path.parent, path.name).summary()

    def clear(self) -> dict[str, Any]:
        """Clear the captured technical diagnostic entries."""
        return self._deps.diagnostic_capture.clear()

    @staticmethod
    def _section(name: str, build: Callable[[], Any]) -> Any:
        """Build one report section; a failing one must not break the endpoint."""
        try:
            return build()
        except Exception as exc:  # noqa: BLE001 - one bad row must not hide the report.
            LOGGER.warning(
                "Diagnostics section unavailable",
                extra={
                    "event": "diagnostics_section_unavailable",
                    "context": {"section": name, "error_type": type(exc).__name__},
                },
            )
            return {"status": "unavailable"}

    @staticmethod
    def _library_version(db: Any, query: str, column: str) -> str | None:
        """The leading dotted number of what the connection reports, else None."""
        row = db.execute(query).fetchone()
        number = str((row or {}).get(column) or "").split(" ")[0]
        return number if _VERSION.fullmatch(number) else None

    @staticmethod
    def _schema_version(db: Any) -> int:
        return int(db.execute("PRAGMA user_version").fetchone()["user_version"])

    def report(self) -> dict[str, Any]:
        deps = self._deps
        section = self._section
        # Read once per report, by the sections that need it.
        athlete_profile = functools.cache(deps.profile.get)
        diagnostic_capture_entries = deps.diagnostic_capture.entries()
        diagnostic_capture_status = deps.diagnostic_capture.status()
        # Reading the rotated log files must not hold the WAL snapshot open.
        log_entries = deps.recent_logs.report_entries()
        # The report only reads, so it takes one WAL snapshot instead of the writer.
        with deps.database_manager.read_snapshot() as db:
            garmin_status = section(
                ProviderId.GARMIN.value, deps.garmin_projection.public_state
            )

            def configuration() -> dict[str, Any]:
                return {
                    "intervals_configured": bool(deps.config.intervals_api_key),
                    "garmin_library_available": deps.garmin_client_factory.available(),
                    "garmin_configured": garmin_status.get("configured"),
                    "garmin_fixture_configured": deps.garmin_fixture_loader.path()
                    is not None,
                }

            def sync() -> dict[str, Any]:
                return {
                    "last_error": deps.redactor.redact_text(
                        self._get_value(db, "last_sync_error") or ""
                    )
                    or None,
                    "providers": summarize_provider_sync(db),
                }

            def provider_freshness() -> Any:
                return deps.provider_freshness.current(
                    profile=athlete_profile(),
                    garmin_has_core_error=bool(deps.garmin_sync_state.error_entries()),
                    garmin_tokenstore_exists=garmin_tokens_connected(
                        lambda key: deps.key_values.get(db, key),
                        deps.config.garmin_tokenstore,
                    ),
                    read_only=True,
                )

            def database() -> dict[str, Any]:
                return {
                    "schema_version": self._schema_version(db),
                    **self._database_counts(db),
                }

            def local_day() -> date:
                return date.fromisoformat(self._local_today(athlete_profile()))

            key_values = deps.key_values
            return {
                "generated_at": deps.utc_now(),
                "app": {"name": deps.app_name, "version": deps.app_version},
                "runtime": {
                    "python": ".".join(map(str, sys.version_info[:3])),
                    # The libraries the open connection runs on, versions only (#4571).
                    "libraries": {
                        "sqlite": self._library_version(
                            db, "SELECT sqlite_version() AS version", "version"
                        ),
                        "sqlcipher": self._library_version(
                            db, "PRAGMA cipher_version", "cipher_version"
                        ),
                    },
                    "platform": platform.platform(),
                    "process_memory": process_memory(),
                    **process_settings(),
                    "reader_slots": deps.database_manager.reader_slot_waits(),
                    # Commit-keyed read caches: served, read afresh, waited for, and the
                    # committed revisions since start (their rate is the commit rate; #4623).
                    "read_caches": kept_read_counts()
                    | {"write_revision": deps.database_manager.write_revision},
                    "heavy_read_gate": deps.heavy_read_gate()
                    if deps.heavy_read_gate
                    else {},
                    # Route patterns only: no ids, no query (#3017).
                    "slowest_routes": deps.slowest_routes()
                    if deps.slowest_routes
                    else [],
                },
                "recovery_copies": section("recovery_copies", self._recovery_copies),
                # The newest backup the app made, before a schema release (#2996).
                "backup": section(
                    "backup",
                    lambda: self._backup(db, datetime.fromisoformat(deps.utc_now())),
                ),
                "configuration": section("configuration", configuration),
                "coach_commands": section("coach_commands", deps.coach_history.history),
                "sync": section("sync", sync),
                ProviderId.GARMIN.value: garmin_status,
                "provider_freshness": section("provider_freshness", provider_freshness),
                # The Garmin error entries of the last sync by source and code, counts only (#4735).
                "garmin_errors": section(
                    "garmin_errors",
                    lambda: summarize_garmin_errors(
                        deps.garmin_sync_state.error_entries()
                    ),
                ),
                "database": section("database", database),
                "energy_balance": section(
                    "energy_balance",
                    lambda: deps.energy_balance(db) if deps.energy_balance else {},
                ),
                "garmin_day_steps": section(
                    "garmin_day_steps",
                    lambda: deps.garmin_day_steps(db),
                ),
                ProviderId.WAHOO.value: section(
                    ProviderId.WAHOO.value,
                    lambda: summarize_wahoo(
                        key_values,
                        db,
                        deps.config,
                        deps.redactor.redact_text,
                        datetime.fromisoformat(deps.utc_now()),
                    ),
                ),
                # Web Push, counts only: never keys or endpoints (#3914).
                "push_notifications": section(
                    "push_notifications",
                    lambda: push_diagnostics(key_values, db),
                ),
                # Past Garmin days without daily calories, counts only (#3157).
                "garmin_daily_calories": section(
                    "garmin_daily_calories",
                    lambda: summarize_daily_calories(db, local_day()),
                ),
                # Key names and value types of the stored daily summary, no values (#4798).
                "garmin_summary_keys": section(
                    "garmin_summary_keys",
                    lambda: summarize_summary_keys(db, local_day()),
                ),
                "nutrition_expenditure_gaps": section(
                    "nutrition_expenditure_gaps",
                    lambda: deps.expenditure_gaps(db) if deps.expenditure_gaps else {},
                ),
                # The entered body days mirrored to Garmin, counts only (#3403).
                "garmin_body_push": section(
                    "garmin_body_push", lambda: summarize_body_push(db)
                ),
                # The diary days sent to Intervals.icu wellness, counts only (#4867).
                "intervals_nutrition_push": section(
                    "intervals_nutrition_push",
                    lambda: summarize_nutrition_push(db),
                ),
                # Garmin values in Pacecraft's own Intervals.icu fields, counts
                # only (#5132).
                "garmin_intervals_mirror": section(
                    "garmin_intervals_mirror",
                    lambda: summarize_garmin_mirror(db),
                ),
                # MCP use, budgets and skill version, counts only (#4401).
                "mcp": section("mcp", lambda: _mcp_summary(deps, db)),
                # The Wahoo profile-weight write, counts only (#3559).
                "wahoo_weight_push": section(
                    "wahoo_weight_push", lambda: summarize_weight_push(db)
                ),
                "garmin_change_check": section(
                    "garmin_change_check",
                    deps.garmin_change_check or (lambda: {"active": False}),
                ),
                # Garmin calls of the last hour and day, by transport and method (#4765).
                "garmin_calls": section(
                    "garmin_calls",
                    lambda: summarize_calls(db, datetime.fromisoformat(deps.utc_now())),
                ),
                "logs": log_entries,
                "debug_capture": {
                    **diagnostic_capture_status,
                    "entries": diagnostic_capture_entries,
                },
                "note": (
                    "Die Diagnose enthält technische Anfrageformen, Provider-Metadaten und "
                    "Fehlerdetails. Anfragen an Garmin, Wahoo, Intervals.icu und weitere "
                    "Dienste sowie alle Antworten werden nur als Form gespeichert "
                    "(Feldnamen, Typen, Längen), nie mit Werten. Zugangsdaten, "
                    "Schlüssel, Tokens und Sitzungsdaten werden vor dem "
                    "Speichern entfernt. Binäre Inhalte werden ausgelassen; Einträge älter "
                    "als 7 Tage entfallen; Größenlimits und Kürzungen sind ausgewiesen."
                ),
            }
