"""Explicit gear assignments and athlete-defined maintenance usage counters."""

import json
import math
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any, Protocol

from backend import change_history
from backend.athlete.local_date import iso_date_prefix
from backend.athlete.measurements import is_positive_number as _valid_positive_number
from backend.athlete.measurements import number
from backend.canonical import sensor_registry
from backend.canonical.activity_summary import (
    ActivitySummary,
    stored_activity_key,
    summary_duration_s,
    summary_local_date,
)
from backend.canonical.domain_records import GearActivityLink, GearItem
from backend.canonical.planning_fields import SESSION_FOCUS
from backend.canonical.stored_sports import (
    StoredSport,
    activity_type_environment,
    resolve_equipment_sport,
    workout_sport_from_record,
)
from backend.canonical.vocabulary import ProviderId, Sport
from backend.db import (
    activity_detail_store,
    canonical_store,
    equipment_store,
    garmin_store,
    planning_store,
)
from backend.db.equipment_store import (
    ASSIGNMENT_PREFIX,
    EQUIPMENT_PREFIX,
    GARMIN_INITIALIZED_KEY,
    MAINTENANCE_PREFIX,
    PLANNED_PREFIX,
    RULE_APPLY_PREFIX,
    RULE_PREFIX,
)
from backend.errors import AppError

GARMIN_GEAR_SOURCE = "garmin_gear"
# The kinds of session a default item can be set for (#3014): runs by their
# focus, rides by where they took place.
_RULE_SPORTS = {
    "run:intervals": ("run", "outdoor"),
    "run:long": ("run", "outdoor"),
    "run:easy": ("run", "outdoor"),
    "run:race": ("run", "outdoor"),
    **{f"ride:{place}": ("ride", place) for place in ("indoor", "outdoor")},
}
RULE_KINDS = tuple(_RULE_SPORTS)
_NOT_ASSIGNABLE = "Aktive passende Hauptausrüstung erforderlich."
_INTERVAL_FOCI = frozenset(
    {"tempo", "threshold", "sweet_spot", "vo2max", "anaerobic", "test"}
)
# Each kind keeps at most this many dated choices.
RULE_HISTORY_LIMIT = 100
# A rule apply writes at most this many sessions per transaction, so one long
# write never holds the database writer.
RULE_APPLY_CHUNK = 200
# Kinds whose apply is running in this process; a second apply is refused.
_APPLYING: set[str] = set()
_APPLYING_LOCK = threading.Lock()
# The read lists at most this many assignments, whole activities only; usage
# counts all of them.
ASSIGNMENT_LIST_LIMIT = 2000
GARMIN_INITIAL_SOURCE = "garmin-initial-sync"
SPORT_DERIVATION_SHARE = 0.75
SPORT_DERIVATION_MIN_ROWS = 3


class GearReader(Protocol):
    """Reads the canonical gear and gear-to-activity links."""

    def gear_items(self, db: Any) -> tuple[GearItem, ...]: ...

    def gear_activity_links(self, db: Any) -> tuple[GearActivityLink, ...]: ...


# Garmin gear id -> the provider activity ids it lists; only known lists appear.
GearActivities = dict[str, list[str]]


def canonical_garmin_gear(
    reader: GearReader | None, db: Any
) -> tuple[list[GearItem], GearActivities]:
    """Return the canonical Garmin gear and the activity list of each listed item.

    An item without a known activity list (``activity_list_partial`` None) is left
    out of the lists, so its activities are unknown, not empty. Without a reader
    there is no gear.
    """
    if reader is None:
        return [], {}
    items = [
        item
        for item in reader.gear_items(db)
        if item.provenance.provider is ProviderId.GARMIN
    ]
    activity_ids: GearActivities = {}
    for link in reader.gear_activity_links(db):
        if link.provenance.provider is ProviderId.GARMIN:
            activity_ids.setdefault(link.gear_id, []).append(link.provider_activity_id)
    listed = {
        item.gear_id: activity_ids.get(item.gear_id, [])
        for item in items
        if item.activity_list_partial is not None
    }
    return items, listed


