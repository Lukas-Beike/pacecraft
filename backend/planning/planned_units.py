"""Pure projections and normalization for concrete planned units."""

import hashlib
import json
import uuid
from datetime import date
from typing import Any

from backend.athlete.local_date import LocalDate, iso_date_prefix
from backend.canonical.planning_fields import CONTROL_RUN_TAG, HR_CAP, TAGS, TEMPLATE_ID
from backend.canonical.planning_fields import SESSION_FOCUS_KEYS as FOCUS_KEYS
from backend.canonical.stored_sports import workout_sport_from_record
from backend.canonical.vocabulary import Sport
from backend.errors import (
    INVALID_PLANNING_DATE_ERROR,
    INVALID_PLANNING_ID_ERROR,
    AppError,
)
from backend.planning import library as planning_library
from backend.planning import strength_structure
from backend.planning import workouts as planning_workouts
from backend.planning.sport import apply_sport_update
from backend.planning.workout_export import (
    past_export_horizon,
    validated_duration_minutes,
)
from backend.providers.intervals_workouts import (
    PLANNING_DURATION_FIELD,
    REMOTE_PLANNED_METRIC_KEYS,
    intervals_fields_from_planning,
    intervals_record_type,
)

_ISO_MIDNIGHT_SUFFIX = "T00:00:00"


# The focus keys, the template reference, the tags and the test protocol (#3833) no
# provider receives; the heart-rate cap reaches the watch, so a change of it is a
# change of the exported unit.
MAX_TAGS = 10
MAX_TAG_LENGTH = 40
LOCAL_ONLY_KEYS = (
    *(key for key in FOCUS_KEYS if key != HR_CAP),
    TEMPLATE_ID,
    TAGS,
    "test_protocol",
)


