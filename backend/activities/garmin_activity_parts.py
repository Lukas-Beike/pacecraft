"""The raw SDK-only detail parts of a Garmin activity, asked once per activity (#4801).

The unofficial SDK serves three activity reads the Personal API lacks: the time in
each bike gear (rides with electronic shifting only), the stamina time in zones by
speed and by power, and the display info of the Connect IQ data fields. The detail
fetch asks each part once per activity, with no mapping yet, and stores the answers
together as one raw record (``provider_records``, kind ``activity_sdk_parts``, keyed
by the Garmin activity id). A part already stored is never asked again; a part that
failed or that no transport served is asked again with a later fetch, and never makes
the detail incomplete. An empty answer is stored too: Garmin had nothing to say.

Answers come from Garmin and are untrusted data.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any, Final

from backend.canonical.vocabulary import GARMIN_ID, Sport
from backend.db.canonical_store import upsert_provider_record

RECORD_KIND: Final = "activity_sdk_parts"
# Raw records of this kind have no canonical mapper; the version marks the shape.
PAYLOAD_VERSION: Final = 1
# The keys of ``SDK_PARTS`` in ``backend/providers/garmin.py``, which collects them.
PARTS: Final = ("time_in_gear", "stamina_zones", "connect_iq_fields")
# Only rides carry gears; the call for any other activity answers an empty list.
RIDE_ONLY: Final = frozenset({"time_in_gear"})
# Records the diagnostics read, newest first.
DIAGNOSTIC_RECORDS: Final = 200
_CHUNK: Final = 500


def pending_parts(db: Any, garmin_activity_ids: Iterable[str]) -> dict[str, list[str]]:
    """The parts still to ask per Garmin activity; an activity with none is left out."""
    ids = sorted({str(item) for item in garmin_activity_ids if item})
    stored = _stored_parts(db, ids)
    rides = _ride_ids(db, ids)
    pending = {
        activity_id: [
            part
            for part in PARTS
            if part not in stored.get(activity_id, {})
            and (part not in RIDE_ONLY or activity_id in rides)
        ]
        for activity_id in ids
    }
    return {key: parts for key, parts in pending.items() if parts}


def store_parts(
    db: Any, garmin_activity_id: str, collected: Mapping[str, Any], *, fetched_at: str
) -> None:
    """Store the parts a detail fetch collected next to those stored before."""
    answers = {part: collected[part] for part in PARTS if part in collected}
    if not answers:
        return
    activity_id = str(garmin_activity_id)
    parts = {**_stored_parts(db, [activity_id]).get(activity_id, {}), **answers}
    upsert_provider_record(
        db,
        provider=GARMIN_ID,
        record_kind=RECORD_KIND,
        source_record_id=activity_id,
        payload={"parts": parts},
        mapper_version=PAYLOAD_VERSION,
        fetched_at=fetched_at,
        now=fetched_at,
        observed_on=None,
    )


def stored_answers(db: Any) -> dict[str, list[Any]]:
    """Per part, the stored answers of the newest activities, oldest first."""
    rows = db.execute(
        "SELECT payload FROM provider_records WHERE provider = ? AND record_kind = ? "
        "AND state = 'active' ORDER BY updated_at DESC, source_record_id LIMIT ?",
        (GARMIN_ID, RECORD_KIND, DIAGNOSTIC_RECORDS),
    ).fetchall()
    answers: dict[str, list[Any]] = {part: [] for part in PARTS}
    for row in reversed(rows):
        for part, answer in _parts(row["payload"]).items():
            answers[part].append(answer)
    return answers


def _parts(raw: Any) -> dict[str, Any]:
    try:
        payload = json.loads(raw)
    except TypeError, ValueError:
        return {}
    parts = payload.get("parts") if isinstance(payload, dict) else None
    return (
        {part: parts[part] for part in PARTS if part in parts}
        if isinstance(parts, dict)
        else {}
    )


def _stored_parts(db: Any, ids: list[str]) -> dict[str, dict[str, Any]]:
    stored: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), _CHUNK):
        chunk = ids[start : start + _CHUNK]
        for row in db.execute(
            "SELECT source_record_id, payload FROM provider_records "
            "WHERE provider = ? AND record_kind = ? "
            f"AND source_record_id IN ({','.join('?' * len(chunk))})",
            (GARMIN_ID, RECORD_KIND, *chunk),
        ):
            stored[str(row["source_record_id"])] = _parts(row["payload"])
    return stored


def _ride_ids(db: Any, ids: list[str]) -> set[str]:
    rides: set[str] = set()
    for start in range(0, len(ids), _CHUNK):
        chunk = ids[start : start + _CHUNK]
        rides.update(
            str(row["provider_activity_id"])
            for row in db.execute(
                "SELECT provider_activity_id FROM activity_records "
                "WHERE provider = ? AND sport = ? "
                f"AND provider_activity_id IN ({','.join('?' * len(chunk))})",
                (GARMIN_ID, Sport.RIDE.value, *chunk),
            )
        )
    return rides
