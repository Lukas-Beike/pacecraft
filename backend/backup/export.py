"""Local backup serialization and privacy archive creation."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

from backend import change_history
from backend.canonical import garmin_payload
from backend.db import coach_store, garmin_store
from backend.errors import AppError
from backend.observability import sanitized_provider_payload
from backend.provider_credentials import (
    CREDENTIAL_KV_KEYS,
    PROVIDER_CREDENTIALS_KEY,
    stored_visible_settings,
)

if TYPE_CHECKING:
    from backend.athlete.profile import ProfileService
    from backend.db.manager import DatabaseManager
    from backend.db.repositories import KeyValueRepository

# The retired weather cache (#4866) stays out of application_state.json.
RETIRED_WEATHER_CACHE_KEY = "weather_cache"


PayloadDecoder = Callable[[Any], Any]
Clock = Callable[[], float]
TimeoutErrorFactory = Callable[[], Exception]

# Version 3 adds activity_feedback.provider (schema v7) to activity_feedback.jsonl.
# Version 4 adds remote_links.jsonl and competition_sync_tombstones.provider
# (schema v8).
# Version 5 exports stored sports in the canonical vocabulary: competitions gain
# environment and sport_detail, workouts and planned units carry sport,
# environment and sport_detail instead of type (schema v9).
# Version 6 adds the canonical activity detail files (schema v10); stream
# channels carry decoded point lists with null for gaps.
# Version 7 adds sleep_periods, zone_configurations with decoded limit lists,
# categorical_observations, gear_items and gear_activity_links, including
# retired rows, plus activity_sessions.merged_into_retained and
# activity_feedback.session_id (schema v15).
# Version 8 names the start and planned duration of local planning records
# starts_at_local and planned_duration_s instead of start_date_local and
# moving_time: competitions, workouts, planned units and their stored conflicts,
# Coach plan artifacts, adaptive previews and planning.json (schema v16).
# Version 9 adds power_curve_points and power_curve_fetches, including retired
# rows (schema v17).
# Version 10 adds activity_feedback.session_rpe_rated_at (schema v18).
# Version 11 adds observations.state and observations.owner_record_id; retired
# observations are included (schema v21).
# Version 12 adds activity_strength_sets and activity_detail_sets.set_source
# (schema v22).
# Version 13 adds activity_feedback.purpose (schema v23).
# Version 14 adds provider_settings.json, the stored non-secret provider fields.
# Version 15 adds activity_detail_sets.hr_source, power_source and sensors
# (schema v24).
# Version 16 adds activity_detail_sets.dfa_alpha1, the stored first threshold
# estimate of a chest-strap stream set (schema v25).
# Version 17 exports the bookkeeping of snapshots (id, created_at, synced_at,
# recent_activity_count), workout_library (id, local_id, external_id, sync_*,
# last_synced_at, updated_at) and competitions (created_at, updated_at); both
# files now hold one object per row with the stored document under payload. It
# adds coach_action_proposals.jsonl without the session and action-token hashes
# (no schema change).
# Version 18 drops food_database_entries.jsonl: foods saved from a database
# lookup are rows of nutrition_products.jsonl with their origin, fetch time and
# details (schema v27).
# Version 19 adds external_calendar_decisions.jsonl, the athlete's training
# impact per calendar event (schema v28).
# Version 20 adds location to competitions.jsonl (schema v29).
# Version 21 adds the lap columns workout_step_index, lap_trigger,
# avg_respiration_rate_brpm, max_respiration_rate_brpm and
# avg_grade_adjusted_speed_mps to activity_laps.jsonl, and workout_steps and
# device_zones (JSON text) to activity_detail_sets.jsonl (schema v31). Schema v30
# changed no exported row, so it kept version 20.
# Version 22 adds volume_ml and session_id to nutrition_logs.jsonl, and the
# meal types pre_session and during_session (schema v32).
# Version 23 adds portion_amount, portion_unit, package_amount and package_unit
# to nutrition_products.jsonl (schema v33).
# Version 24 adds activity_feedback.feel, the athlete's feel after a session
# (schema v34).
# Version 25 drops messages.jsonl and coach_action_proposals.jsonl, the retired
# in-app Coach's conversations and chat cards (schema v35).
# Version 26 drops planning.json, weather_cache.json and the files of the
# training tables schema v36 drops, and adds garmin_activities.jsonl: Pacecraft
# keeps no training and reads no weather (#4866).
# Version 27 adds race_fuelling_plans.jsonl, the stored race fuelling plans
# (schema v37, #4913).
# Version 28 adds session_tolerance.jsonl, the gut tolerance of fuelled sessions
# (schema v38, #4925).
# Version 29 adds diary_day_marks.jsonl, the athlete's marks of diary days
# (schema v39, #4922).
# Version 30 adds planned to nutrition_logs.jsonl: 1 marks a draft meal of a
# meal plan that counts nowhere until confirmed (schema v40, #4932).
# Version 31 adds pot_cooks.jsonl, the cook of each saved pot, and template_id to
# nutrition_logs.jsonl, the saved pot an entry was logged from (schema v41, #5000).
# Version 32 adds saturated_fat_g to nutrition_products.jsonl (schema v42, #5045).
PRIVACY_EXPORT_FORMAT_VERSION = 32


class PrivacyArchiveExportService:
    """Create a bounded, local ZIP archive of durable athlete data."""

    def __init__(
        self,
        database_manager: DatabaseManager,
        key_values: KeyValueRepository,
        profile: ProfileService,
        config: PrivacyArchiveExportConfig,
    ) -> None:
        self._database_manager = database_manager
        self._key_values = key_values
        self._profile = profile
        self._config = config

    @staticmethod
    def _application_state(db: Any) -> dict[str, Any]:
        return application_state(
            db,
            excluded_keys={
                "profile",
                "garmin_snapshot",
                garmin_payload.STATE_KEY,
                garmin_payload.RETIRED_SNAPSHOT_KEY,
                RETIRED_WEATHER_CACHE_KEY,
                *CREDENTIAL_KV_KEYS,
            },
        )

    def _write_jsonl(
        self,
        archive: Any,
        name: str,
        rows: Iterable[Mapping[str, Any]],
        deadline: float,
    ) -> None:
        write_jsonl_rows(
            archive,
            name,
            rows,
            deadline,
            now=self._config.monotonic,
            timeout_error=lambda: AppError(
                408, "Der Export überschreitet das Zeitlimit."
            ),
            max_bytes=self._config.maximum_bytes,
            size_error=lambda: AppError(
                413, "Der Export überschreitet das Größenlimit."
            ),
        )

    def create_file(self) -> Path:
        started = self._config.monotonic()
        self._config.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            database_size = self._config.database_path.stat().st_size
            free_bytes = self._config.disk_usage(self._config.data_dir).free
        except OSError as exc:
            raise AppError(503, "Der Export-Speicher ist nicht verfügbar.") from exc
        required_free = max(
            self._config.minimum_free_bytes,
            min(self._config.maximum_bytes, database_size * 2),
        )
        if free_bytes < required_free:
            raise AppError(
                507, "Für den Export ist nicht ausreichend freier Speicher verfügbar."
            )
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".intervals-coach-export-", suffix=".zip", dir=self._config.data_dir
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        deadline = started + self._config.time_limit_seconds
        try:
            with (
                self._database_manager.reader() as db,
                _read_snapshot(db),
                zipfile.ZipFile(
                    temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
                ) as archive,
            ):
                archive.writestr(
                    "profile.json",
                    json.dumps(
                        self._profile.get_from_db(db),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                )
                archive.writestr(
                    "application_state.json",
                    json.dumps(
                        self._application_state(db),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                )
                archive.writestr(
                    "provider_settings.json",
                    json.dumps(
                        stored_visible_settings(
                            self._key_values.get(db, PROVIDER_CREDENTIALS_KEY)
                        ),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                )
                for name, rows in PRIVACY_EXPORT_JSONL_SOURCES:
                    self._write_jsonl(archive, name, rows(db), deadline)
                archive.writestr(
                    "garmin_snapshot.json",
                    json.dumps(
                        garmin_store.read_view(db),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                )
                if self._config.monotonic() > deadline:
                    raise AppError(408, "Der Export überschreitet das Zeitlimit.")
                archive.writestr(
                    "manifest.json",
                    json.dumps(
                        manifest(
                            archive.namelist(),
                            exported_at=self._config.utc_now(),
                            format_version=PRIVACY_EXPORT_FORMAT_VERSION,
                            jsonl_files=PRIVACY_EXPORT_JSONL_FILES,
                        ),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                )
            if temporary.stat().st_size > self._config.maximum_bytes:
                raise AppError(413, "Der Export überschreitet das Größenlimit.")
            return temporary
        except BaseException:
            # The archive is plaintext athlete data; an interrupt must not leave it.
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise


@contextmanager
def _read_snapshot(db: Any):
    """Keep one consistent WAL read view without serializing application writes."""
    db.execute("BEGIN")
    try:
        yield
    finally:
        db.rollback()


@dataclass(frozen=True)
class PrivacyArchiveExportConfig:
    data_dir: Path
    database_path: Path
    today: Callable[[], date]
    utc_now: Callable[[], str]
    maximum_bytes: int
    minimum_free_bytes: int
    time_limit_seconds: int
    monotonic: Clock = time.monotonic
    disk_usage: Callable[[Path], Any] = shutil.disk_usage


def decode_payload(value: Any) -> Any:
    """Decode a JSON payload, returning an empty object for invalid input."""
    try:
        return json.loads(value)
    except TypeError, ValueError:
        return {}


def sanitized_provider_row(
    row: Mapping[str, Any], *json_columns: str
) -> dict[str, Any]:
    """Copy a provider-table row, decoding and sanitizing its JSON columns."""
    result = dict(row)
    for column in json_columns:
        result[column] = sanitized_provider_payload(decode_payload(result[column]))
    return result


def application_state(
    db: Any,
    *,
    excluded_keys: set[str],
    excluded_suffixes: tuple[str, ...] = ("_running", "_status"),
    decode: PayloadDecoder = decode_payload,
) -> dict[str, Any]:
    """Project exportable KV state while omitting sensitive/transient keys."""
    state: dict[str, Any] = {}
    for row in db.execute("SELECT key, value FROM kv ORDER BY key"):
        key = str(row["key"])
        if key in excluded_keys or key.endswith(excluded_suffixes):
            continue
        value = decode(row["value"])
        state[key] = value if value != {} or row["value"] == "{}" else row["value"]
    return state


def write_jsonl_rows(
    archive: Any,
    name: str,
    rows: Iterable[Mapping[str, Any]],
    deadline: float,
    *,
    now: Clock,
    timeout_error: TimeoutErrorFactory,
    max_bytes: int | None = None,
    size_error: TimeoutErrorFactory | None = None,
) -> None:
    """Write rows incrementally, preserving the export time and size limits.

    The size limit is checked against the archive written so far, so a large
    table stops the export before it fills the disk rather than at the end.
    """
    with archive.open(name, "w", force_zip64=True) as output:
        for row in rows:
            if now() > deadline:
                raise timeout_error()
            if max_bytes is not None and archive.fp.tell() > max_bytes:
                raise (size_error or timeout_error)()
            output.write(
                json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
                + b"\n"
            )


def manifest(
    archive_names: Iterable[str],
    *,
    exported_at: str,
    format_version: int,
    jsonl_files: Iterable[str],
) -> dict[str, Any]:
    """Build the stable privacy-export manifest from archive names."""
    return {
        "format": "intervals-coach-privacy-export",
        "format_version": format_version,
        "exported_at": exported_at,
        "status": "complete",
        "categories": sorted(
            name.rsplit(".", 1)[0] for name in archive_names if name != "manifest.json"
        ),
        "jsonl_files": sorted(jsonl_files),
    }


RowSource = Callable[[Any], Iterable[Mapping[str, Any]]]


def _select(sql: str, row: Callable[[Any], Mapping[str, Any]] = dict) -> RowSource:
    return lambda db: (row(item) for item in db.execute(sql))


def _with_payload(row: Any) -> dict[str, Any]:
    return {**dict(row), "payload": decode_payload(row["payload"])}


def _sanitized(*columns: str) -> Callable[[Any], dict[str, Any]]:
    return lambda row: sanitized_provider_row(row, *columns)


def _public_change(row: Any) -> dict[str, Any]:
    return change_history.public_view(dict(row))


# Archive member and row source per exported table, in archive order. Explicit
# column lists leave out the columns tests/test_data_safety_coverage.py names;
# provider JSON columns are decoded and sanitized.
PRIVACY_EXPORT_JSONL_SOURCES: tuple[tuple[str, RowSource], ...] = (
    (
        "remote_links.jsonl",
        _select(
            "SELECT entity_kind, local_id, provider, remote_id, remote_external_id, baseline_hash, sync_state, last_synced_at "
            "FROM remote_links ORDER BY entity_kind, local_id, provider"
        ),
    ),
    (
        "coach_commands.jsonl",
        lambda db: map(dict, coach_store.command_export_rows(db)),
    ),
    (
        "snapshots.jsonl",
        _select(
            "SELECT id, payload, created_at, synced_at, recent_activity_count "
            "FROM snapshots ORDER BY id",
            _with_payload,
        ),
    ),
    (
        "change_history.jsonl",
        _select(
            "SELECT id, entity_type, entity_id, action, source, created_at, before_hash, after_hash, diff FROM change_history ORDER BY created_at",
            _public_change,
        ),
    ),
    (
        "provider_refresh_history.jsonl",
        _select(
            "SELECT id, provider, area, operation_id, trigger, started_at, finished_at, phase, status, error_code, next_retry_at FROM provider_refresh_history ORDER BY started_at"
        ),
    ),
    (
        "sync_jobs.jsonl",
        _select(
            "SELECT id, provider, type, status, payload, requested_by, attempts, progress_total, progress_completed, error_class, available_at, started_at, finished_at, created_at, updated_at FROM sync_jobs ORDER BY created_at"
        ),
    ),
    (
        "sync_job_items.jsonl",
        _select(
            "SELECT id, job_id, item_key, operation, payload_hash, remote_id, status, attempts, error_class, error_detail, created_at, updated_at FROM sync_job_items ORDER BY created_at"
        ),
    ),
    (
        "provider_sync_cursors.jsonl",
        _select(
            "SELECT provider, stream, cursor, high_water_mark, updated_at FROM provider_sync_cursors ORDER BY provider, stream"
        ),
    ),
    *(
        (f"{table}.jsonl", _select(f"SELECT * FROM {table}"))
        for table in (
            "nutrition_logs",
            "nutrition_sync_dates",
            "nutrition_templates",
            "nutrition_products",
            "race_fuelling_plans",
            "session_tolerance",
            "diary_day_marks",
            "pot_cooks",
        )
    ),
    (
        "provider_records.jsonl",
        _select(
            "SELECT id, provider, record_kind, source_record_id, payload, payload_hash, fetched_at, "
            "mapped_version, state, created_at, updated_at "
            "FROM provider_records ORDER BY provider, record_kind, source_record_id",
            _sanitized("payload"),
        ),
    ),
    (
        "garmin_activities.jsonl",
        _select(
            "SELECT * FROM garmin_activities ORDER BY started_at, garmin_activity_id"
        ),
    ),
    (
        "observations.jsonl",
        _select(
            "SELECT id, natural_key, metric, value, unit, method, aggregation, source_kind, "
            "recorded_by, provider, source_record_id, sport, observed_on, observed_at, "
            "retrieved_at, label, details, mapper_version, state, owner_record_id, created_at, updated_at "
            "FROM observations ORDER BY observed_on, metric, id",
            _sanitized("details"),
        ),
    ),
)
PRIVACY_EXPORT_JSONL_FILES = {name for name, _rows in PRIVACY_EXPORT_JSONL_SOURCES}