class EquipmentService:
    def __init__(
        self,
        manager: Any,
        read_summaries: Callable[[], Sequence[ActivitySummary]],
        today: Callable[[], date],
        utc_now: Callable[[], str],
        gear_reader: GearReader | None = None,
    ):
        self._manager, self._read_summaries, self._today, self._utc_now = (
            manager,
            read_summaries,
            today,
            utc_now,
        )
        self._gear_reader = gear_reader

    def _records(self, db: Any, prefix: str, limit: int | None) -> list[dict[str, Any]]:
        """Return the newest records of a kind; a limit of None reads them all."""
        return [json.loads(text) for text in equipment_store.values(db, prefix, limit)]

    def _implied_assignments(
        self, db: Any, rows: list[dict[str, Any]], explicit: dict[str, dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        """The planned-unit choice, else the rule, of sessions without an own record.

        Usage follows the effective assignment, so a rule can move a session's
        count away from the item Garmin links (#3011, #3014). Only sessions
        on or after the first rule's day are classified, and an item applies
        only to a session of its sport pair (an outdoor shoe never counts for a
        treadmill run); a later retirement keeps the item's past sessions.
        """
        open_rows = {str(row["id"]): row for row in rows if str(row["id"]) not in explicit}
        implied: dict[str, dict[str, Any]] = {}
        pairs = {
            str(item.get("id")): _item_pair(item)
            for item in self._records(db, EQUIPMENT_PREFIX, None)
        }

        def fits(item_id: Any, row: dict[str, Any]) -> bool:
            pair = pairs.get(str(item_id))
            return pair is not None and pair == _stored_pair(_row_sport(row))

        planned = {
            str(record.get("planned_unit_id")): record
            for record in self._records(db, PLANNED_PREFIX, None)
        }
        for unit, session in activity_detail_store.planned_unit_sessions(
            db, list(planned)
        ).items():
            item_id = planned[unit].get("equipment_id")
            if session in open_rows and (item_id is None or fits(item_id, open_rows[session])):
                implied[session] = {
                    "activity_id": session,
                    "equipment_id": planned[unit].get("equipment_id"),
                    "observed_at": planned[unit].get("observed_at"),
                    "source": "planned",
                }
        rules = {
            str(rule.get("kind")): rule for rule in self._records(db, RULE_PREFIX, None)
        }
        starts = [
            str(entry["from"])
            for rule in rules.values()
            for entry in rule.get("history") or []
        ]
        if not starts:
            return implied
        candidates = [
            row
            for key, row in open_rows.items()
            if key not in implied and summary_local_date(row) >= min(starts)
        ]
        foci = _session_foci(db, [str(row["id"]) for row in candidates])
        for row in candidates:
            kind = session_kind(
                row.get("sport"), row.get("environment"), foci.get(row["id"]), row.get("purpose")
            )
            covered, item = rule_choice(rules.get(str(kind)), summary_local_date(row))
            # A rule without an item means "no default", never "Keiner".
            if covered and item is not None and fits(item, row):
                implied[str(row["id"])] = {
                    "activity_id": str(row["id"]),
                    "equipment_id": item,
                    "source": "rule",
                }
        return implied

    def read(
        self, item_id: str | None = None, *, activity_id: str | None = None
    ) -> dict[str, Any]:
        """Read items with usage; ``activity_id`` lists only its full assignments."""
        rows = _session_rows(self._read_summaries())
        with self._manager.read_snapshot() as db:
            # The Garmin state carries only sync status: source, time and freshness.
            status = garmin_store.read_state(db)
            gear, listed = canonical_garmin_gear(self._gear_reader, db)
            if status.get("source") == "fixture":
                gear, listed = [], {}
            gear_initialized = (
                equipment_store.value(db, GARMIN_INITIALIZED_KEY) is not None
            )
            garmin_usage = {item.gear_id: _garmin_distance_km(item) for item in gear}
            items = self._records(db, EQUIPMENT_PREFIX, 100)
            links = _garmin_links(items, listed, rows, _gear_sessions(db, listed))
            partial = _partial_garmin_history(items, gear)
            # Every explicit assignment, including an unassignment, overrides the
            # planned choice, which overrides a rule, which overrides the link.
            explicit = _session_assignments(
                db, rows, self._records(db, ASSIGNMENT_PREFIX, None)
            )
            explicit = {**self._implied_assignments(db, rows, explicit), **explicit}
            links = {key: value for key, value in links.items() if key not in explicit}
            if item_id:
                selected = equipment_store.value(db, EQUIPMENT_PREFIX + item_id)
                if selected is None:
                    raise AppError(404, "Ausrüstung nicht gefunden.")
                items = [json.loads(selected)]
            assignments = _effective_assignments(rows, explicit, links)
            maintenance = self._records(db, MAINTENANCE_PREFIX, 1000)
            sensors = sensor_registry.registry(activity_detail_store.sensor_uses(db))
            rules = _current_rules(self._records(db, RULE_PREFIX, None))
        for item in items:
            _update_usage(
                item,
                rows,
                assignments,
                maintenance,
                self._today(),
                garmin_usage,
                (item.get("parent_id") or item["id"]) in partial,
            )
        return {
            "items": items,
            "garmin_items": []
            if gear_initialized
            else [
                item
                for item in (_garmin_item(item) for item in gear)
                if item["id"] not in {str(local.get("garmin_uuid")) for local in items}
            ],
            "sensors": sensors,
            "rules": rules,
            "garmin_synced_at": status.get("synced_at"),
            "garmin_freshness": (status.get("source_freshness") or {})
            .get("gear", {})
            .get("freshness"),
            "assignments": list(assignments.get(activity_id, ()))
            if activity_id
            else _assignment_list(assignments),
            **(
                {
                    "choice": _assignment_choice(
                        activity_id, rows, items, explicit, assignments
                    )
                }
                if activity_id
                else {}
            ),
            "scope": "Known canonical activities with explicit assignments, or that Garmin lists for the gear of a Garmin-linked main item (an explicit assignment, including unassigned, always wins; an activity Garmin lists for several main items links to each of them, like Garmin's own totals; an item without a Garmin activity list links nothing), plus confirmed initial usage. Missing provider history or measurements makes counters incomplete; no inferred favorite gear is ever assigned, an activity's own read only suggests the item last assigned to its sport. A truncated or outdated Garmin activity list makes the maintenance of intervals counted from sessions partial. Maintenance includes only later calendar days, same-day order is unknown. Limits: 100 items, 1000 maintenance events; usage counts every assignment, but the list shows only the first 2000 without splitting an activity's gear, explicit ones newest first, then Garmin links; an activity's own read lists all of its assignments.",
        }

    def sync_garmin_snapshot(self, snapshot: dict[str, Any]) -> None:
        """Import Garmin gear once, then refresh only Garmin-owned mileage.

        ``snapshot`` gives only the gear's sync freshness. The gear is the canonical
        Garmin gear the sync stored before calling this.
        """
        if not _current_garmin_gear(snapshot):
            return
        with self._manager.reader() as db:
            gear, listed = canonical_garmin_gear(self._gear_reader, db)
        # A current but empty or malformed inventory is not proof that the
        # initial import succeeded. Leave initialization open for recovery.
        if not gear:
            return
        # Garmin lists no gear activities: skip reading every session.
        activity_rows = _session_rows(self._read_summaries()) if listed else []
        with self._manager.unit_of_work() as db:
            initialized = equipment_store.value(db, GARMIN_INITIALIZED_KEY) is not None
            local_rows = [
                json.loads(text)
                for text in equipment_store.unordered_values(db, EQUIPMENT_PREFIX)
                if text and isinstance(json.loads(text), dict)
            ]
            by_garmin = {
                str(item["garmin_uuid"]): item
                for item in local_rows
                if item.get("garmin_uuid")
            }
            now = self._utc_now()
            # Legacy builds marked an empty first sync as initialized. A marker
            # with no linked local Garmin rows is the bounded recovery case;
            # once any rows are linked, later syncs remain mileage-only.
            initial_import = not initialized or not by_garmin
            if initial_import:
                for item in gear:
                    if item.gear_id not in by_garmin:
                        _insert_initial_garmin_item(db, item, self._today(), now)
            # An explicit assignment, including an unassignment, overrides the link.
            explicit = set(
                _session_assignments(
                    db, activity_rows, self._records(db, ASSIGNMENT_PREFIX, None)
                )
            )
            links = _garmin_links(
                local_rows, listed, activity_rows, _gear_sessions(db, listed)
            )
            derived = _derived_sports(
                local_rows,
                activity_rows,
                {key: value for key, value in links.items() if key not in explicit},
            )
            _refresh_garmin_distances(db, gear, by_garmin, now, derived)
            if not initialized:
                equipment_store.insert(db, GARMIN_INITIALIZED_KEY, "1", now)

    def save(self, payload: dict[str, Any]) -> dict[str, Any]:
        allowed = {
            "id",
            "expected_revision",
            "name",
            "sport",
            "environment",
            "kind",
            "status",
            "parent_id",
            "start_date",
            "initial_distance_km",
            "initial_hours",
            "maintenance_km",
            "maintenance_hours",
            "lifetime_target_km",
        }
        if not isinstance(payload, dict) or set(payload) - allowed:
            raise AppError(400, "Ungültige Ausrüstung.")
        name, start, item_id = _equipment_identity(payload, self._today())
        amounts = _equipment_amounts(payload)
        with self._manager.unit_of_work() as db:
            old = equipment_store.value(db, EQUIPMENT_PREFIX + item_id)
            previous = json.loads(old) if old is not None else None
            if payload.get("id") and not previous:
                raise AppError(404, "Ausrüstung nicht gefunden.")
            # The read lists 100 items; more could never be managed (#2879).
            if (
                previous is None
                and len(equipment_store.values(db, EQUIPMENT_PREFIX)) >= 100
            ):
                raise AppError(409, "Höchstens 100 Ausrüstungsgegenstände.")
            if previous and payload.get("expected_revision") != previous["revision"]:
                raise AppError(409, "Ausrüstung geändert; neu lesen.")
            parent_id = _equipment_parent(db, payload, item_id)
            _validate_equipment_children(db, item_id, parent_id, payload)
            sport = _payload_sport(payload)
            saved = {
                "id": item_id,
                "name": name,
                **_equipment_sport_fields(sport),
                "kind": payload["kind"],
                # An edit that names no status keeps it: it never un-retires.
                "status": payload.get(
                    "status", previous["status"] if previous else "active"
                ),
                "parent_id": parent_id,
                "start_date": start.isoformat(),
                **amounts,
                "revision": previous["revision"] + 1 if previous else 1,
                "updated_at": self._utc_now(),
                "source": "athlete-entered equipment",
                "parent_pending": payload["kind"] == "component" and not parent_id,
            }
            _preserve_equipment_metadata(saved, previous, payload)
            equipment_store.put(
                db,
                EQUIPMENT_PREFIX + item_id,
                json.dumps(saved, allow_nan=False),
                saved["updated_at"],
            )
            change = _record_change(
                db,
                "equipment",
                item_id,
                "update" if previous else "create",
                previous,
                saved,
            )
        return {
            "ok": True,
            "stored_locally": True,
            "equipment": saved,
            "change": change,
        }

    def assign(self, payload: dict[str, Any]) -> dict[str, Any]:
        if isinstance(payload, dict) and set(payload) == {
            "planned_unit_id",
            "equipment_id",
        }:
            return self._assign_planned(payload)
        if not isinstance(payload, dict) or set(payload) != {
            "activity_id",
            "equipment_id",
        }:
            raise AppError(400, "Aktivität und Ausrüstung sind erforderlich.")
        requested = str(payload["activity_id"])
        with self._manager.reader() as db:
            session = canonical_store.live_session_id(db, requested)
            origins = canonical_store.feedback_origin_sessions(db, [(requested, None)])
        references = {
            requested,
            *(() if session is None else (session,)),
        }
        row = next(
            (
                row
                for row in _session_rows(self._read_summaries())
                if references & {str(row["id"]), *row["references"]}
            ),
            None,
        )
        if row is None:
            raise AppError(404, "Kanonische Aktivität nicht gefunden.")
        with self._manager.unit_of_work() as db:
            item = equipment_store.value(
                db, EQUIPMENT_PREFIX + str(payload["equipment_id"])
            )
            equipment = json.loads(item) if item is not None else None
            if payload["equipment_id"] is not None and not assignable_equipment(
                equipment, row
            ):
                raise AppError(400, _NOT_ASSIGNABLE)
            # The assignment belongs to the session it was made for, so it stays
            # with that copy when a bundle is split; it replaces any other
            # assignment of the same session family.
            family = {
                str(row["id"]),
                *canonical_store.session_legacy_keys(db, [str(row["id"])]).get(
                    str(row["id"]), ()
                ),
            }
            key = str(origins.get(requested) or row["id"])
            if key not in family:
                key = str(row["id"])
            for other in family - {key}:
                replaced = stored_value(db, ASSIGNMENT_PREFIX + other)
                equipment_store.delete(db, ASSIGNMENT_PREFIX + other)
                _record_change(
                    db, "equipment_assignment", other, "delete", replaced, None
                )
            previous = stored_value(db, ASSIGNMENT_PREFIX + key)
            saved: dict[str, Any] = {
                "activity_id": key,
                "equipment_id": equipment["id"] if equipment else None,
                "observed_at": self._utc_now(),
            }
            equipment_store.put(
                db, ASSIGNMENT_PREFIX + key, json.dumps(saved), saved["observed_at"]
            )
            change = _record_change(
                db,
                "equipment_assignment",
                key,
                "update" if previous else "create",
                previous,
                saved,
            )
        return {
            "ok": True,
            "stored_locally": True,
            "assignment": saved,
            "change": change,
        }

    def _assign_planned(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Store the athlete's choice for a planned unit (#3011); "Keiner" is null.

        The planned unit itself is not changed, so nothing reaches a provider.
        """
        unit_id = payload["planned_unit_id"]
        if not isinstance(unit_id, str) or not 0 < len(unit_id) <= 200:
            raise AppError(400, "Aktivität und Ausrüstung sind erforderlich.")
        with self._manager.unit_of_work() as db:
            row = planned_unit_sport(db, unit_id)
            if row is None:
                raise AppError(404, "Geplante Einheit nicht gefunden.")
            item = equipment_store.value(
                db, EQUIPMENT_PREFIX + str(payload["equipment_id"])
            )
            equipment = json.loads(item) if item is not None else None
            if payload["equipment_id"] is not None and not assignable_equipment(
                equipment, row
            ):
                raise AppError(400, _NOT_ASSIGNABLE)
            key = PLANNED_PREFIX + unit_id
            previous = stored_value(db, key)
            saved: dict[str, Any] = {
                "planned_unit_id": unit_id,
                "equipment_id": equipment["id"] if equipment else None,
                "observed_at": self._utc_now(),
            }
            equipment_store.put(db, key, json.dumps(saved), saved["observed_at"])
            change = _record_change(
                db,
                "equipment_planned",
                unit_id,
                "update" if previous else "create",
                previous,
                saved,
            )
        return {"ok": True, "stored_locally": True, "assignment": saved, "change": change}

    def save_rule(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Set one kind's default item from today on, or none (#3014).

        Earlier sessions keep what they had; only a confirmed apply changes them.
        """
        if (
            not isinstance(payload, dict)
            or set(payload) != {"kind", "equipment_id", "expected_revision"}
            or payload["kind"] not in RULE_KINDS
            or not isinstance(payload["expected_revision"], int)
            or isinstance(payload["expected_revision"], bool)
        ):
            raise AppError(400, "Art und Ausrüstung der Regel sind erforderlich.")
        kind = payload["kind"]
        today = self._today().isoformat()
        with self._manager.unit_of_work() as db:
            previous = stored_value(db, RULE_PREFIX + kind)
            revision = int((previous or {}).get("revision") or 0)
            if payload["expected_revision"] != revision:
                raise AppError(409, "Regel geändert; neu lesen.")
            if payload["equipment_id"] is not None:
                item = stored_value(db, EQUIPMENT_PREFIX + str(payload["equipment_id"]))
                sport, environment = _RULE_SPORTS[kind]
                if not assignable_equipment(
                    item, {"sport": sport, "environment": environment}
                ):
                    raise AppError(400, _NOT_ASSIGNABLE)
            history = [
                entry
                for entry in (previous or {}).get("history") or []
                if entry.get("from") != today
            ]
            history.append({"from": today, "equipment_id": payload["equipment_id"]})
            saved = {
                "kind": kind,
                "revision": revision + 1,
                "history": history[-RULE_HISTORY_LIMIT:],
            }
            equipment_store.put(db, RULE_PREFIX + kind, json.dumps(saved), self._utc_now())
            change = _record_change(
                db,
                "equipment_rule",
                kind,
                "update" if previous else "create",
                previous,
                saved,
            )
        return {"ok": True, "stored_locally": True, "rule": saved, "change": change}

    def planned_choice(self, unit_id: Any) -> dict[str, Any]:
        """The items a planned unit can take, its own choice, its rule and a suggestion (#3011).

        The suggestion is the item last chosen by the athlete for a session of the
        same sport pair, as for a completed session; nothing is stored by reading.
        """
        if not isinstance(unit_id, str) or not 0 < len(unit_id) <= 200:
            raise AppError(400, "Geplante Einheit ist erforderlich.")
        rows = _session_rows(self._read_summaries())
        with self._manager.reader() as db:
            row = planned_unit_sport(db, unit_id)
            if row is None:
                raise AppError(404, "Geplante Einheit nicht gefunden.")
            unit = json.loads(planning_store.planned_unit_row(db, unit_id)["payload"])
            items = self._records(db, EQUIPMENT_PREFIX, 100)
            own = stored_value(db, PLANNED_PREFIX + unit_id)
            kind = session_kind(
                row["sport"], row["environment"], unit.get(SESSION_FOCUS), None
            )
            covered, rule_item = rule_choice(
                stored_value(db, RULE_PREFIX + str(kind)), str(unit.get("date") or "")
            )
            explicit = _session_assignments(
                db, rows, self._records(db, ASSIGNMENT_PREFIX, None)
            )
        options = [item for item in items if assignable_equipment(item, row)]
        usable = {item["id"] for item in options}
        pairs = {str(other["id"]): _stored_pair(_row_sport(other)) for other in rows}
        recent = [
            record
            for record in explicit.values()
            if record.get("source") in (None, "manual")
            and record.get("equipment_id") in usable
            and pairs.get(str(record["activity_id"])) == _stored_pair(_row_sport(row))
        ]
        return {
            "options": [{"id": item["id"], "name": item["name"]} for item in options],
            "assigned": own.get("equipment_id") if own else None,
            "explicit": own is not None,
            "effective": {"equipment_id": rule_item, "source": "rule"}
            if covered and rule_item is not None and own is None
            else None,
            "suggested": max(
                recent, key=lambda record: str(record.get("observed_at") or "")
            )["equipment_id"]
            if recent
            else None,
        }

    def rule_apply_preview(self, kind: Any) -> dict[str, Any]:
        """How many earlier sessions without an own choice a rule would cover (#3014)."""
        item, sessions = self._rule_candidates(kind)
        return {"kind": kind, "equipment_id": item, "count": len(sessions)}

    def apply_rule(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Give a rule's current item to earlier sessions without an own choice.

        Needs ``confirmed: true``. The writes go in chunks of RULE_APPLY_CHUNK,
        each record tagged with one operation id; one change-history row stands
        for the whole operation, so its undo removes every record still tagged
        and a large apply never evicts the rest of the 1000-row history.
        """
        if not isinstance(payload, dict) or set(payload) != {"kind", "confirmed"}:
            raise AppError(400, "Art der Regel ist erforderlich.")
        if payload["confirmed"] is not True:
            raise AppError(
                409,
                "Frühere Einheiten ändern sich nur nach bestätigter Vorschau.",
                reason="confirmation_required",
            )
        kind = payload["kind"]
        with _APPLYING_LOCK:
            if kind in _APPLYING:
                raise AppError(409, "Diese Regel wird gerade angewendet.")
            _APPLYING.add(kind)
        try:
            return self._apply_rule(kind)
        finally:
            with _APPLYING_LOCK:
                _APPLYING.discard(kind)

    def _apply_rule(self, kind: str) -> dict[str, Any]:
        item, sessions = self._rule_candidates(kind)
        if not sessions:
            return {"ok": True, "stored_locally": True, "count": 0, "change": None}
        operation_id, applied_at = str(uuid.uuid4()), self._utc_now()
        operation = {
            "operation_id": operation_id,
            "kind": kind,
            "equipment_id": item,
            "applied_at": applied_at,
        }
        change = None
        written = 0
        for start in range(0, len(sessions), RULE_APPLY_CHUNK):
            try:
                with self._manager.unit_of_work() as db:
                    # The item is checked again inside every chunk's transaction.
                    item_record = self._rule_item(db, item)
                    if change is None:
                        equipment_store.put(
                            db,
                            RULE_APPLY_PREFIX + operation_id,
                            json.dumps(operation),
                            applied_at,
                        )
                        change = _record_change(
                            db, "equipment_rule_apply", operation_id, "create", None, operation
                        )
                    written += _write_rule_chunk(
                        db, sessions[start : start + RULE_APPLY_CHUNK], item_record, operation
                    )
            except AppError:
                if change is None:
                    raise
                # Earlier chunks stay written; their receipt and undo come back.
                return {
                    "ok": True,
                    "stored_locally": True,
                    "count": written,
                    "change": change,
                    "stopped": "equipment_not_active",
                }
        return {"ok": True, "stored_locally": True, "count": written, "change": change}

    def _rule_candidates(self, kind: Any) -> tuple[str | None, list[dict[str, Any]]]:
        """A rule's current item and the earlier sessions of its kind it can be given.

        Only sessions without an own choice that could take the item by hand count,
        so an outdoor shoe never reaches a treadmill run.
        """
        if kind not in RULE_KINDS:
            raise AppError(400, "Art der Regel ist erforderlich.")
        rows = _session_rows(self._read_summaries())
        with self._manager.reader() as db:
            rule = stored_value(db, RULE_PREFIX + kind)
            entries = (rule or {}).get("history") or []
            current = max(entries, key=lambda entry: str(entry["from"]), default=None)
            if current is None or current.get("equipment_id") is None:
                raise AppError(409, "Für diese Art ist keine Regel gesetzt.")
            item = self._rule_item(db, current["equipment_id"])
            explicit = _session_assignments(
                db, rows, self._records(db, ASSIGNMENT_PREFIX, None)
            )
            earlier = [
                row
                for row in rows
                if row["id"] not in explicit
                and summary_local_date(row) < str(current["from"])
            ]
            foci = _session_foci(db, [row["id"] for row in earlier])
        sessions = [
            row
            for row in earlier
            if session_kind(
                row.get("sport"), row.get("environment"), foci.get(row["id"]), row.get("purpose")
            )
            == kind
            and assignable_equipment(item, row)
        ]
        return current["equipment_id"], sessions

    @staticmethod
    def _rule_item(db: Any, item_id: str | None) -> dict[str, Any]:
        """The rule's item as stored now; one that can no longer be assigned stops the apply."""
        item = stored_value(db, EQUIPMENT_PREFIX + str(item_id))
        if item is None or not assignable_equipment(item, None):
            raise AppError(409, "Die Ausrüstung der Regel ist nicht mehr aktiv.")
        return item

    def maintain(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict) or set(payload) - {
            "equipment_id",
            "date",
            "notes",
        }:
            raise AppError(400, "Ungültige Wartung.")
        try:
            day = date.fromisoformat(str(payload.get("date")))
        except ValueError as exc:
            raise AppError(400, "Wartungsdatum ungültig.") from exc
        item = next(
            (
                item
                for item in self.read(str(payload.get("equipment_id") or ""))["items"]
                if item["id"] == payload.get("equipment_id")
            ),
            None,
        )
        if (
            not item
            or not date.fromisoformat(item["start_date"]) <= day <= self._today()
        ):
            raise AppError(400, "Wartungsgegenstand oder Datum ungültig.")
        saved = {
            "id": str(uuid.uuid4()),
            "equipment_id": item["id"],
            "date": day.isoformat(),
            "notes": str(payload.get("notes") or "")[:1000],
            "distance_km": (
                None
                if item.get("garmin_uuid") and day < self._today()
                else item.get("usage", {}).get("distance_km")
            ),
            "observed_at": self._utc_now(),
        }
        with self._manager.unit_of_work() as db:
            equipment_store.insert(
                db,
                MAINTENANCE_PREFIX + saved["id"],
                json.dumps(saved),
                saved["observed_at"],
            )
            change = _record_change(
                db, "equipment_maintenance", saved["id"], "create", None, saved
            )
        return {
            "ok": True,
            "stored_locally": True,
            "maintenance": saved,
            "change": change,
        }


def session_kind(
    sport: Any, environment: Any, focus: str | None, purpose: str | None = None
) -> str | None:
    """The rule kind of a run or ride (#3014); None for other sports.

    A run without a known focus counts as easy; a race purpose wins over the focus.
    """
    stored = resolve_equipment_sport(sport, environment)
    if stored is None or stored.sport not in (Sport.RUN, Sport.RIDE):
        return None
    if stored.sport is Sport.RIDE:
        indoor = stored.environment.value in {"indoor", "virtual"}
        return f"ride:{'indoor' if indoor else 'outdoor'}"
    if purpose == "race" or focus == "race":
        return "run:race"
    if focus in _INTERVAL_FOCI:
        return "run:intervals"
    return f"run:{'long' if focus == 'long' else 'easy'}"


def _write_rule_chunk(
    db: Any, rows: list[dict[str, Any]], item: dict[str, Any], operation: dict[str, Any]
) -> int:
    """Give one chunk of sessions the rule's item, tagged with the apply's operation id."""
    written = 0
    for row in rows:
        session = str(row["id"])
        # A choice made since the preview stays the athlete's.
        if equipment_store.value(
            db, ASSIGNMENT_PREFIX + session
        ) is not None or not assignable_equipment(item, row):
            continue
        saved = {
            "activity_id": session,
            "equipment_id": item["id"],
            "observed_at": operation["applied_at"],
            "source": "rule",
            "operation_id": operation["operation_id"],
        }
        equipment_store.put(
            db, ASSIGNMENT_PREFIX + session, json.dumps(saved), operation["applied_at"]
        )
        written += 1
    return written


def _session_foci(db: Any, session_ids: Sequence[str]) -> dict[str, str | None]:
    """The stored focus of each session's matched planned unit.

    The athlete, the Coach or the one-time backfill (#1849) stores it; a unit
    without one counts as unknown, which makes a run easy.
    """
    links = activity_detail_store.planned_unit_links(db, session_ids)
    units = {
        row["local_id"]: json.loads(row["payload"])
        for row in planning_store.planned_unit_rows_by_ids(db, list(set(links.values())))
    }
    return {
        session: focus if isinstance(focus := units[unit].get(SESSION_FOCUS), str) else None
        for session, unit in links.items()
        if unit in units
    }


def _current_rules(records: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each kind's revision and its latest choice, as the rules table shows it (#3014)."""
    rules = {kind: {"equipment_id": None, "from": None, "revision": 0} for kind in RULE_KINDS}
    for record in records:
        history = record.get("history") or []
        if record.get("kind") in rules and history:
            latest = max(history, key=lambda entry: str(entry.get("from") or ""))
            rules[record["kind"]] = {
                "equipment_id": latest.get("equipment_id"),
                "from": latest.get("from"),
                "revision": int(record.get("revision") or 0),
            }
    return rules


def rule_choice(rule: dict[str, Any] | None, day: str) -> tuple[bool, str | None]:
    """Whether a rule covers ``day`` and its item then (None is "Keiner")."""
    entries = [
        entry
        for entry in (rule or {}).get("history") or []
        if str(entry.get("from") or "") <= day
    ]
    if not entries:
        return False, None
    return True, max(entries, key=lambda entry: str(entry["from"]))["equipment_id"]


def stored_value(db: Any, key: str) -> dict[str, Any] | None:
    """The JSON record stored under one key, or None."""
    text = equipment_store.value(db, key)
    if text is None:
        return None
    try:
        value = json.loads(text)
    except TypeError, ValueError:
        return None
    return value if isinstance(value, dict) else None


def _record_change(
    db: Any,
    entity_type: str,
    entity_id: str,
    action: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> dict[str, str] | None:
    """Record one equipment change; returns its undo reference, if it changed."""
    record = change_history.record_change(
        db, entity_type, entity_id, action, before, after
    )
    if record is None:
        return None
    return {field: record[field] for field in change_history.UNDO_REFERENCE_FIELDS}


def planned_unit_sport(db: Any, unit_id: str) -> dict[str, Any] | None:
    """The sport and environment of a live planned unit, as an assignment row has them."""
    unit = planning_store.planned_unit_row(db, unit_id)
    if unit is None or unit["tombstone"]:
        return None
    sport = workout_sport_from_record(json.loads(unit["payload"]))
    return {"sport": sport.sport.value, "environment": sport.environment.value}


def assignable_equipment(
    equipment: dict[str, Any] | None, row: dict[str, Any] | None
) -> bool:
    """Whether an item may be assigned: an active, resolved main item of the sport.

    Without the activity row (``row`` None) the sport pair is not compared.
    """
    return bool(
        equipment
        and equipment["status"] == "active"
        and not equipment.get("parent_id")
        and not equipment.get("parent_pending")
        and not equipment.get("sport_pending")
        and (row is None or _item_pair(equipment) == _stored_pair(_row_sport(row)))
    )


def activity_row(
    summaries: Sequence[ActivitySummary], key: str
) -> dict[str, Any] | None:
    """The session row an assignment key names, or None when it is unknown."""
    return next(
        (
            row
            for row in _session_rows(summaries)
            if key in {str(row["id"]), *row["references"]}
        ),
        None,
    )


def equipment_in_use(db: Any, item_id: str) -> bool:
    """Whether a component, assignment, maintenance entry or sensor link names it."""
    return bool(_equipment_children(db, item_id)) or equipment_store.is_referenced(
        db, item_id
    )


def validate_restored_equipment(db: Any, item: dict[str, Any]) -> None:
    """Refuse (409) a restored item whose parent, components or sport no longer fit."""
    payload = {
        key: item.get(key) for key in ("kind", "sport", "environment", "parent_id")
    }
    try:
        if payload["kind"] not in {"shoes", "bike", "component", "other"}:
            raise AppError(400, "Ausrüstung ungültig.")
        _equipment_sport_fields(_payload_sport(payload))
        _equipment_parent(db, payload, str(item["id"]))
        _validate_equipment_children(
            db, str(item["id"]), item.get("parent_id"), payload
        )
    except AppError as exc:
        raise AppError(
            409, "Die Ausrüstung passt nicht mehr zu ihrer Umgebung."
        ) from exc


def _payload_sport(payload: dict[str, Any]) -> StoredSport | None:
    """Return the canonical sport of submitted equipment (canonical value or legacy token)."""
    return resolve_equipment_sport(payload.get("sport"), payload.get("environment"))


def _stored_pair(stored: StoredSport | None) -> tuple[str, str] | None:
    """Return the comparable sport pair; activity types blur indoor and outdoor."""
    if stored is None:
        return None
    return (stored.sport.value, activity_type_environment(stored.environment).value)


def _item_pair(item: dict[str, Any]) -> tuple[str, str] | None:
    """Return the canonical sport pair of a stored equipment item."""
    return _stored_pair(
        resolve_equipment_sport(item.get("sport"), item.get("environment"))
    )


def _equipment_sport_fields(stored: StoredSport | None) -> dict[str, Any]:
    if stored is None:
        raise AppError(400, "Name, Sport, Art oder Status der Ausrüstung ungültig.")
    return {
        "sport": stored.sport.value,
        "environment": stored.environment.value,
        "sport_pending": stored.sport is Sport.OTHER,
    }


def _current_garmin_gear(snapshot: Any) -> bool:
    return bool(
        isinstance(snapshot, dict)
        and (snapshot.get("source_freshness") or {}).get("gear", {}).get("freshness")
        == "current"
    )


def _insert_initial_garmin_item(db: Any, gear: GearItem, today: date, now: str) -> None:
    distance = _garmin_distance_km(gear)
    kind = _garmin_kind(gear)
    sport = _garmin_sport(gear)
    gear_id = gear.gear_id
    item_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "garmin:" + gear_id))
    item = {
        "id": item_id,
        "name": (gear.name or "Ausr\u00fcstung")[:200],
        **_equipment_sport_fields(resolve_equipment_sport(sport)),
        "kind": kind,
        "parent_pending": kind == "component",
        "status": _garmin_status(gear),
        "garmin_status": _garmin_raw_status(gear),
        "parent_id": None,
        "start_date": today.isoformat(),
        "initial_distance_km": distance or 0,
        "initial_hours": 0,
        "maintenance_km": None,
        "maintenance_hours": None,
        "garmin_uuid": gear_id,
        "initial_distance_known": distance is not None,
        "garmin_distance_km": distance,
        "garmin_maximum_meters": _garmin_maximum_meters(gear),
        "lifetime_target_km": _garmin_lifetime_target_km(gear),
        "lifetime_target_source": ProviderId.GARMIN.value,
        "revision": 1,
        "updated_at": now,
        "source": GARMIN_INITIAL_SOURCE,
    }
    equipment_store.insert_if_absent(
        db, EQUIPMENT_PREFIX + item_id, json.dumps(item), now
    )


def _refresh_garmin_distances(
    db: Any,
    gear: list[GearItem],
    by_garmin: dict[str, dict[str, Any]],
    now: str,
    derived_sports: dict[str, StoredSport],
) -> None:
    for item in gear:
        linked = by_garmin.get(item.gear_id)
        if linked is None:
            continue
        changed = _update_garmin_gear(linked, item)
        stored = derived_sports.get(str(linked["id"]))
        if stored is not None and linked.get("sport_pending"):
            linked.update(_equipment_sport_fields(stored))
            changed = True
        if not changed:
            continue
        linked["updated_at"] = now
        equipment_store.update(
            db, EQUIPMENT_PREFIX + str(linked["id"]), json.dumps(linked), now
        )


def _equipment_children(db: Any, item_id: str) -> list[dict[str, Any]]:
    return [json.loads(text) for text in equipment_store.child_values(db, item_id)]


def _validate_equipment_children(
    db: Any, item_id: str, parent_id: str | None, payload: dict[str, Any]
) -> None:
    children = _equipment_children(db, item_id)
    invalid_parent = parent_id or payload["kind"] == "component"
    mismatched_sport = any(
        _item_pair(item) != _stored_pair(_payload_sport(payload)) for item in children
    )
    if children and (invalid_parent or mismatched_sport):
        raise AppError(
            409,
            "Vorhandene Komponenten benötigen diesen Hauptgegenstand und dessen Sportart.",
        )


def _garmin_distance_km(gear: GearItem) -> float | None:
    distance = number(gear.total_distance_m)
    return round(distance / 1000, 2) if distance is not None else None


def _garmin_maximum_meters(gear: GearItem) -> float | None:
    value = number(gear.maximum_distance_m)
    return value if _valid_positive_number(value) else None


def _garmin_lifetime_target_km(gear: GearItem) -> float | None:
    maximum_meters = _garmin_maximum_meters(gear)
    return round(maximum_meters / 1000, 2) if maximum_meters is not None else None


def _lifetime_projection(usage_km: Any, target_km: Any) -> dict[str, float] | None:
    usage = number(usage_km)
    if usage is None or not _valid_positive_number(target_km):
        return None
    percent = usage / target_km * 100
    if not math.isfinite(percent):
        return None
    return {
        "usage_km": round(usage, 2),
        "target_km": round(target_km, 2),
        "percent": round(percent, 1),
        "progress_percent": round(min(100.0, percent), 1),
    }


def _garmin_sport(gear: GearItem) -> str:
    value = _garmin_gear_text(gear)
    if any(token in value for token in ("cycling", "cycle", "ride", "radfahren")):
        return "Ride"
    if _garmin_kind(gear) in {"bike", "component"}:
        return "Ride"
    if _garmin_kind(gear) == "shoes" or any(
        token in value for token in ("running", "laufen", "run")
    ):
        return "Run"
    if "swim" in value:
        return "Swim"
    return "Other"


def _garmin_kind(gear: GearItem) -> str:
    value = _garmin_gear_text(gear)
    if any(
        token in value for token in ("shoe", "footwear", "laufschuh", "running shoe")
    ):
        return "shoes"
    if any(
        token in value
        for token in (
            "component",
            "part",
            "kette",
            "chain",
            "cassette",
            "crank",
            "derailleur",
            "schaltwerk",
            "rotor",
            "brake",
            "bremse",
            "reifen",
            "tire",
            "tyre",
            "wheel",
            "laufrad",
            "pedal",
            "chainring",
            "kettenblatt",
            "handlebar",
            "lenker",
            "groupset",
        )
    ):
        return "component"
    if any(token in value for token in ("bike", "bicycle", "biking", "rad")):
        return "bike"
    return "other"


def _garmin_gear_text(gear: GearItem) -> str:
    return " ".join(
        (text or "").lower()
        for text in (gear.type_label, gear.name, gear.activity_type_label)
    )


def _garmin_status(gear: GearItem) -> str:
    value = _garmin_raw_status(gear).lower()
    return (
        "archived"
        if any(
            token in value
            for token in ("retir", "archiv", "inactive", "inaktiv", "ausgemustert")
        )
        else "active"
    )


def _garmin_raw_status(gear: GearItem) -> str:
    return (gear.status_label or "").strip()[:100]


def _garmin_item(gear: GearItem) -> dict[str, Any]:
    distance_km = _garmin_distance_km(gear)
    goal = _garmin_maximum_meters(gear)
    goal_km = round(goal / 1000, 2) if goal is not None else None
    lifetime = _lifetime_projection(distance_km, goal_km)
    return {
        "id": gear.gear_id,
        "name": (gear.name or "Ausr\u00fcstung")[:200],
        "kind": (gear.type_label or "")[:100],
        "status": _garmin_status(gear),
        "garmin_status": _garmin_raw_status(gear),
        "distance_km": distance_km,
        "goal_km": goal_km,
        "usage_percent": lifetime["percent"] if lifetime else None,
        "lifetime": lifetime,
        "sessions": number(gear.total_activities),
        "source": "Garmin Connect",
    }


def _equipment_identity(payload: dict, today: date) -> tuple[str, date, str]:
    name = str(payload.get("name") or "").strip()
    if (
        not name
        or len(name) > 200
        or _payload_sport(payload) is None
        or not isinstance(payload.get("kind"), str)
        or payload.get("kind") not in {"shoes", "bike", "component", "other"}
        or not isinstance(payload.get("status", "active"), str)
        or payload.get("status", "active") not in {"active", "archived"}
    ):
        raise AppError(400, "Name, Sport, Art oder Status der Ausrüstung ungültig.")
    try:
        start = date.fromisoformat(str(payload.get("start_date")))
        item_id = str(payload.get("id") or uuid.uuid4())
        uuid.UUID(item_id)
    except ValueError as exc:
        raise AppError(400, "Startdatum oder Ausrüstungs-ID ungültig.") from exc
    if not date(2010, 1, 1) <= start <= today:
        raise AppError(400, "Ausrüstungsbeginn liegt außerhalb des gültigen Zeitraums.")

    return name, start, item_id


def _equipment_amounts(payload: dict) -> dict[str, Any]:
    amounts = {}
    for field, maximum in (
        ("initial_distance_km", 1000000),
        ("initial_hours", 100000),
        ("maintenance_km", 1000000),
        ("maintenance_hours", 100000),
        ("lifetime_target_km", 1000000),
    ):
        value = payload.get(field)
        if value is not None and (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            or not 0 <= value <= maximum
        ):
            raise AppError(400, "Ausrüstungszähler oder Wartungsintervall ungültig.")
        if field.startswith("initial") and value is None:
            raise AppError(
                400, "Anfangsstand muss ausdrücklich als Zahl angegeben werden."
            )
        if field == "lifetime_target_km" and value is not None and value <= 0:
            raise AppError(400, "Die Ziel-Laufleistung muss größer als null sein.")
        amounts[field] = value

    return amounts


def _equipment_parent(db: Any, payload: dict, item_id: str) -> str | None:
    parent_id = payload.get("parent_id") or None
    if payload["kind"] == "component" and not parent_id:
        raise AppError(400, "Eine Komponente benötigt einen Hauptgegenstand.")
    if parent_id:
        parent = equipment_store.value(db, EQUIPMENT_PREFIX + str(parent_id))
        if (
            payload["kind"] != "component"
            or parent is None
            or parent_id == item_id
            or json.loads(parent).get("parent_id")
            or json.loads(parent)["kind"] == "component"
            or _item_pair(json.loads(parent)) != _stored_pair(_payload_sport(payload))
        ):
            raise AppError(
                400,
                "Komponente benötigt einen vorhandenen Hauptgegenstand ohne Elternkomponente.",
            )

    return parent_id


def _update_usage(
    item: dict,
    rows: list[dict],
    assignments: dict,
    maintenance: list[dict],
    today: date,
    garmin_usage: dict[str, float | None],
    partial_history: bool = False,
) -> None:
    eligible = [row for row in rows if _counts_for(item, row, assignments, today)]
    events = sorted(
        [row for row in maintenance if row["equipment_id"] == item["id"]],
        key=lambda row: (row["date"], row["observed_at"]),
    )
    distance = sum(number(row.get("distance_m")) or 0 for row in eligible) / 1000
    garmin_distance = item.get("garmin_distance_km")
    if garmin_distance is None:
        garmin_distance = garmin_usage.get(str(item.get("garmin_uuid")))
    hours = sum(number(summary_duration_s(row)) or 0 for row in eligible) / 3600
    if item.get("garmin_uuid") and garmin_distance is None:
        distance_km = None
    else:
        total_distance = (
            garmin_distance
            if garmin_distance is not None
            else item["initial_distance_km"] + distance
        )
        distance_km = round(total_distance, 2)
    item["usage"] = {
        "distance_km": distance_km,
        "hours": round(item["initial_hours"] + hours, 2),
        "assigned_sessions": len(eligible),
        "distance_known_sessions": sum(
            number(row.get("distance_m")) is not None for row in eligible
        ),
        "time_known_sessions": sum(
            number(summary_duration_s(row)) is not None for row in eligible
        ),
        **_maintenance_usage(item, eligible, events, garmin_distance, partial_history),
    }
    target_km = item.get("lifetime_target_km")
    if target_km is None and _valid_positive_number(item.get("garmin_maximum_meters")):
        target_km = item["garmin_maximum_meters"] / 1000
    item["lifetime"] = _lifetime_projection(distance_km, target_km)
    item["maintenance"] = events


def _counts_for(item: dict, row: dict, assignments: dict, today: date) -> bool:
    """Return whether the row's effective assignment counts toward the item today.

    An item counts rows from its start date on. Garmin lists a gear item's whole
    history, so rows it links are not cut off at the date the main item was
    imported. A component still counts only from its own start date.
    """
    owner = item.get("parent_id") or item["id"]
    assignment = next(
        (
            assignment
            for assignment in assignments.get(str(row.get("id")), ())
            if assignment.get("equipment_id") == owner
        ),
        None,
    )
    day = iso_date_prefix(str(row.get("started_at_local") or ""))
    if assignment is None or not day:
        return False
    garmin_history = assignment.get("source") == GARMIN_GEAR_SOURCE and not item.get(
        "parent_id"
    )
    started = garmin_history or item["start_date"] <= day
    return started and day <= today.isoformat()


def _maintenance_usage(
    item: dict,
    eligible: list[dict],
    events: list[dict],
    garmin_distance: float | None = None,
    partial_history: bool = False,
) -> dict[str, Any]:
    latest = events[-1] if events else None
    ambiguous, since = _maintenance_sessions(eligible, latest)
    distance = _maintenance_distance(item, since, latest, garmin_distance)
    hours = _maintenance_hours(item, since, latest)
    reached = _maintenance_reached(item, distance, hours)
    uncertain = (
        _maintenance_uncertain(item, since, ambiguous)
        or (bool(item.get("maintenance_km")) and distance is None)
        or (partial_history and _session_counted_interval(item))
    )
    if reached:
        due = True
    elif uncertain:
        due = None
    else:
        due = False
    return {
        "maintenance_distance_km": round(distance, 2) if distance is not None else None,
        "maintenance_hours": round(hours, 2),
        "maintenance_due": due,
        "maintenance_same_day_sessions": len(ambiguous),
        "maintenance_coverage": "partial" if uncertain else "known_assignments",
    }


def _maintenance_sessions(
    eligible: list[dict], latest: dict | None
) -> tuple[list[dict], list[dict]]:
    ambiguous = [
        row
        for row in eligible
        if latest and str(row.get("started_at_local") or "").startswith(latest["date"])
    ]
    since = [
        row
        for row in eligible
        if not latest
        or iso_date_prefix(str(row.get("started_at_local") or "")) > latest["date"]
    ]
    return ambiguous, since


def _maintenance_distance(
    item: dict, since: list[dict], latest: dict | None, garmin_distance: float | None
) -> float | None:
    if item.get("garmin_uuid"):
        if garmin_distance is None:
            return None
        if latest and latest.get("distance_km") is None:
            return None
        baseline = number(latest.get("distance_km")) if latest else 0
        return max(0, garmin_distance - (baseline or 0))
    local_distance = sum(number(row.get("distance_m")) or 0 for row in since) / 1000
    return local_distance + (item["initial_distance_km"] if not latest else 0)


def _maintenance_hours(item: dict, since: list[dict], latest: dict | None) -> float:
    hours = sum(number(summary_duration_s(row)) or 0 for row in since) / 3600
    return hours + (item["initial_hours"] if not latest else 0)


def _maintenance_reached(item: dict, distance: float | None, hours: float) -> bool:
    distance_due = bool(
        item.get("maintenance_km")
        and distance is not None
        and distance >= item["maintenance_km"]
    )
    hours_due = bool(
        item.get("maintenance_hours") and hours >= item["maintenance_hours"]
    )
    return distance_due or hours_due


def _session_counted_interval(item: dict) -> bool:
    """Return whether a maintenance interval depends on the linked sessions.

    Hours always come from sessions. A Garmin item's distance is Garmin's own total.
    """
    return bool(
        item.get("maintenance_hours")
        or (item.get("maintenance_km") and not item.get("garmin_uuid"))
    )


def _maintenance_uncertain(
    item: dict, since: list[dict], ambiguous: list[dict]
) -> bool:
    return bool(ambiguous) or any(
        item.get(interval) and any(number(measure(row)) is None for row in since)
        for interval, measure in (
            ("maintenance_km", lambda row: row.get("distance_m")),
            ("maintenance_hours", summary_duration_s),
        )
    )


def _preserve_equipment_metadata(
    saved: dict[str, Any], previous: dict[str, Any] | None, payload: dict[str, Any]
):
    if previous and "lifetime_target_km" not in payload:
        saved["lifetime_target_km"] = previous.get("lifetime_target_km")
        if previous.get("lifetime_target_source"):
            saved["lifetime_target_source"] = previous["lifetime_target_source"]
    elif "lifetime_target_km" in payload:
        saved["lifetime_target_source"] = "local"
    if previous and previous.get("garmin_uuid"):
        saved["garmin_uuid"] = previous["garmin_uuid"]
        if previous.get("garmin_distance_km") is not None:
            saved["garmin_distance_km"] = previous["garmin_distance_km"]
        for field in ("garmin_maximum_meters", "garmin_status"):
            if previous.get(field) is not None:
                saved[field] = previous[field]


def _partial_garmin_history(
    items: list[dict[str, Any]], gear: list[GearItem]
) -> set[str]:
    """Return main item ids whose Garmin activity list is truncated or outdated."""
    partial = {entry.gear_id for entry in gear if entry.activity_list_partial}
    return {
        item["id"]
        for item in items
        if item.get("garmin_uuid") and str(item["garmin_uuid"]) in partial
    }


def _session_rows(summaries: Sequence[ActivitySummary]) -> list[dict[str, Any]]:
    """Return the summaries keyed as assignments are stored, with their references.

    ``id`` is the assignment key, the session id; ``references`` are the other ids
    naming the session.
    """
    rows = []
    for summary in summaries:
        record_ids = summary.get("record_ids") or {}
        rows.append(
            {
                **summary,
                "id": stored_activity_key(summary),
                "session_id": str(summary.get("id") or ""),
                "references": {
                    str(summary.get("id") or ""),
                    *(str(value) for value in record_ids.values() if value),
                },
            }
        )
    return rows


def _row_sport(row: dict[str, Any]) -> StoredSport | None:
    """Return the equipment sport of a session summary."""
    return resolve_equipment_sport(row.get("sport"), row.get("environment"))


def _gear_sessions(db: Any, listed: GearActivities) -> dict[str, str]:
    """Return the canonical session of each listed Garmin activity."""
    garmin_ids = [
        str(activity_id)
        for activity_ids in listed.values()
        for activity_id in activity_ids
    ]
    if not garmin_ids:
        return {}
    return canonical_store.provider_activity_sessions(
        db, ProviderId.GARMIN.value, garmin_ids
    )


def _garmin_links(
    items: list[dict[str, Any]],
    activity_ids: GearActivities,
    rows: list[dict[str, Any]],
    sessions: dict[str, str] | None = None,
) -> dict[str, list[str]]:
    """Map activity keys to every main item whose Garmin gear lists the activity.

    Garmin's own gear-to-activity list is the link. A Garmin activity id reaches
    its session (``sessions``), whatever providers the session holds. A session
    counts once. Components and items without a Garmin gear item that lists activities
    never link; a gear item without a known activity list is unknown, not empty.
    Garmin records several gear items per activity and counts the activity in
    each item's totals, so an activity listed for several main items links to
    each of them.
    """
    if not activity_ids:
        return {}
    by_garmin = _rows_by_garmin_id(rows, sessions or {})
    owners: dict[str, set[str]] = {}
    for item in items:
        if item.get("parent_id") or item.get("kind") == "component":
            continue
        for activity_id in _listed_row_ids(
            activity_ids.get(str(item.get("garmin_uuid")), []), by_garmin
        ):
            owners.setdefault(activity_id, set()).add(item["id"])
    return {
        activity_id: sorted(equipment_ids)
        for activity_id, equipment_ids in owners.items()
    }


def _listed_row_ids(garmin_ids: list[Any], by_garmin: dict[str, set[str]]) -> set[str]:
    return {
        activity_id
        for garmin_id in garmin_ids
        for activity_id in by_garmin.get(str(garmin_id), ())
    }


def _rows_by_garmin_id(
    rows: list[dict[str, Any]], sessions: dict[str, str]
) -> dict[str, set[str]]:
    """Map each Garmin activity to the keys of the sessions it belongs to."""
    keys = {str(row["session_id"]): str(row["id"]) for row in rows}
    by_garmin: dict[str, set[str]] = {}
    for garmin_id, session in sessions.items():
        if session in keys:
            by_garmin.setdefault(garmin_id, set()).add(keys[session])
    return by_garmin


def _session_assignments(
    db: Any, rows: list[dict[str, Any]], records: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Return the explicit assignments keyed by the session id they belong to.

    New assignments are stored under the session id. One stored under a provider
    record id or an alias session id of a session (before that rule) still counts
    for the session; the session-id assignment wins over it, else the newest by
    ``observed_at``. A record of no known session keeps its stored key.
    """
    stored = {str(record["activity_id"]): record for record in records}
    sessions = [str(row["id"]) for row in rows if row["id"]]
    # Only a family that names a stored key not under its session id can move
    # an assignment; reading every family took seconds on a long history (#3017).
    named = canonical_store.legacy_key_sessions(db, sorted(set(stored) - {*sessions}))
    legacy = canonical_store.session_legacy_keys(
        db, [key for key in sessions if key in named]
    )
    result = dict(stored)
    for row in rows:
        key = str(row["id"])
        candidates = [
            old
            for record_id in legacy.get(key, ())
            if record_id != key and (old := result.pop(record_id, None)) is not None
        ]
        if candidates and key not in stored and key not in result:
            newest = max(
                candidates, key=lambda item: str(item.get("observed_at") or "")
            )
            result[key] = {**newest, "activity_id": key}
    return result


def _assignment_choice(
    activity_id: str,
    rows: list[dict[str, Any]],
    items: list[dict[str, Any]],
    explicit: dict[str, dict[str, Any]],
    assignments: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any] | None:
    """The items one session can be assigned, its own choice and a suggestion (#2879).

    The suggestion is the item last explicitly assigned to a session of the same
    sport pair (indoor and outdoor apart) that the session can still take; it is
    derived on every read, never stored and never assigned without the athlete.
    """
    row = next((row for row in rows if row["id"] == activity_id), None)
    if row is None:
        return None
    options = [item for item in items if assignable_equipment(item, row)]
    usable = {item["id"] for item in options}
    pair = _stored_pair(_row_sport(row))
    pairs = {str(other["id"]): _stored_pair(_row_sport(other)) for other in rows}
    recent = [
        record
        for record in explicit.values()
        if record.get("source") in (None, "manual")
        and record.get("equipment_id") in usable
        and pairs.get(str(record["activity_id"])) == pair
    ]
    record = explicit.get(activity_id)
    # Only the athlete's own record is a choice; a planned choice or rule is the effective item.
    own = record if record and record.get("source") in (None, "manual") else None
    effective = next(iter((assignments or {}).get(activity_id) or ()), None)
    return {
        "effective": None
        if effective is None
        else {
            "equipment_id": effective.get("equipment_id"),
            "source": effective.get("source") or "manual",
        },
        "options": [{"id": item["id"], "name": item["name"]} for item in options],
        "assigned": own.get("equipment_id") if own else None,
        "explicit": own is not None,
        "suggested": max(
            recent, key=lambda record: str(record.get("observed_at") or "")
        )["equipment_id"]
        if recent
        else None,
    }


def _effective_assignments(
    rows: list[dict[str, Any]],
    explicit: dict[str, dict[str, Any]],
    links: dict[str, list[str]],
) -> dict[str, list[dict[str, Any]]]:
    """Return each activity's explicit assignment or its Garmin gear links.

    An explicit record, including one that unassigns, replaces every Garmin link
    of its activity. Garmin links carry no sport check: shoes used for walks and
    runs count both.
    """
    effective = {activity_id: [row] for activity_id, row in explicit.items()}
    for row in rows:
        activity_id = str(row.get("id"))
        if activity_id not in effective and activity_id in links:
            effective[activity_id] = [
                {
                    "activity_id": activity_id,
                    "equipment_id": equipment_id,
                    "source": GARMIN_GEAR_SOURCE,
                }
                for equipment_id in links[activity_id]
            ]
    return effective


def _assignment_list(
    assignments: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Flatten the assignments up to the list limit, keeping each activity whole."""
    listed: list[dict[str, Any]] = []
    for activity_assignments in assignments.values():
        if len(listed) + len(activity_assignments) > ASSIGNMENT_LIST_LIMIT:
            break
        listed.extend(activity_assignments)
    return listed


def _derived_sports(
    items: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    links: dict[str, list[str]],
) -> dict[str, StoredSport]:
    """Return the sport an open item's linked activities agree on.

    Only items still as imported from Garmin, with an open sport, no components
    and no children derive one; an athlete-saved item keeps its sport. A
    single sport pair must cover at least three quarters of all linked activities,
    unknown and other types included, and at least three of them.
    """
    open_ids = _sport_derivable_ids(items)
    counts: dict[str, Counter[tuple[str, str] | None]] = {}
    stored: dict[tuple[str, str], StoredSport] = {}
    for row in rows:
        equipment_ids = [
            equipment_id
            for equipment_id in links.get(str(row.get("id")), ())
            if equipment_id in open_ids
        ]
        if not equipment_ids:
            continue
        sport = _row_sport(row)
        pair = _stored_pair(sport) if sport and sport.sport is not Sport.OTHER else None
        for equipment_id in equipment_ids:
            counts.setdefault(equipment_id, Counter())[pair] += 1
        if sport and pair:
            stored.setdefault(pair, sport)
    derived = {}
    for equipment_id, counter in counts.items():
        top = _dominant_pair(counter)
        if top is not None:
            derived[equipment_id] = stored[top]
    return derived


def _sport_derivable_ids(items: list[dict[str, Any]]) -> set[str]:
    """Return main items still as imported from Garmin with an open sport."""
    parents = {item.get("parent_id") for item in items}
    return {
        str(item["id"])
        for item in items
        if item.get("sport_pending")
        and item.get("source") == GARMIN_INITIAL_SOURCE
        and not item.get("parent_id")
        and item.get("kind") != "component"
        and item["id"] not in parents
    }


def _dominant_pair(counter: Counter[tuple[str, str] | None]) -> tuple[str, str] | None:
    """Return the sport pair that meets the derivation count and share."""
    top = max(
        (pair for pair in counter if pair is not None),
        key=counter.__getitem__,
        default=None,
    )
    if top is None or counter[top] < SPORT_DERIVATION_MIN_ROWS:
        return None
    return top if counter[top] / counter.total() >= SPORT_DERIVATION_SHARE else None


def _update_garmin_lifetime_target(linked: dict[str, Any], maximum_meters: Any) -> bool:
    """Follow Garmin's maximum while the target is Garmin's or unset; report a change."""
    if linked.get(
        "lifetime_target_source"
    ) != ProviderId.GARMIN and _valid_positive_number(linked.get("lifetime_target_km")):
        return False
    target = round(maximum_meters / 1000, 2)
    if (
        linked.get("lifetime_target_km") == target
        and linked.get("lifetime_target_source") == ProviderId.GARMIN
    ):
        return False
    linked["lifetime_target_km"] = target
    linked["lifetime_target_source"] = ProviderId.GARMIN.value
    return True


def _update_garmin_gear(linked: dict[str, Any], gear: GearItem) -> bool:
    changed = False
    distance = _garmin_distance_km(gear)
    if distance is not None and linked.get("garmin_distance_km") != distance:
        linked["garmin_distance_km"] = distance
        changed = True
    raw_status = _garmin_raw_status(gear)
    if linked.get("garmin_status") != raw_status:
        linked["garmin_status"] = raw_status
        changed = True
    maximum_meters = _garmin_maximum_meters(gear)
    if maximum_meters is not None:
        if linked.get("garmin_maximum_meters") != maximum_meters:
            linked["garmin_maximum_meters"] = maximum_meters
            changed = True
        changed = _update_garmin_lifetime_target(linked, maximum_meters) or changed
    return changed