def planned_unit_payload_hash(payload: Any) -> str:
    if not isinstance(payload, dict):
        payload = {}
    comparable = {
        key: value
        for key, value in payload.items()
        if key
        not in {
            "id",
            "sync_status",
            "sync_conflict",
            "origin",
            "local_marked",
            *LOCAL_ONLY_KEYS,
        }
    }
    if "sport" in comparable or "type" in comparable:
        # The hash is representation-invariant: a payload stored with the
        # canonical sport and environment hashes like the legacy provider token
        # payload it replaced, so recorded baselines stay valid across schemas.
        token = intervals_record_type(comparable)
        comparable.pop("environment", None)
        comparable.pop("sport_detail", None)
        comparable["sport"] = comparable["type"] = token
    # Likewise the start and duration are hashed under their Intervals.icu wire
    # names, the form every recorded baseline was hashed in.
    serialized = json.dumps(
        intervals_fields_from_planning(comparable),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


# Fields a provider sync writes into the stored unit on success or failure:
# remote identities and the derived metrics of the answered event. The planned
# duration is the athlete's own value and stays part of the content.
_PUSH_SYNC_KEYS = frozenset(
    {
        "remote_event_id",
        "remote_event_external_id",
        "remote_event_category",
        "external_id",
        "sync_error",
        *(key for key in REMOTE_PLANNED_METRIC_KEYS if key != PLANNING_DURATION_FIELD),
    }
)


def plan_push_payload_hash(raw_payload: Any) -> str:
    """Content-only hash a plan push preview records and its executors check.

    A sync of one provider rewrites sync fields in the stored payload; they do
    not change what the athlete approved, so they never move this hash.
    """
    if isinstance(raw_payload, dict):
        payload = raw_payload
    else:
        try:
            payload = json.loads(str(raw_payload or "") or "{}")
        except TypeError, ValueError:
            payload = {}
    if not isinstance(payload, dict):
        payload = {}
    return planned_unit_payload_hash(
        {key: value for key, value in payload.items() if key not in _PUSH_SYNC_KEYS}
    )


def plan_push_hash_matches(raw_payload: Any, expected_hash: Any) -> bool:
    """Whether a recorded plan push hash still matches the stored unit.

    Cards and jobs recorded before the content-only hash carry the raw payload
    hash; it is still accepted while the stored payload is unchanged.
    """
    expected = str(expected_hash or "").strip().lower()
    return bool(expected) and expected in {
        plan_push_payload_hash(raw_payload),
        planning_library.library_payload_hash(raw_payload),
    }


def _planned_unit_metadata(workout: dict[str, Any]) -> dict[str, Any]:
    metadata = {
        "origin": str(workout.get("origin") or workout.get("source") or "coach")[:40],
    }
    metadata["source"] = str(workout.get("source") or metadata["origin"])[:40]
    if workout.get("starts_at_local"):
        metadata["starts_at_local"] = str(workout["starts_at_local"])[:40]
    for field, limit in (
        ("status", 80),
        ("remote_event_id", 120),
        ("remote_event_external_id", 200),
        ("remote_event_category", 20),
    ):
        if workout.get(field) is not None:
            metadata[field] = str(workout.get(field) or "")[:limit]
    if workout.get("sync_conflict") is not None:
        metadata["sync_conflict"] = workout["sync_conflict"]
    return metadata


def normalize_planned_unit(
    workout: dict[str, Any],
    *,
    local_id: str | None = None,
    external_id: str | None = None,
    sync_status: str = "local",
) -> dict[str, Any]:
    """Normalize one concrete local calendar unit independently of templates."""
    if (
        not isinstance(workout, dict)
        or not isinstance(workout.get("sport"), str)
        or not workout["sport"].strip()
    ):
        raise AppError(
            400,
            "Eine geplante Einheit benötigt ihre Sportart.",
            reason="invalid_workout",
        )
    normalized = planning_library.normalize_library_workout(
        {
            **workout,
            "date": iso_date_prefix(
                str(workout.get("date") or workout.get("starts_at_local") or "")
            ),
        },
        local_id=local_id,
        external_id=external_id,
        sync_status=sync_status,
    )
    normalized.update(_planned_unit_metadata(workout))
    if normalized.get("planned_duration_s") in (None, "") and normalized.get(
        "duration_minutes"
    ) not in (None, ""):
        normalized["planned_duration_s"] = int(normalized["duration_minutes"]) * 60
    return normalized


def planned_workout_update_request(
    local_id: str, values: Any
) -> tuple[str, dict[str, Any], str]:
    try:
        normalized_id = str(uuid.UUID(str(local_id)))
    except (ValueError, AttributeError) as exc:
        raise AppError(400, INVALID_PLANNING_ID_ERROR) from exc
    if not isinstance(values, dict):
        raise AppError(400, "Die lokale Planung muss als Objekt gesendet werden.")
    action = str(values.get("action") or "update").strip().casefold()
    return normalized_id, values, action


def refuse_retired_unit_action(action: str) -> None:
    """A dated unit is deleted (with undo), never archived or restored (#4647)."""
    if action in {"archive", "restore"}:
        raise AppError(
            400,
            "Eine geplante Einheit wird gelöscht (mit Rückgängig), nicht archiviert.",
            reason="planned_unit_archive_retired",
        )


def planned_workout_update_candidate(
    current: dict[str, Any], action: str, values: dict[str, Any]
) -> dict[str, Any]:
    candidate = dict(current)
    refuse_retired_unit_action(action)
    if action == "update":
        _apply_planned_workout_update(candidate, values)
    else:
        raise AppError(400, "Unbekannte Aktion für lokale Planung.")
    return candidate


def _clean_tags(value: Any) -> list[str]:
    """The athlete's tags of a unit, trimmed and without repeats; null or empty clears."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_TAGS:
        raise AppError(
            400, f"Die Tags müssen eine Liste von höchstens {MAX_TAGS} Texten sein."
        )
    tags: list[str] = []
    for tag in value:
        if not isinstance(tag, str) or not 0 < len(tag.strip()) <= MAX_TAG_LENGTH:
            raise AppError(
                400, f"Ein Tag muss aus 1 bis {MAX_TAG_LENGTH} Zeichen bestehen."
            )
        if tag.strip() not in tags:
            tags.append(tag.strip())
    return tags


def _apply_planned_workout_update(
    candidate: dict[str, Any], values: dict[str, Any]
) -> None:
    for key in (
        "date",
        "starts_at_local",
        "name",
        "description",
        "duration_minutes",
        "target",
        *FOCUS_KEYS,
    ):
        if key in values:
            candidate[key] = values.get(key)
    # Only a template id replaces the link; a null one (a move) keeps it.
    if values.get(TEMPLATE_ID):
        candidate[TEMPLATE_ID] = values[TEMPLATE_ID]
    if TAGS in values:
        tags = _clean_tags(values[TAGS])
        if tags:
            candidate[TAGS] = tags
        else:
            candidate.pop(TAGS, None)
    # An adaptive replacement edited again is the Coach's content, which the
    # template rule checks (#2379).
    if (
        candidate.get("source") == "adaptive"
        and {
            "description",
            "duration_minutes",
            "target",
            "type",
            "sport",
            "environment",
        }
        & values.keys()
    ):
        candidate["source"] = "coach"
    strength_structure.drop_stale(candidate, values)
    if "duration_minutes" in values:
        candidate["duration_minutes"] = validated_duration_minutes(
            values["duration_minutes"]
        )
    if "starts_at_local" in values:
        candidate["starts_at_local"] = planning_workouts.validate_workout_start_date(
            values["starts_at_local"], str(candidate.get("date") or "")
        )
    if {"type", "sport", "environment"} & values.keys():
        apply_sport_update(candidate, values)
    _refuse_control_run_off_run(candidate, values)


def _refuse_control_run_off_run(
    candidate: dict[str, Any], values: dict[str, Any]
) -> None:
    """A control run is a run: the tag is refused on another sport, and a change of
    sport must take it off."""
    if (
        {TAGS, "type", "sport"} & values.keys()
        and CONTROL_RUN_TAG in (candidate.get(TAGS) or [])
        and workout_sport_from_record(candidate).sport is not Sport.RUN
    ):
        raise AppError(
            400,
            "Nur eine Laufeinheit kann ein Kontrolllauf sein; "
            "der Tag control_run gehört nicht auf eine andere Sportart.",
            reason="invalid_change",
        )


def prepare_planned_workout_date(
    candidate: dict[str, Any], current: dict[str, Any], *, today: date
) -> bool:
    candidate["date"] = str(candidate.get("date") or "").strip()
    try:
        candidate["date"] = LocalDate.parse(
            candidate["date"], allow_datetime=False
        ).isoformat()
    except (TypeError, ValueError) as exc:
        raise AppError(400, INVALID_PLANNING_DATE_ERROR) from exc
    try:
        current_date = LocalDate.parse(current.get("date")).isoformat()
    except TypeError, ValueError:
        current_date = str(current.get("date") or "")
    date_changed = candidate["date"] != current_date
    if (
        date_changed
        and past_export_horizon(candidate["date"], today)
        and not past_export_horizon(current_date, today)
    ):
        raise AppError(400, "Eine Einheit in der Vergangenheit wird nicht geplant.")
    if date_changed and candidate.get("starts_at_local") in (
        None,
        current.get("starts_at_local"),
    ):
        old_start = str(current.get("starts_at_local") or "")
        if old_start:
            time_suffix = (
                old_start[10:]
                if len(old_start) > 10 and old_start[10] == "T"
                else _ISO_MIDNIGHT_SUFFIX
            )
            candidate["starts_at_local"] = candidate["date"] + time_suffix
    return date_changed


def normalized_planned_workout_update(
    candidate: dict[str, Any],
    current: dict[str, Any],
    row: dict[str, Any],
    local_id: str,
    action: str,
    values: dict[str, Any],
) -> dict[str, Any]:
    normalized = normalize_planned_unit(
        candidate,
        local_id=local_id,
        external_id=str(row.get("external_id") or current.get("external_id") or "")
        or None,
        sync_status="local",
    )
    # The stored source stays, except that an edited adaptive replacement is
    # Coach content again (#2379).
    normalized["source"] = str(
        candidate.get("source")
        if candidate.get("source") == "coach"
        else current.get("source") or "library"
    )[:40]
    if action == "update":
        planning_library.reconcile_updated_workout_content(
            normalized, values, canonical_zones=True
        )
    planning_library.preserve_metadata(
        normalized,
        current,
        (
            "plan_id",
            "plan_name",
            "rationale",
            "remote_event_id",
            "remote_event_external_id",
            "remote_event_category",
            "private_calendar_adjustment",
            "local_deleted",
        ),
    )
    return normalized
