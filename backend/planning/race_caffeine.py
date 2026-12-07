"""Caffeine proposal and the confirmed caffeine line of a race plan (#4676).

The app proposes caffeine from the athlete's current weight: 3 mg/kg about
60 min before the start (Guest et al. 2021, ISSN position stand: 3-6 mg/kg),
and for a long race optionally a small late dose of 1-2 mg/kg. Spriet 2014
describes low doses before or during exercise; the late dose and its timing
are the app's rule. Nothing enters the plan until the athlete confirms; the confirmed line is
stored in the ``kv`` table under ``race_caffeine:<competition id>`` with a
history entry, so it is editable, removable and undoable. No total may exceed
6 mg/kg (Guest et al. 2021). Card: docs/performance-methods/m16-caffeine.md.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Final, TypeGuard

from backend import change_history
from backend.db.repositories import KeyValueRepository
from backend.errors import COMPETITION_NOT_FOUND_ERROR, AppError
from backend.nutrition import fuelling

METHOD_VERSION: Final = 1
ENTITY_TYPE: Final = "race_caffeine"
KEY_PREFIX: Final = "race_caffeine:"
# Caffeine per kg body weight: the standard dose and the late range.
PRE_MG_PER_KG: Final = 3
LATE_MG_PER_KG: Final = (1, 2)
LATE_PROPOSED_MG_PER_KG: Final = 1.5
# The upper limit of all doses together; a manual entry above it is refused.
MAX_MG_PER_KG: Final = 6
PRE_MINUTES_BEFORE_START: Final = 60
# A race counts as long from this expected duration (the app's rule, no source
# names it; the carbohydrate rules turn to long-race amounts after 2.5 h).
LONG_RACE_S: Final = 2 * 3600
# The late dose falls after this share of the expected duration, rounded to
# 5 minutes (the app's rule, no source gives a minute).
LATE_AFTER_SHARE: Final = 2 / 3
ROUND_MG: Final = 10
ROUND_MINUTES: Final = 5
# EFSA 2015: single doses up to 200 mg are of no safety concern for healthy adults.
EFSA_SINGLE_DOSE_MG: Final = 200
SOURCE: Final = "ISSN 2021 · Spriet 2014 · EFSA 2015"
KINDS: Final = ("pre", "late")
# The latest minute of a dose: a race may last 7 days (the competition's longest
# duration), and a proposed late dose falls at two thirds of it.
_MAX_MINUTES: Final = 7 * 24 * 60
_STORED_FIELDS: Final = ("doses", "weight_kg", "mg_per_kg", "confirmed_at")


def _round(value: float, step: int) -> int:
    return int(value / step + 0.5) * step


def _dose(kind: str, mg: int, minutes: int) -> dict[str, Any]:
    return {
        "kind": kind,
        "mg": mg,
        "minutes_from_start": minutes,
        "above_efsa_single_dose": mg > EFSA_SINGLE_DOSE_MG,
    }


def propose(weight_kg: float | None, duration_s: int | None) -> dict[str, Any]:
    """The proposed doses for ``weight_kg``; a late dose for a long race.

    The late dose carries its range in mg (1-2 mg/kg) beside the proposed mg
    (1.5 mg/kg). Never stored: only a confirmation stores a line.
    """
    if weight_kg is None:
        return {"status": "no_weight"}
    doses = [
        _dose(
            "pre",
            _round(PRE_MG_PER_KG * weight_kg, ROUND_MG),
            -PRE_MINUTES_BEFORE_START,
        )
    ]
    if duration_s is not None and duration_s >= LONG_RACE_S:
        low, high = (_round(share * weight_kg, ROUND_MG) for share in LATE_MG_PER_KG)
        minutes = _round(duration_s * LATE_AFTER_SHARE / 60, ROUND_MINUTES)
        doses.append(
            {
                **_dose(
                    "late",
                    _round(LATE_PROPOSED_MG_PER_KG * weight_kg, ROUND_MG),
                    minutes,
                ),
                "mg_range": [low, high],
            }
        )
    return {
        "status": "ready",
        "weight_kg": weight_kg,
        "doses": doses,
        "max_mg": int(MAX_MG_PER_KG * weight_kg),
    }


def confirmed_check(
    confirmed: dict[str, Any] | None, weight_kg: float | None
) -> dict[str, Any] | None:
    """A confirmed line against today's weight, which may have dropped since.

    Read only: a line above 6 mg/kg now is flagged, never changed.
    """
    if not confirmed or weight_kg is None:
        return None
    total = sum(dose["mg"] for dose in confirmed.get("doses") or ())
    return {
        "weight_kg": weight_kg,
        "mg_per_kg": round(total / weight_kg, 1),
        "above_limit": total > MAX_MG_PER_KG * weight_kg,
    }


def _whole(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def normalized_doses(doses: Any, weight_kg: float) -> list[dict[str, Any]]:
    """The doses of a confirmation or edit, or a 400 for a value outside the rules."""
    if not isinstance(doses, list) or not 1 <= len(doses) <= len(KINDS):
        raise AppError(400, "Koffein braucht eine oder zwei Gaben.")
    result: list[dict[str, Any]] = []
    for item in doses:
        item = item if isinstance(item, dict) else {}
        mg, minutes = item.get("mg"), item.get("minutes_from_start")
        if (
            item.get("kind") not in KINDS
            or not _whole(mg)
            or not _whole(minutes)
            or mg <= 0
            or abs(minutes) > _MAX_MINUTES
            # A pre-start dose is at or before the start, a late one after it.
            or (minutes > 0) != (item["kind"] == "late")
        ):
            raise AppError(400, "Eine Koffeingabe ist ungültig.")
        result.append(_dose(item["kind"], mg, minutes))
    if len({dose["kind"] for dose in result}) != len(result):
        raise AppError(400, "Jede Koffeingabe darf nur einmal vorkommen.")
    if sum(dose["mg"] for dose in result) > MAX_MG_PER_KG * weight_kg:
        raise AppError(
            400,
            f"Koffein darf zusammen {MAX_MG_PER_KG} mg/kg Körpergewicht nicht übersteigen.",
            reason="caffeine_above_limit",
        )
    return sorted(result, key=lambda dose: dose["minutes_from_start"])


class RaceCaffeineService:
    """Store, change and remove the confirmed caffeine line of one competition."""

    def __init__(
        self,
        database_manager: Any,
        key_values: KeyValueRepository,
        now: Callable[[], str],
        competition_service: Callable[[], Any],
        body_weight: Callable[[], dict[str, Any] | None],
    ) -> None:
        self._database = database_manager
        self._key_values = key_values
        self._now = now
        self._competitions = competition_service
        self._body_weight = body_weight

    def _stored(self, db: Any, competition_id: str) -> dict[str, Any] | None:
        raw = self._key_values.get(db, KEY_PREFIX + competition_id)
        try:
            value = json.loads(raw) if raw else None
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def confirmed(self, competition_id: str) -> dict[str, Any] | None:
        """The confirmed line of a competition, or None."""
        with self._database.reader() as db:
            return self._stored(db, competition_id)

    def save(self, competition_id: Any, doses: Any) -> dict[str, Any]:
        """Confirm or change the doses; the weight is today's resolved weight."""
        competition_id = str(competition_id or "")
        if self._competitions().get(competition_id) is None:
            raise AppError(404, COMPETITION_NOT_FOUND_ERROR)
        weight = fuelling.weight_block(self._body_weight())
        if weight is None:
            raise AppError(
                400,
                "Ohne Körpergewicht lässt sich Koffein nicht festlegen.",
                reason="no_weight",
            )
        checked = normalized_doses(doses, weight["kg"])
        record = {
            "doses": checked,
            "weight_kg": weight["kg"],
            "mg_per_kg": round(sum(d["mg"] for d in checked) / weight["kg"], 1),
            "confirmed_at": self._now(),
        }
        with self._database.unit_of_work() as db:
            before = self._stored(db, competition_id)
            self._key_values.set(
                db, KEY_PREFIX + competition_id, json.dumps(record, allow_nan=False)
            )
            change = change_history.record_change(
                db,
                ENTITY_TYPE,
                competition_id,
                "update" if before else "create",
                before,
                record,
            )
        return {"caffeine": record, "change": _reference(change)}

    def remove(self, competition_id: Any) -> dict[str, Any]:
        competition_id = str(competition_id or "")
        with self._database.unit_of_work() as db:
            before = self._stored(db, competition_id)
            if before is None:
                raise AppError(404, "Keine Koffeinplanung gespeichert.")
            self._key_values.delete(db, KEY_PREFIX + competition_id)
            change = change_history.record_change(
                db, ENTITY_TYPE, competition_id, "delete", before, None
            )
        return {"caffeine": None, "change": _reference(change)}

    def current(
        self, db: Any, entity_id: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The stored line and its audit projection, for the change history."""
        value = self._stored(db, entity_id)
        return value, change_history.audit_projection(ENTITY_TYPE, value)

    def restore_in_transaction(
        self,
        db: Any,
        entity_id: str,
        current: dict[str, Any] | None,
        target: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Put the line back as recorded, or remove one the change created."""
        if target is None:
            self._key_values.delete(db, KEY_PREFIX + entity_id)
            return None
        restored = {**(current or {}), **target, "confirmed_at": self._now()}
        if not all(field in restored for field in _STORED_FIELDS):
            raise AppError(409, "Die Koffeinplanung lässt sich nicht wiederherstellen.")
        self._key_values.set(
            db, KEY_PREFIX + entity_id, json.dumps(restored, allow_nan=False)
        )
        return restored


def _reference(change: dict[str, str] | None) -> dict[str, str] | None:
    """The undo reference of a recorded change (``id``, ``entity_type``, ...)."""
    return change and {key: change[key] for key in change_history.UNDO_REFERENCE_FIELDS}
