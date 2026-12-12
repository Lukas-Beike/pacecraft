"""The athlete's gut tolerance of a fuelled session and, per product, how often
it was tolerated at what rate (#4925).

The mark is the athlete's own: ``good``, ``mild`` or ``stopped`` (the fuelling
was abandoned), with optional symptoms from a fixed list; no free text. The app
and an MCP client write it through ``SessionToleranceService``; both read it
with the long sessions' fuelling, together with a table per product over the
sessions listed there (athlete decisions G1 to G3, #4925). Describe, never
diagnose.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Any, Final

from backend import change_history
from backend.db import garmin_activity_store, session_tolerance_store
from backend.db.manager import DatabaseManager
from backend.errors import AppError
from backend.nutrition.energy_inputs import EnergySources
from backend.nutrition.meal_components import entry_components
from backend.nutrition.meal_plan import meal_key, template_ids
from backend.nutrition.session_fuelling import read_long_session_fuelling

ENTITY_TYPE: Final = "session_tolerance"
MARKS: Final = ("good", "mild", "stopped")
SYMPTOMS: Final = ("nausea", "stitch", "bloating", "diarrhoea", "reflux")
PRODUCT_LIMIT: Final = 40


def _refuse(detail: str) -> AppError:
    return AppError(
        400, f"Ungültige Verträglichkeit. {detail}", reason="invalid_tolerance"
    )


def validated(payload: Any) -> dict[str, Any]:
    """The tolerance a write may store (symptoms in their fixed order), or 400
    ``invalid_tolerance``."""
    if not isinstance(payload, dict) or set(payload) - {
        "garmin_activity_id",
        "mark",
        "symptoms",
    }:
        raise _refuse("Unbekannte Felder.")
    activity_id = payload.get("garmin_activity_id")
    if not isinstance(activity_id, str) or not 1 <= len(activity_id) <= 64:
        raise _refuse("garmin_activity_id braucht 1 bis 64 Zeichen.")
    if payload.get("mark") not in MARKS:
        raise _refuse(f"mark ist einer von {', '.join(MARKS)}.")
    symptoms = payload.get("symptoms", [])
    if not isinstance(symptoms, list) or any(s not in SYMPTOMS for s in symptoms):
        raise _refuse(f"symptoms ist eine Liste aus {', '.join(SYMPTOMS)}.")
    return {
        "garmin_activity_id": activity_id,
        "mark": payload["mark"],
        "symptoms": [s for s in SYMPTOMS if s in symptoms],
    }


def _view(tolerance: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return (
        None
        if tolerance is None
        else {"mark": tolerance["mark"], "symptoms": tolerance["symptoms"]}
    )


def product_rows(sessions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Per product eaten during the listed sessions: in how many sessions, the
    highest g/h of those, and in how many the athlete marked ``good``."""
    found: dict[str, dict[str, Any]] = {}
    for session in sessions:
        during = {
            product["key"]: product["name"]
            for e in session.get("entries") or []
            if e.get("side") == "during"
            for product in e.get("products") or []
        }
        rate = session["during"].get("carbs_g_per_h")
        good = (session.get("tolerance") or {}).get("mark") == "good"
        for key, name in during.items():
            row = found.setdefault(
                key,
                {"name": name, "sessions": 0, "max_g_per_h": None, "good": 0},
            )
            row["sessions"] += 1
            row["good"] += good
            if rate is not None:
                row["max_g_per_h"] = max(row["max_g_per_h"] or 0, rate)
    rows = sorted(found.values(), key=lambda r: (-r["sessions"], r["name"].casefold()))
    return rows[:PRODUCT_LIMIT]


def read_session_fuelling(
    db: Any,
    sources: EnergySources,
    today: date,
    templates: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """``read_long_session_fuelling`` with each session's ``tolerance`` and the
    ``products`` table of its listed sessions."""
    names = template_ids(templates)

    def product_of(entry: Mapping[str, Any]) -> list[dict[str, str]]:
        """Every product or database food of an entry, one per component, so
        a gel logged with a drink counts for both (Fable on #4925); an entry
        without one keeps its saved-meal or text identity."""
        found = []
        for component in entry_components(dict(entry)):
            basis = component.get("nutrition_basis") or {}
            item = basis.get("product") or basis.get("food") or {}
            ident = item.get("id")
            if ident:
                name = str(item.get("name") or component.get("name") or ident)
                found.append({"key": f"{basis.get('kind')}:{ident}", "name": name})
        if found:
            return found
        (kind, ident), ref = meal_key(entry, names)
        return [{"key": f"{kind}:{ident}", "name": ref["name"]}]

    result = read_long_session_fuelling(db, sources, today, product_of)
    marks = session_tolerance_store.by_ids(
        db, [str(s["id"]) for s in result["sessions"]]
    )
    sessions = [
        {**s, "tolerance": _view(marks.get(str(s["id"])))} for s in result["sessions"]
    ]
    return {**result, "sessions": sessions, "products": product_rows(sessions)}


def _dated(db: Any, tolerance: dict[str, Any] | None) -> dict[str, Any] | None:
    """The mark with its session's local day, so a history line names the
    session (Fable on #4925); the day is not stored with the mark."""
    if tolerance is None:
        return None
    day = garmin_activity_store.local_date(db, tolerance["garmin_activity_id"])
    return {**tolerance, "date": day}


class SessionToleranceService:
    """Store a session's tolerance with its change history; undo restores it."""

    def __init__(
        self, database_manager: DatabaseManager, utc_now: Callable[[], str]
    ) -> None:
        self._database_manager = database_manager
        self._utc_now = utc_now

    def save(self, payload: Any) -> dict[str, Any]:
        """The stored tolerance and whether this save changed it (``changed``)."""
        tolerance = validated(payload)
        activity_id = tolerance["garmin_activity_id"]
        with self._database_manager.unit_of_work() as db:
            if not garmin_activity_store.has_activity(db, activity_id):
                raise AppError(
                    400,
                    "Diese Einheit ist nicht in der Garmin-Aktivitätsliste.",
                    reason="session_not_found",
                )
            before = _dated(db, session_tolerance_store.get(db, activity_id))
            if before and all(before[k] == v for k, v in tolerance.items()):
                return {"tolerance": before, "changed": False}
            stored = _dated(
                db,
                session_tolerance_store.put(
                    db, {**tolerance, "updated_at": self._utc_now()}
                ),
            )
            change_history.record_change(
                db,
                ENTITY_TYPE,
                activity_id,
                "update" if before else "create",
                before,
                stored,
            )
        return {"tolerance": stored, "changed": True}

    def current(
        self, db: Any, entity_id: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        value = _dated(db, session_tolerance_store.get(db, entity_id))
        return value, change_history.audit_projection(ENTITY_TYPE, value)

    def restore_in_transaction(
        self,
        db: Any,
        entity_id: str,
        current: dict[str, Any] | None,
        target: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Put the mark back as recorded: an undone creation removes it."""
        if target is None:
            session_tolerance_store.delete(db, entity_id)
            return None
        return session_tolerance_store.put(
            db,
            {
                **(current or {}),
                **target,
                "garmin_activity_id": entity_id,
                "updated_at": self._utc_now(),
            },
        )
