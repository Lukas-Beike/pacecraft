"""Create Coach action previews and approval manifests."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

from backend.athlete.local_date import LocalDate
from backend.canonical.vocabulary import ProviderId, RemoteEntityKind
from backend.coach.mcp_snapshots import McpSnapshotStore
from backend.coach.proposal_models import (
    COACH_ACTION_TTL_SECONDS,
    _utc_now,
    coach_action_hash,
    coach_action_view,
    prune_expired_coach_proposals,
)
from backend.coach.proposal_validation import (
    _validate_remote_coach_write,
    remote_coach_write_diff,
    remote_write_target,
    validated_coach_action_preview_input,
)
from backend.coach.write_gate import garmin_effects
from backend.db import planning_store
from backend.db.manager import DatabaseManager
from backend.db.repositories import (
    CompetitionRepository,
    KeyValueRepository,
    PlanAdjustmentRepository,
)
from backend.errors import AppError
from backend.planning import library as planning_library
from backend.planning import planned_units
from backend.planning.garmin_orphans import find_orphans, removal_entries
from backend.planning.intervals_orphans import (
    find_intervals_orphans,
    leftover_ids,
    sync_entries,
)
from backend.planning.push_state import beyond_garmin_horizon, skips_intervals
from backend.planning.repository import parse_payload
from backend.planning.workout_export import past_export_horizon
from backend.providers.intervals_workouts import intervals_record_type
from backend.sync.authority import competition_push_manifest
from backend.sync.jobs import job_provider_payload

_MAX_REMOTE_APPROVAL_DETAILS = 5000
# Entries of one Garmin plan_push job (backend/sync/jobs.py).
_MAX_GARMIN_ENTRIES = 28
# A full MCP credential's sync (#4402, #4432): at most 14 deletions at
# Intervals.icu and 7 removals of the app's own Garmin workouts per call, at any
# date, Garmin sends only within its 14-day horizon (#4456), and no competition
# sync while a competition is in conflict.
MCP_MAX_DELETIONS = 14
MCP_MAX_GARMIN_REMOVALS = 7
MCP_SYNC_GUIDANCE = (
    "Über MCP höchstens 14 Löschungen bei Intervals.icu oder 7 eigene Workouts "
    "bei Garmin, an Garmin nur die nächsten 14 Tage und keine Wettkämpfe im "
    "Konflikt; alles Weitere in der Pacecraft-App synchronisieren."
)


def _utc_today() -> date:
    return datetime.now(UTC).date()


def _approval_date(value: Any) -> str:
    if value in (None, ""):
        return "Datum unbekannt"
    try:
        return LocalDate.parse(value).isoformat()
    except (TypeError, ValueError) as exc:
        raise AppError(
            409, "Die Vorschau enthält ein ungültiges Datum.", reason="invalid_date"
        ) from exc


class CoachProposalCreationService:
    def __init__(
        self,
        database_manager: DatabaseManager,
        *,
        ttl_seconds: int = COACH_ACTION_TTL_SECONDS,
        now: Callable[[], float] = time.time,
        utc_now: Callable[[], str] = _utc_now,
        uuid_factory: Callable[[], uuid.UUID] = uuid.uuid4,
        today: Callable[[], date] | None = None,
    ) -> None:
        self._today = today or _utc_today
        self._database_manager = database_manager
        self._ttl_seconds = ttl_seconds
        self._now = now
        self._utc_now = utc_now
        self._uuid_factory = uuid_factory

    def create(self, values: Any, session_csrf_hash: str) -> dict[str, Any]:
        action_type, target_system, object_ids, diff, payload = (
            validated_coach_action_preview_input(values)
        )
        proposal_id = str(self._uuid_factory())
        expires_at = self._now() + self._ttl_seconds
        created_at = self._utc_now()
        with self._database_manager.unit_of_work() as db:
            # Expired authorization artifacts are deleted on the write path only.
            prune_expired_coach_proposals(db, self._now())
            db.execute(
                "INSERT INTO coach_action_proposals "
                "(id, session_csrf_hash, action_type, target_system, object_ids, "
                "diff, payload, payload_hash, status, expires_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'preview', ?, ?)",
                (
                    proposal_id,
                    str(session_csrf_hash),
                    action_type,
                    target_system,
                    json.dumps(object_ids, ensure_ascii=False, separators=(",", ":")),
                    json.dumps(diff, ensure_ascii=False, separators=(",", ":")),
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    coach_action_hash(payload),
                    expires_at,
                    created_at,
                ),
            )
            row = db.execute(
                "SELECT * FROM coach_action_proposals WHERE id=?", (proposal_id,)
            ).fetchone()
            result = {
                "status": "preview",
                "proposed_action": coach_action_view(dict(row)),
            }
        return result

    def removes_garmin_workouts(
        self, tool: str, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> bool:
        """Whether a named remote write still asks on a card (#2342).

        An explicit Garmin removal does, and so does a retry of a Garmin job
        that removes a workout other than the orphans a send cleans up itself;
        a full MCP credential's sync never does: its bounds decide (#4402).
        """
        if intent.get("mcp_full") is True:
            return False
        if tool == "push_strength_to_garmin":
            return garmin_effects(arguments)[0]
        if tool != "resolve_training_sync_conflict" or not arguments.get("job_id"):
            return False
        with self._database_manager.reader() as db:
            row = job_provider_payload(db, str(arguments["job_id"]))
            try:
                payload = json.loads(row["payload"]) if row else {}
            except TypeError, ValueError:
                payload = {}
            if (
                row is None
                or row["provider"] != ProviderId.GARMIN
                or not isinstance(payload, dict)
            ):
                return False
            orphans = {
                item.local_id for item in find_orphans(db, self._today(), limit=None)[0]
            }
        return any(
            isinstance(entry, dict)
            and entry.get("remove") is True
            and entry.get("library_workout_id") not in orphans
            for entry in payload.get("entries") or []
        )

    def mcp_sync_bounds(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Refuse a full MCP credential's sync beyond its bounds before anything
        is queued, else count what it creates, changes and deletes (#4402).

        ``arguments`` are the bound ones, the leftovers a sync carries included;
        ``left_for_app`` counts those it leaves to a sync in the app (#4424).
        ``mcp_deleted`` counts the deletions that come from MCP deletes, and
        ``mcp_turns`` names those MCP turns, newest first (#4438).
        """
        today = self._today()
        table = "planned_units"
        with self._database_manager.reader() as db:
            if tool == "sync_competitions":
                manifest = arguments.get("_approval_manifest") or []
                counts, deleted = _competition_counts(db, manifest)
                table = "competition_sync_tombstones"
            elif tool == "push_strength_to_garmin":
                entries = arguments.get("entries") or []
                counts, deleted = _garmin_counts(db, entries, today)
            else:
                # A plan sync; an illness pause sync names no unit (#4432).
                entries = arguments.get("entries") or []
                counts, deleted = _plan_sync_counts(db, entries, today)
            left = _left_for_app(db, tool, arguments, today)
            turns = (
                McpSnapshotStore(KeyValueRepository(_utc_now)).removals_by_turn(
                    db, table, deleted
                )
                if counts is not None
                else {}
            )
        if counts is None:
            raise AppError(409, MCP_SYNC_GUIDANCE, reason="mcp_sync_bounds")
        return {
            **counts,
            "left_for_app": left,
            "mcp_deleted": sum(turns.values()),
            "mcp_turns": list(turns),
        }

    def prepare_remote_write(
        self,
        tool: str,
        arguments: dict[str, Any],
        intent: dict[str, Any],
        *,
        conversation_id: str,
        client_turn_id: str,
        session_csrf_hash: str,
        card: bool = True,
    ) -> dict[str, Any]:
        """Bind a Coach remote write to stored state, as its card would show it.

        Returns the payload to dispatch, the rows a card lists and what the
        result adds: the deletions at the provider and, for a full MCP
        credential's sync, its bounded counts (#4402). A card-free run (#2342)
        binds the same state but keeps the request's own unit scope: only units
        the server adds (orphan leftovers) gain a token, since no card shows the
        athlete the model's selection.
        """
        if not conversation_id or not client_turn_id or not session_csrf_hash:
            raise AppError(
                403, "Die Remote-Aktion ist nicht an eine Coach-Sitzung gebunden."
            )
        request = intent.get("request") if isinstance(intent, dict) else None
        source_ids = (
            request.get("source_message_ids") if isinstance(request, dict) else None
        )
        if not isinstance(source_ids, list) or not source_ids:
            raise AppError(403, "Die Remote-Aktion hat keinen gültigen Nutzerauftrag.")
        payload: dict[str, Any] = {
            "tool": tool,
            "arguments": _approved_remote_arguments(
                tool,
                arguments,
                intent,
                database_manager=self._database_manager,
                today=self._today(),
            ),
            "conversation_id": str(conversation_id)[:160],
            "client_turn_id": str(client_turn_id)[:160],
        }
        authorized = _card_authorized_intent(
            tool, payload["arguments"], intent, self._database_manager
        )
        if not card and authorized is not intent:
            chosen = {
                str(entry.get("library_workout_id") or entry.get("local_id") or "")
                for entry in arguments.get("entries") or []
                if isinstance(entry, dict)
            }
            added = {
                token
                for token in authorized["authorization_scope"]
                if token.startswith(("planned_unit:", "library_workout:"))
                and token.partition(":")[2] not in chosen
            }
            authorized = {
                **intent,
                "authorization_scope": sorted(
                    {*intent.get("authorization_scope", []), *added}
                ),
            }
        payload["intent"] = authorized
        _validate_remote_coach_write(payload)
        details = _remote_write_approval_details(
            tool,
            payload["arguments"],
            intent,
            self._database_manager,
            today=self._today(),
        )
        removals = remote_removal_lines(details)
        receipt: dict[str, Any] = {"remote_removals": removals} if removals else {}
        if intent.get("mcp_full") is True:
            receipt["sync_counts"] = self.mcp_sync_bounds(tool, payload["arguments"])
        return {"payload": payload, "details": details, "receipt": receipt}

    def create_remote_write(
        self,
        tool: str,
        arguments: dict[str, Any],
        intent: dict[str, Any],
        *,
        conversation_id: str,
        client_turn_id: str,
        session_csrf_hash: str,
    ) -> dict[str, Any]:
        """Prepare an independently approved Coach remote-write request."""
        prepared = self.prepare_remote_write(
            tool,
            arguments,
            intent,
            conversation_id=conversation_id,
            client_turn_id=client_turn_id,
            session_csrf_hash=session_csrf_hash,
        )
        payload = prepared["payload"]
        targets = sorted(
            value
            for value in payload["intent"].get("authorization_scope", [])
            if isinstance(value, str)
        )
        return self.create(
            {
                "action_type": "remote_coach_write",
                "target_system": remote_write_target(tool, payload["intent"]),
                "object_ids": {"operation": tool, "targets": targets},
                "diff": remote_coach_write_diff(
                    tool,
                    arguments,
                    intent,
                    payload["arguments"].get("_approval_manifest"),
                    prepared["details"],
                ),
                "payload": payload,
            },
            session_csrf_hash,
        )


# Card rows of what a sync deletes at the provider; the receipt lists them too.
_INTERVALS_REMOVAL = "Wird bei Intervals.icu entfernt"
_GARMIN_REMOVAL = "Wird bei Garmin entfernt"


def _approved_remote_arguments(
    tool: str,
    arguments: dict[str, Any],
    intent: dict[str, Any],
    *,
    database_manager: DatabaseManager,
    today: date,
) -> dict[str, Any]:
    if tool == "start_intervals_plan_sync":
        return _approved_plan_sync_arguments(arguments, intent, database_manager, today)
    if tool == "push_strength_to_garmin":
        return _approved_garmin_arguments(arguments, intent, database_manager, today)
    if tool == "sync_competitions":
        with database_manager.reader() as db:
            return {**arguments, "_approval_manifest": competition_push_manifest(db)}
    if tool == "apply_adaptive_replan":
        return _adaptive_approval_arguments(arguments, intent, database_manager)
    return dict(arguments)


def _carried(
    intent: dict[str, Any], items: list[Any], budget: int, room: int
) -> list[Any]:
    """The leftovers a sync carries besides what it names, up to ``room``; a
    full MCP credential's sync the nearest ``budget`` of them, the rest waits
    for a sync in the app (#4424)."""
    if intent.get("mcp_full") is True:
        room = min(room, budget)
    return items[: max(room, 0)]


def _left_for_app(db: Any, tool: str, arguments: dict[str, Any], today: date) -> int:
    """The provider leftovers a full MCP sync does not carry (#4424)."""
    if tool == "start_intervals_plan_sync":
        known = {
            item.local_id for item in find_intervals_orphans(db, today, limit=None)[0]
        }
    elif tool == "push_strength_to_garmin":
        known = {item.local_id for item in find_orphans(db, today, limit=None)[0]}
    else:
        return 0
    carried = {
        str(entry.get("library_workout_id") or "")
        for entry in arguments.get("entries") or []
    }
    return len(known - carried)


def _tally(
    effects: list[str | None], deletions: int, ids: list[str]
) -> tuple[dict[str, int] | None, list[str]]:
    """The created, changed and deleted counts, and the ids of the deleted;
    None when an effect is outside the bounds (None) or the deletions pass
    ``deletions``."""
    deleted = [
        item for item, effect in zip(ids, effects, strict=True) if effect == "deleted"
    ]
    if None in effects or len(deleted) > deletions:
        return None, []
    counts = {kind: effects.count(kind) for kind in ("created", "changed", "deleted")}
    return counts, deleted


def _before(value: Any, today: date) -> bool:
    try:
        return date.fromisoformat(str(value or "")[:10]) < today
    except ValueError:
        return False


def _unit_effect(row: Any, today: date) -> str | None:
    """What an Intervals.icu plan sync does with one unit: a hidden unit's
    linked event is deleted, a unit Intervals.icu skips counts nothing ("");
    None for a unit that is missing, a live one past the export horizon or a
    hidden one before today, which the job would not touch (#4436)."""
    payload = parse_payload(row["payload"]) if row is not None else None
    if not isinstance(payload, dict):
        return None
    remote = payload.get("remote_event_id")
    linked = not isinstance(remote, bool) and bool(str(remote or "").strip())
    day = payload.get("date")
    hidden = row["tombstone"] or payload.get("local_deleted") or payload.get("archived")
    if hidden and _before(day, today):
        return None
    if hidden:
        return "deleted" if linked else ""
    if past_export_horizon(day, today):
        return None
    if skips_intervals(payload):
        return ""
    return "changed" if linked else "created"


def _plan_sync_counts(
    db: Any, entries: list[Any], today: date
) -> tuple[dict[str, int] | None, list[str]]:
    """An Intervals.icu plan sync's counts; only stored units go."""
    ids = [str(entry.get("library_workout_id") or "") for entry in entries]
    rows = {
        str(row["local_id"]): row
        for row in planning_store.planned_unit_rows_by_ids(db, ids)
    }
    effects = [_unit_effect(rows.get(local_id), today) for local_id in ids]
    return _tally(effects, MCP_MAX_DELETIONS, ids)


def _garmin_counts(
    db: Any, entries: list[Any], today: date
) -> tuple[dict[str, int] | None, list[str]]:
    """A Garmin send's counts; a send names a stored unit dated today or later
    (#4436), and a removal a workout this app sent (a linked unit)."""
    links = {
        str(row["link_id"])
        for row in planning_store.garmin_link_rows(
            db, ProviderId.GARMIN.value, RemoteEntityKind.PLANNED_UNIT.value
        )
    }
    ids = [str(entry.get("library_workout_id") or "") for entry in entries]
    units = {
        str(row["local_id"])
        for row in planning_store.planned_unit_rows_by_ids(db, ids)
        if not _before(day := (parse_payload(row["payload"]) or {}).get("date"), today)
        # Garmin takes the next 14 days only, over MCP too (#4456).
        and not beyond_garmin_horizon(day, today)
    }
    effects: list[str | None] = []
    for entry, local_id in zip(entries, ids, strict=True):
        if entry.get("remove") is True:
            effects.append("deleted" if local_id in links else None)
        elif local_id in units:
            effects.append("changed" if local_id in links else "created")
        else:
            effects.append(None)
    return _tally(effects, MCP_MAX_GARMIN_REMOVALS, ids)


def _competition_counts(
    db: Any, manifest: list[Any]
) -> tuple[dict[str, int] | None, list[str]]:
    """A competition sync's counts over the whole manifest; None while a
    competition is in conflict, which only the app resolves (#4432)."""
    if db.execute(
        "SELECT 1 FROM competitions WHERE sync_state='conflict' LIMIT 1"
    ).fetchone():
        return None, []
    effects: list[str | None] = []
    for item in manifest:
        if item.get("type") != "competition":
            effects.append("deleted")
            continue
        row = db.execute(
            "SELECT intervals_event_id FROM competitions WHERE id=?",
            (item.get("id"),),
        ).fetchone()
        if row is None:
            effects.append(None)
        else:
            effects.append("changed" if row["intervals_event_id"] else "created")
    ids = [str(item.get("id") or "") for item in manifest]
    return _tally(effects, MCP_MAX_DELETIONS, ids)


def _adaptive_approval_arguments(
    arguments: dict[str, Any], intent: dict[str, Any], database_manager: DatabaseManager
) -> dict[str, Any]:
    """Bind the illness sync to the stored preview, never to the model's arguments.

    Only the adjustment id is read from the model; it must name the latest stored
    preview, and every other argument is dropped, except a full MCP
    credential's ``approved`` (#4432). The pause that the athlete approves is
    taken from the stored preview as the manifest.
    """
    with database_manager.reader() as db:
        latest = PlanAdjustmentRepository().latest(db)
    try:
        stored = json.loads(latest["payload"]) if latest else {}
    except TypeError, ValueError:
        stored = {}
    pause = stored.get("illness_pause") if isinstance(stored, dict) else None
    if (
        not latest
        or latest["status"] != "preview"
        or str(latest["id"]) != str(arguments.get("adjustment_id") or "").strip()
    ):
        raise AppError(
            409, "Bitte zuerst die aktuelle adaptive Planungsvorschau erstellen."
        )
    if not isinstance(pause, dict) or pause.get("approved"):
        raise AppError(
            409,
            "Die adaptive Vorschau enthält keine Krankheitspause zum Synchronisieren.",
        )
    changes = stored.get("changes")
    approved = intent.get("mcp_full") is True and arguments.get("approved") is True
    return {
        "adjustment_id": str(latest["id"]),
        **({"approved": True} if approved else {}),
        "sync_illness_to_intervals": True,
        "_approval_manifest": {
            "adjustment_id": str(latest["id"]),
            "changes": len(changes) if isinstance(changes, list) else 0,
            "illness_pause": {
                key: pause.get(key) for key in ("start_date", "end_date")
            },
        },
    }


def _card_authorized_intent(
    tool: str,
    arguments: dict[str, Any],
    intent: dict[str, Any],
    database_manager: DatabaseManager,
) -> dict[str, Any]:
    """Authorize exactly the units an Intervals.icu plan-sync card lists.

    The athlete approves the card, which shows every listed unit. The model's
    unit tokens are not what the athlete sees, so for a selected sync, and for a
    Coach turn's sync that also carries leftovers (#2373), they are replaced by
    tokens for the card entries, each checked against local state. The tokens
    are stored with the hashed card payload and grant nothing else.
    """
    entries = arguments.get("entries")
    if (
        tool != "start_intervals_plan_sync"
        or arguments.get("repair") is True
        or (intent.get("request") or {}).get("sync_scope") not in _LEFTOVER_SCOPES
        or not isinstance(entries, list)
        or not entries
    ):
        return intent
    # The executor's own entry rules, so the card never lists what it rejects.
    identifiers = sorted(
        entry["library_workout_id"]
        for entry in planning_library.library_bulk_request_entries(
            entries, require_hash=True
        )
    )
    tokens: set[str] = set()
    with database_manager.reader() as db:
        for local_id in identifiers:
            if planning_store.planned_unit_row(db, local_id):
                tokens.add(f"planned_unit:{local_id}")
            if planning_store.library_row(db, local_id):
                tokens.add(f"library_workout:{local_id}")
    found = {token.partition(":")[2] for token in tokens}
    if found != set(identifiers):
        raise AppError(
            409,
            "Das ausgewählte Objekt ist nicht mehr verfügbar. Lies den aktuellen Stand erneut.",
            reason="request_object_missing",
        )
    # The card is the only authority over units: the model's own unit tokens go.
    scope = {
        str(value)
        for value in intent.get("authorization_scope", [])
        if value and not str(value).startswith(("planned_unit:", "library_workout:"))
    } | tokens
    return {**intent, "authorization_scope": sorted(scope)}


def _approved_plan_sync_arguments(
    arguments: dict[str, Any],
    intent: dict[str, Any],
    database_manager: DatabaseManager,
    today: date,
) -> dict[str, Any]:
    approved = dict(arguments)
    if approved.get("repair") is True:
        return approved
    # A turn whose units Intervals.icu all skipped still removes their leftovers.
    if approved.get("entries") or intent.get("_skipped_sync_entry_ids"):
        return _with_intervals_leftovers(approved, intent, database_manager, today)
    identifiers = [
        str(value)
        for key in ("_created_sync_entry_ids", "_changed_sync_entry_ids")
        for value in intent.get(key) or []
    ]
    all_pending = bool(
        intent.get("_sync_all_pending")
        or (intent.get("request") or {}).get("sync_scope") == "all_pending"
    )
    if not all_pending and not identifiers:
        return approved
    with database_manager.reader() as db:
        rows = planning_store.push_candidate_rows(
            db, None if all_pending else identifiers, _MAX_REMOTE_APPROVAL_DETAILS + 1
        )
    _check_approval_row_limit(rows)
    approved["entries"] = [
        {
            "library_workout_id": str(row["local_id"]),
            "expected_payload_hash": planned_units.plan_push_payload_hash(
                row["payload"]
            ),
        }
        for row in rows
        # A unit before the export horizon can never be pushed: not pending.
        if not (all_pending and past_export_horizon(_payload_date(row), today))
    ]
    return approved


def _payload_date(row: Any) -> str:
    return str((parse_payload(row["payload"]) or {}).get("date") or "")


# The Coach sync scopes that also remove the leftovers of hidden units.
_LEFTOVER_SCOPES = frozenset({"selected", "created", "changed"})


def _with_intervals_leftovers(
    approved: dict[str, Any],
    intent: dict[str, Any],
    database_manager: DatabaseManager,
    today: date,
) -> dict[str, Any]:
    """Add the Intervals.icu events of deleted or replaced units to a sync.

    The athlete cannot select a hidden unit, yet its event stays in the
    calendar and keeps reaching Garmin. The card lists these units as removals.
    A sync bound to the units of one Coach turn carries them too, so replacing a
    unit and sending the new one also removes the old event (#2373); the plan
    selection accepts no other extra unit.
    """
    if (intent.get("request") or {}).get("sync_scope") not in _LEFTOVER_SCOPES or (
        intent.get("_sync_all_pending")
    ):
        return approved
    given = approved.get("entries") or []
    entries = [entry for entry in given if isinstance(entry, dict)]
    chosen = {
        str(entry.get("library_workout_id") or entry.get("local_id") or "")
        for entry in entries
    }
    with database_manager.reader() as db:
        orphans, _total = find_intervals_orphans(db, today)
        # The deletions a full MCP sync has left after the hidden units it names.
        budget = MCP_MAX_DELETIONS - len(leftover_ids(db, chosen))
    extra = _carried(
        intent,
        [item for item in orphans if item.local_id not in chosen],
        budget,
        planning_library.LIBRARY_BULK_MAX_ENTRIES - len(given),
    )
    return {**approved, "entries": [*given, *sync_entries(extra)]}


def _remote_write_approval_details(
    tool: str,
    arguments: dict[str, Any],
    intent: dict[str, Any],
    database_manager: DatabaseManager,
    *,
    today: date,
) -> list[dict[str, str]]:
    if tool == "start_intervals_plan_sync":
        return _plan_sync_approval_details(arguments, intent, database_manager, today)
    if tool == "sync_competitions":
        return _competition_approval_details(arguments, database_manager)
    if tool == "push_strength_to_garmin":
        return _garmin_approval_details(arguments, database_manager, today)
    return []


def _approved_garmin_arguments(
    arguments: dict[str, Any],
    intent: dict[str, Any],
    database_manager: DatabaseManager,
    today: date,
) -> dict[str, Any]:
    """Bind each selected unit to its stored payload when the card is created.

    The model names only unit ids and the remove flag; the hash comes from the
    stored unit with the job's own formula, so an edit after the card was shown
    makes the push a conflict.
    """
    raw = arguments.get("entries")
    if not isinstance(raw, list) or not 1 <= len(raw) <= _MAX_GARMIN_ENTRIES:
        raise AppError(400, "Wähle 1 bis 28 Einheiten.", reason="invalid_job_request")
    selected = [
        (
            planning_library.workout_library_entry_id(item.get("local_id")),
            item.get("remove") is True,
        )
        for item in raw
        if isinstance(item, dict)
    ]
    if len(selected) != len(raw) or len({i for i, _ in selected}) != len(selected):
        raise AppError(400, "Eine Einheit darf nur einmal ausgewählt werden.")
    rows = _planned_rows([local_id for local_id, _ in selected], database_manager)
    payloads = {str(row["local_id"]): row["payload"] for row in rows}
    if len(payloads) != len(selected):
        raise AppError(
            409,
            "Die ausgewählte Einheit ist nicht mehr verfügbar.",
            reason="request_object_missing",
        )
    entries: list[dict[str, Any]] = [
        {"library_workout_id": local_id, "remove": True}
        if remove
        else {
            "library_workout_id": local_id,
            "expected_payload_hash": planned_units.plan_push_payload_hash(
                payloads[local_id]
            ),
        }
        for local_id, remove in selected
    ]
    # The explicit Garmin sync also removes the workouts it sent for units that
    # no longer exist; the card lists them.
    with database_manager.reader() as db:
        orphans, _total = find_orphans(db, today)
    chosen = {entry["library_workout_id"] for entry in entries}
    budget = MCP_MAX_GARMIN_REMOVALS - sum(remove for _local_id, remove in selected)
    extra = [item for item in orphans if item.local_id not in chosen]
    entries.extend(
        removal_entries(
            _carried(intent, extra, budget, _MAX_GARMIN_ENTRIES - len(entries))
        )
    )
    return {"entries": entries, "reason": str(arguments.get("reason") or "")[:200]}


def _planned_rows(
    identifiers: list[str], database_manager: DatabaseManager
) -> list[Any]:
    with database_manager.reader() as db:
        return planning_store.planned_unit_rows_by_ids(db, identifiers)


def _garmin_approval_details(
    arguments: dict[str, Any], database_manager: DatabaseManager, today: date
) -> list[dict[str, str]]:
    entries = arguments.get("entries") or []
    removals = {
        entry["library_workout_id"] for entry in entries if entry.get("remove") is True
    }
    with database_manager.reader() as db:
        orphans = {
            item.local_id: item for item in find_orphans(db, today, limit=None)[0]
        }
    listed = orphans.keys() & removals
    rows = _planned_rows(
        [
            entry["library_workout_id"]
            for entry in entries
            if entry["library_workout_id"] not in listed
        ],
        database_manager,
    )
    details = _plan_workout_details(rows)
    for detail in details:
        detail["sport"] = (
            "Von Garmin entfernen" if detail["id"] in removals else "An Garmin"
        )
    details.extend(
        {
            "name": item.name,
            "date": _approval_date(item.date),
            "sport": _GARMIN_REMOVAL,
            "id": item.local_id,
        }
        for local_id, item in orphans.items()
        if local_id in listed
    )
    return details


def _plan_sync_approval_details(
    arguments: dict[str, Any],
    intent: dict[str, Any],
    database_manager: DatabaseManager,
    today: date,
) -> list[dict[str, str]]:
    repair_period = intent.get("_repair_period")
    if arguments.get("repair") is True and isinstance(repair_period, dict):
        with database_manager.reader() as db:
            rows = planning_store.planned_unit_rows_in_period(
                db, repair_period.get("start"), repair_period.get("end")
            )[: _MAX_REMOTE_APPROVAL_DETAILS + 1]
        _check_approval_row_limit(rows)
        return _plan_workout_details(rows)
    entries = arguments.get("entries") or []
    identifiers: list[str] | None = [
        str(item.get("local_id") or item.get("library_workout_id") or "")
        for item in entries
        if isinstance(item, dict)
    ]
    if not identifiers and (
        intent.get("_sync_all_pending")
        or (intent.get("request") or {}).get("sync_scope") == "all_pending"
    ):
        identifiers = None
    elif not identifiers:
        identifiers = [
            str(value)
            for key in ("_created_sync_entry_ids", "_changed_sync_entry_ids")
            for value in intent.get(key) or []
        ]
        if not identifiers:
            return []
    with database_manager.reader() as db:
        rows = planning_store.push_candidate_rows(
            db, identifiers, _MAX_REMOTE_APPROVAL_DETAILS + 1
        )
    _check_approval_row_limit(rows)
    return _label_intervals_removals(
        _plan_workout_details(rows), database_manager, today
    )


def _label_intervals_removals(
    details: list[dict[str, str]], database_manager: DatabaseManager, today: date
) -> list[dict[str, str]]:
    """Mark the listed units whose Intervals.icu event this sync deletes."""
    with database_manager.reader() as db:
        removed = {
            item.local_id for item in find_intervals_orphans(db, today, limit=None)[0]
        }
    for detail in details:
        if detail["id"] in removed:
            detail["sport"] = _INTERVALS_REMOVAL
    return details


_REMOTE_COMPETITION_DELETE = "Remote-Wettkampfeintrag löschen"
_COMPETITION_MANIFEST_CHANGED = (
    "Der Wettkampfbestand hat sich vor der Freigabe geändert."
)


def _competition_approval_details(
    arguments: dict[str, Any], database_manager: DatabaseManager
) -> list[dict[str, str]]:
    manifest = arguments.get("_approval_manifest") or []
    with database_manager.reader() as db:
        return [
            detail for item in manifest if (detail := _competition_detail(db, item))
        ]


def _competition_detail(db: Any, item: dict[str, Any]) -> dict[str, str]:
    if item["type"] == "competition":
        row = db.execute(
            "SELECT * FROM competitions WHERE id=?", (item["id"],)
        ).fetchone()
        if not row:
            return {}
        _validate_manifest_row(row, item, _COMPETITION_MANIFEST_CHANGED)
        return {
            "name": str(row["name"] or "Wettkampf")[:120],
            "date": _approval_date(row["event_date"]),
            "sport": str(row["sport"] or "")[:40],
            "id": str(row["id"]),
        }
    row = db.execute(
        "SELECT * FROM competition_sync_tombstones WHERE id=?", (item["id"],)
    ).fetchone()
    if not row:
        raise AppError(409, _COMPETITION_MANIFEST_CHANGED)
    _validate_manifest_row(row, item, _COMPETITION_MANIFEST_CHANGED)
    label = CompetitionRepository.tombstone_label(db, str(row["id"]))
    if label:
        return {
            "name": label["name"][:120],
            "date": _approval_date(label["event_date"]),
            "sport": _INTERVALS_REMOVAL,
            "id": str(row["intervals_event_id"] or row["id"]),
        }
    return {
        "name": _REMOTE_COMPETITION_DELETE,
        "date": "Freigegebene L\u00f6schmarkierung",
        "id": str(row["intervals_event_id"] or row["id"]),
    }


def _validate_manifest_row(row: Any, item: dict[str, Any], message: str) -> None:
    digest = hashlib.sha256(
        json.dumps(
            dict(row), sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()
    if digest != item["sha256"]:
        raise AppError(409, message)


def _check_approval_row_limit(rows: list[Any]) -> None:
    if len(rows) > _MAX_REMOTE_APPROVAL_DETAILS:
        raise AppError(
            409, "Der Plan enthält zu viele Sync-Einheiten für eine Freigabe."
        )


def _plan_workout_details(rows: list[Any]) -> list[dict[str, str]]:
    details = []
    for row in rows:
        try:
            workout = json.loads(row["payload"] or "{}")
        except TypeError, ValueError:
            workout = {}
        if isinstance(workout, dict):
            details.append(
                {
                    "name": str(workout.get("name") or "Trainingseinheit")[:120],
                    "date": _approval_date(workout.get("date")),
                    "sport": intervals_record_type(workout)[:40],
                    "id": str(row["local_id"]),
                }
            )
    return details


# A card-free run never carries an explicit Garmin removal ("Von Garmin entfernen").
_REMOVAL_LABELS = frozenset({_INTERVALS_REMOVAL, _GARMIN_REMOVAL})


def remote_removal_lines(details: list[dict[str, str]]) -> list[str]:
    """The receipt lines for what a remote write deletes at the provider."""
    lines = []
    for detail in details:
        sport = detail.get("sport")
        if sport in _REMOVAL_LABELS:
            lines.append(f"{sport}: {detail.get('name')} {detail.get('date')}".strip())
        elif detail.get("name") == _REMOTE_COMPETITION_DELETE:
            lines.append(f"{_REMOTE_COMPETITION_DELETE} ({detail.get('id')})")
    return lines
