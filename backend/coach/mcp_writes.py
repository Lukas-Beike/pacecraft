"""Coach writes over MCP (#4389): the Coach's own path under the MCP authority.

An MCP call has no stored athlete message. The athlete's MCP credential stands
in for it, but only for ordinary local writes and the app's own body push
(#3403/#3559): the turn's write gate uses the MCP authority (no classifier, no
named sync, never ``athlete_started``), so deletes, archives, bulk and
whole-plan changes, other remote writes, approvals and the illness override
stay denied. Every other step is the Coach's: request
validation, preparation, replay, the plan guard, the transaction, the change
history and the receipt.

A full credential ("Schreibend", the only writing level since #4519; the
former "Vollzugriff" of #4402) also runs the planning bulk changes,
whole plans, preview approvals, bounded syncs and a normal refresh that
``write_gate.MCP_FULL_ALLOWED`` names, each reserved against a rolling 24-hour
cap before it runs or its job is queued, each bulk call with an undo snapshot
(``mcp_snapshots``), each but a refresh announced by an ``mcp_action`` push.
Its authority is read from the credential store under the write lock, with its
bound client; revoking it cancels the jobs its calls queued that have not
started. Over any MCP credential a check-in never ends or shortens an
illness the plan guard reads as reported, and a plan write never overrides an
illness block, unless a full credential names that decision with
``illness_action`` (#4432): the server derives the effect from the stored state
before and after the call and refuses, rolling it back, any other.

All MCP writes share one server-owned turn, a ``coach_commands`` row with the
``client_turn_id`` ``mcp:<uuid>``. It opens with a write and closes after
30 minutes without one or once its whole-turn undo ran. Inside it the Coach's
own limits hold (25 writes, 7 counted records, per-tool bulk thresholds);
daily budgets per domain hold across turns, sized for MCP as the only
coaching path (#4401): a normal day of meal logging and plan edits fits,
while bulk and remote writes stay closed or tightly capped.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, date, datetime, timedelta
from typing import Any

from backend import change_history
from backend.coach.adaptive_apply import MCP_ILLNESS_ACTION
from backend.coach.authorization import MCP_SOURCE_MESSAGE_ID, MCP_TURN_PREFIX
from backend.coach.change_receipts import change_summary
from backend.coach.mcp_snapshots import (
    MCP_STATE_KEY,
    RETENTION_SECONDS,
    SNAPSHOT_PREFIX,
    McpSnapshotStore,
    capture,
    changed_rows,
    removed_counts,
)
from backend.coach.service import command_receipt
from backend.coach.structured_tool_round import command_step
from backend.coach.tool_call_metadata import structured_tool_call_metadata
from backend.coach.tool_execution_service import CoachStructuredToolExecutionService
from backend.coach.tool_failures import CoachStructuredToolFailureService
from backend.coach.tool_preparation import CoachStructuredToolPreparationService
from backend.coach.tool_replay import CoachStructuredToolReplayService
from backend.coach.tool_specs import (
    APPROVAL_TOOLS,
    EXTERNAL_FOOD_LOOKUP_TOOLS,
    OPERATION_LABELS,
    PROFILE_MUTATING_TOOLS,
    PROVIDER_READ_JOB_TOOLS,
    READ_ONLY_TOOLS,
    TOOL_DOMAIN,
)
from backend.coach.turn_write_gate import (
    MCP_CAP_GUIDANCE,
    MCP_FULL_CAP_GUIDANCE,
    MCP_GUIDANCE,
    CoachTurnWriteGate,
    CoachWriteGateService,
)
from backend.coach.write_gate import (
    BULK,
    DELETE,
    MCP_FULL_ALLOWED,
    MCP_FULL_ILLNESS_ACTIONS,
    REFRESH,
    REMOTE,
    record_count,
)
from backend.db import coach_store
from backend.db.manager import DatabaseManager
from backend.db.repositories import KeyValueRepository
from backend.errors import AppError
from backend.planning.plan_guard_service import illness_confirmation
from backend.push.service import Notification, mcp_action, removed_label

_LOGGER = logging.getLogger("intervals_coach")
MCP_TURN_INTENT = "mcp_turn"
UNDO_TOOL = "undo_training_change"
TURN_IDLE_SECONDS = 30 * 60
# An identical call within this window is a client retry and is replayed; a
# later identical call (a second coffee) is a new entry (#4397 review).
REPLAY_SECONDS = 120
# Writes and counted records per UTC day and domain, across credentials
# (orchestrator decision 2026-11-30, #4401); another domain gets DEFAULT_BUDGET.
# The UTC day, not the athlete's: a timezone written over MCP never moves it
# (#4525). Profile: profile, thresholds (one write each) and zones.
DOMAIN_BUDGETS = {
    "nutrition": (60, 40),
    "checkin": (20, 20),
    "planning": (20, 15),
    "body": (10, 10),
    "profile": (10, 10),
    "competition": (5, 5),
    # Previews and applies of an own undo (#4597): roomy, so a wrong write
    # never locks its own correction out; each undoes only an own change.
    "undo": (20, 20),
}
DEFAULT_BUDGET = (10, 10)
# A full credential's operations per rolling 24 hours, across credentials
# (#4402): counted when reserved, before the call runs, and never refunded.
# A job retry the sync worker makes is no new call and counts nothing.
FULL_CAPS = {"bulk": 3, "approval": 3, REMOTE: 4, REFRESH: 4, "illness": 3}
# A full credential's named illness decision (#4432).
ILLNESS_ACTION = "illness_action"
_ILLNESS_LABELS = {
    "override": "Krankheitssperre übergangen",
    "end": "Krankheit beendet",
    "shorten": "Krankheit verkürzt",
    "end_pause": "Krankheitspause beendet",
    "approve_return": "Rückkehr nach Krankheit freigegeben",
}
_SYNCED_PAUSE_NOTE = (
    "Die Krankheitspause steht schon in Intervals.icu; dort bleibt sie, bis sie "
    "in der Pacecraft-App angepasst wird."
)
CAP_WINDOW_SECONDS = 24 * 3600
_STATE_KEY = MCP_STATE_KEY
_RATE_LIMITS = {"food": (30, 3600)}
_RATE_KINDS = dict.fromkeys(EXTERNAL_FOOD_LOOKUP_TOOLS, "food")
# A body push is undone on Garmin by the pending retry, which covers 30 days:
# over MCP only those days, so every push stays undoable (#4397 review).
BODY_TOOLS = frozenset({"save_body_entry", "save_skinfolds"})
BODY_DAYS = 30
_REPLAYED_NOTICE = (
    "This identical call already ran earlier in this MCP turn; nothing new was "
    "saved. Report the change once."
)
_FULL = "full"
# The jobs full calls queued, kept for a revoke to cancel those not yet run.
_JOBS_KEPT = 50
# A queued job over MCP: its status and counts, no payload or provider text.
_JOB_TOOL = "get_sync_job"
_JOB_FIELDS = ("id", "provider", "type", "status", "progress")
# The older undoable turns the MCP card lists besides the newest (#4432).
KEPT_TURNS_LISTED = 50


class McpWriteLimits:
    """Process-wide: one gated MCP write at a time, its authority read from the
    credential store under the lock, the hourly call counts, the illness the
    plan guard reads (until when, and the approved pause it comes from), the
    ``mcp_action`` push and the cancel of queued jobs."""

    def __init__(
        self,
        authority_of: Callable[[str, str | None], str | None],
        *,
        illness: Callable[[], dict[str, Any]],
        notify: Callable[[Notification], Any],
        cancel_queued: Callable[[list[str]], tuple[int, list[str]]] = (
            lambda _jobs: (0, [])
        ),
    ) -> None:
        self.lock = threading.Lock()
        self.authority_of = authority_of
        self.illness = illness
        self.notify = notify
        # The sync queue's cancel of jobs that have not started (#4402).
        self.cancel_queued = cancel_queued
        self.calls: dict[str, list[float]] = {}


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat(timespec="seconds")


def _denied(reason: str, message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "not_performed",
        "reason": "write_not_authorized",
        "gate_reason": reason,
        "message": message,
    }


def _flags(full: bool, kind: str | None, removing: bool = False) -> dict[str, bool]:
    """The marks a full credential's step keeps: the turn's full access, a
    bulk call whose records count against the tool's own limits, and a bulk
    or removing call that keeps an undo snapshot in a turn of its own."""
    if not full:
        return {}
    marks = {"mcp_full": True}
    if kind == "bulk":
        marks["mcp_bulk"] = True
    if kind == "bulk" or removing:
        marks["mcp_snapshot"] = True
    return marks


def _counted(step: dict[str, Any], name: str) -> dict[str, Any]:
    """The step with the records a resumed MCP turn counts for it: none for an
    undo (#4597)."""
    return {**step, "record_count": 0} if name == UNDO_TOOL else step


def _in_one_transaction(name: str, action: dict[str, Any]) -> bool:
    """Whether a call and its receipt commit in one transaction. A refresh or
    a food lookup calls out in its own; an approval that writes its illness
    pause to Intervals.icu commits the local apply first and calls out after,
    holding no writer, its receipt kept in a transaction of its own (#4432)."""
    remote = (action.get("request") or {}).get("remote_write") is True
    return name not in EXTERNAL_FOOD_LOOKUP_TOOLS | PROVIDER_READ_JOB_TOOLS and not (
        remote and name in APPROVAL_TOOLS
    )


def _stepped(name: str, full: bool) -> bool:
    """Whether a call keeps a step on the MCP turn: every gated tool, and a
    full credential's refresh (#4402)."""
    return name in TOOL_DOMAIN or (full and name in MCP_FULL_ALLOWED)


def _full_kind(name: str, impact: frozenset[str], remote: bool) -> str | None:
    """The capped kind of a full credential's call: a refresh, a remote sync
    (an approval whose illness pause it syncs too, #4432), bulk, approval or
    none."""
    allowed = MCP_FULL_ALLOWED.get(name, frozenset())
    if REFRESH in allowed:
        return REFRESH
    if remote and REMOTE in allowed:
        return REMOTE
    if BULK in impact:
        return "bulk"
    return "approval" if name in APPROVAL_TOOLS else None


def _spend(
    domains: dict[str, dict[str, int]], metadata: dict[str, Any], *, records: bool
) -> None:
    """Spend one write, and with ``records`` its records, from the day's budget
    of the tool's domain; a refresh has none, its cap counts it (#4402)."""
    domain = TOOL_DOMAIN.get(metadata["name"])
    if domain is None:
        return
    used = domains.setdefault(domain, {"writes": 0, "records": 0})
    used["writes"] += 1
    if records:
        used["records"] += record_count(metadata["name"], metadata["arguments"])


def _jobs(state: dict[str, Any]) -> list[dict[str, Any]]:
    """The jobs full calls queued, for a revoke to cancel (#4402)."""
    return [job for job in state.get("full_jobs") or [] if isinstance(job, dict)]


def _short_day(value: Any) -> str:
    try:
        return date.fromisoformat(str(value)[:10]).strftime("%d.%m.")
    except ValueError:
        return "?"


def _illness_label(info: dict[str, Any]) -> str:
    """A full credential's illness decision with its dates (#4432)."""
    days = "–".join(_short_day(day) for day in info.get("dates") or [] if day)
    label = f"{_ILLNESS_LABELS[info['action']]} ({days})"
    if info["action"] == "shorten":
        label += f", jetzt bis {_short_day(info.get('until'))}"
    return label


def _cap_kinds(kind: str | None, name: str, illness: bool) -> list[str]:
    """The rolling caps a full call spends: its kind; an approval that syncs
    its illness pause both, a named illness decision the shared illness cap
    too (#4432)."""
    kinds = [kind] if kind is not None else []
    if kind == REMOTE and name in APPROVAL_TOOLS:
        kinds.append("approval")
    if illness:
        kinds.append("illness")
    return kinds


def _covers(pause: Any, day: str) -> bool:
    window = pause if isinstance(pause, dict) else {}
    return bool(window) and str(window.get("start_date") or "") <= day <= str(
        window.get("end_date") or ""
    )


def _checkin_effect(before: Any, after: Any, day: str) -> str | None:
    """What a check-in did to the illness the plan guard reads (#4432): None
    when it reported, extended or left it; else ``end`` when it is reported no
    longer than the check-in day, ``shorten`` when it still is, until earlier."""
    if before is None or (after is not None and after >= before):
        return None
    return "end" if after is None or after <= day else "shorten"


def _illness_sync_label(result: dict[str, Any]) -> str:
    """An approval whose illness pause a full credential synced, with its
    dates and whether Intervals.icu took it (#4432)."""
    pause = result.get("illness_pause") or {}
    days = [_short_day(pause.get(key)) for key in ("start_date", "end_date")]
    synced = (result.get("intervals_sync") or {}).get("status") == "ok"
    return f"Vorschlag übernommen, Krankheitspause {days[0]}–{days[1]} " + (
        "zu Intervals.icu synchronisiert" if synced else "nicht synchronisiert"
    )


def _snapshot_diff(
    before: dict[str, Any] | None, after: dict[str, Any]
) -> tuple[dict[str, Any] | None, dict[str, int]]:
    """A snapshotted call's changed rows and removed records by kind."""
    if not before:
        return None, {}
    return changed_rows(before, after), removed_counts(before, after)


def _with_receipt(
    result: dict[str, Any], turn_id: str | None, summary: dict[str, Any]
) -> dict[str, Any]:
    """A call's result with its MCP receipt."""
    illness = result.get(MCP_ILLNESS_ACTION) or {}
    receipt = {
        "mcp_turn_id": turn_id,
        "labels": summary.get("labels", []),
        "undoable": bool(summary.get("undoable")),
    }
    if illness.get("synced"):
        # An affected pause already at Intervals.icu stays there (#4432).
        receipt["illness_note"] = _SYNCED_PAUSE_NOTE
    return result | {"receipt": receipt}


def _action_label(kind: str, name: str, result: dict[str, Any]) -> str:
    """What an mcp_action push names for a full credential's sync, approval
    or bulk call, with its counts."""
    if kind == REMOTE and name in APPROVAL_TOOLS:
        return _illness_sync_label(result)
    if kind == REMOTE:
        counts = result.get("sync_counts") or {}
        # What a full sync leaves to the app is named too (#4424).
        left = counts.get("left_for_app") or 0
        # The deletions MCP deletes caused, and in how many MCP turns (#4438).
        turns = len(counts.get("mcp_turns") or [])
        caused = counts.get("mcp_deleted") or 0
        return (
            f"{_SYNC_LABELS.get(name, name)} ({counts.get('created', 0)} neu, "
            f"{counts.get('changed', 0)} geändert, "
            f"{counts.get('deleted', 0)} gelöscht"
            + (f", davon {caused} aus {turns} MCP-Löschung(en)" if caused else "")
            + (f", {left} für die App)" if left else ")")
        )
    if kind == "approval":
        return "Vorschlag übernommen"
    removed = result.get("removed")
    label = OPERATION_LABELS.get(name, name)
    return f"{label} ({removed_label(removed)})" if removed else label


# What an mcp_action push names for a full credential's sync (#4402).
_SYNC_LABELS = {
    "start_intervals_plan_sync": "Plan zu Intervals.icu synchronisiert",
    "sync_competitions": "Wettkämpfe zu Intervals.icu synchronisiert",
    "push_strength_to_garmin": "Einheiten an Garmin gesendet",
}


class McpWriteService:
    """Run one MCP tool call that is not a plain read through the Coach's path."""

    def __init__(
        self,
        database_manager: Callable[[], DatabaseManager],
        key_values: KeyValueRepository,
        dialogue_tools: Callable[[], list[dict[str, Any]]],
        preparation: CoachStructuredToolPreparationService,
        replay: CoachStructuredToolReplayService,
        execution: CoachStructuredToolExecutionService,
        failure: CoachStructuredToolFailureService,
        write_gate: CoachWriteGateService,
        profile_mutation_coordinator: Any,
        local_day: Callable[[], str],
        limits: McpWriteLimits,
        *,
        now: Callable[[], float] = time.time,
        new_id: Callable[[], str] = lambda: uuid.uuid4().hex,
    ) -> None:
        self._database_manager = database_manager
        self._key_values = key_values
        self._dialogue_tools = dialogue_tools
        self._preparation = preparation
        self._replay = replay
        self._execution = execution
        self._failure = failure
        self._write_gate = write_gate
        self._profile_mutation_coordinator = profile_mutation_coordinator
        self._local_day = local_day
        self._now = now
        self._new_id = new_id
        self._limits = limits
        self._snapshots = McpSnapshotStore(key_values)
        # Pushes wait until the write lock is released (#4402).
        self._pushes: list[Notification] = []

    # -- state -------------------------------------------------------------

    def _state(self, db: Any) -> dict[str, Any]:
        try:
            state = json.loads(self._key_values.get(db, _STATE_KEY) or "{}")
        except ValueError:
            state = {}
        return state if isinstance(state, dict) else {}

    def _open_turn(
        self, db: Any, state: dict[str, Any]
    ) -> tuple[str | None, list[Any]]:
        """The open turn's id and receipts, or (None, []) when none is open.

        A full credential's bulk call closes its own turn (#4402).
        """
        turn_id = state.get("turn_id")
        last = float(state.get("last_write_at") or 0)
        if (
            not isinstance(turn_id, str)
            or state.get("turn_closed") is True
            or self._now() - last >= TURN_IDLE_SECONDS
        ):
            return None, []
        row = coach_store.command_row(db, turn_id, "status, receipt")
        if row is None:
            return None, []
        receipt = command_receipt(row["receipt"])
        if (receipt.get("change_summary") or {}).get("undone_at"):
            return None, []
        return turn_id, list(receipt.get("command_receipts") or [])

    def _closed_bulk_steps(self, db: Any, state: dict[str, Any]) -> list[Any]:
        """The steps of a bulk call's own turn, closed right after it, for the
        replay of a client retry only; the next write still opens a new turn."""
        turn_id = state.get("turn_id")
        last = float(state.get("last_write_at") or 0)
        if (
            state.get("turn_closed") is not True
            or not isinstance(turn_id, str)
            or self._now() - last >= REPLAY_SECONDS
        ):
            return []
        row = coach_store.command_row(db, turn_id, "receipt")
        if row is None:
            return []
        receipt = command_receipt(row["receipt"])
        if (receipt.get("change_summary") or {}).get("undone_at"):
            return []
        return list(receipt.get("command_receipts") or [])

    def _recent_day(self, value: Any) -> bool:
        """Whether ``value`` is one of the last ``BODY_DAYS`` days up to today."""
        today = date.fromisoformat(self._local_day())
        try:
            day = date.fromisoformat(str(value))
        except ValueError:
            return False
        return today - timedelta(days=BODY_DAYS - 1) <= day <= today

    def _budget_day(self) -> str:
        """The UTC day the domain budgets count, which no client moves (#4525)."""
        return _iso(self._now())[:10]

    def _daily(self, state: dict[str, Any]) -> dict[str, dict[str, int]]:
        """Today's writes and records per domain; another day starts at zero."""
        daily = state.get("daily") or {}
        domains = daily.get("domains")
        if daily.get("day") != self._budget_day() or not isinstance(domains, dict):
            return {}
        return {
            str(domain): {
                "writes": int(used.get("writes") or 0),
                "records": int(used.get("records") or 0),
            }
            for domain, used in domains.items()
            if isinstance(used, dict)
        }

    def _caps(self, state: dict[str, Any]) -> dict[str, list[float]]:
        """All full credentials' reservations of the last 24 hours, per kind."""
        stored = state.get("full_caps")
        stored = stored if isinstance(stored, dict) else {}
        since = self._now() - CAP_WINDOW_SECONDS
        return {
            kind: [
                float(stamp)
                for stamp in stored.get(kind) or []
                if isinstance(stamp, (int, float)) and float(stamp) > since
            ]
            for kind in FULL_CAPS
        }

    # -- limits ------------------------------------------------------------

    def _rate_limited(self, name: str) -> bool:
        kind = _RATE_KINDS.get(name)
        if kind is None:
            return False
        limit, window = _RATE_LIMITS[kind]
        now = self._now()
        calls = self._limits.calls
        recent = [stamp for stamp in calls.get(kind, []) if now - stamp < window]
        if len(recent) >= limit:
            calls[kind] = recent
            return True
        calls[kind] = [*recent, now]
        return False

    def _reserve(self, *kinds: str) -> bool:
        """Reserve one capped operation of each kind, committed before the call
        runs; False, reserving none, when a rolling cap is spent. A reservation
        is never refunded: a call that fails still counts, the safer side."""
        with self._database_manager().unit_of_work() as db:
            state = self._state(db)
            caps = self._caps(state)
            if any(len(caps[kind]) >= FULL_CAPS[kind] for kind in kinds):
                return False
            for kind in kinds:
                caps[kind].append(self._now())
            self._key_values.set(
                db, _STATE_KEY, json.dumps({**state, "full_caps": caps})
            )
        return True

    def _push(self, event: str, body: str) -> None:
        """Queue the informational push; it is sent after the write lock."""
        self._pushes.append(mcp_action(event, body))

    def _deliver(self) -> None:
        """Send the queued pushes; a failed delivery never fails the call."""
        pushes, self._pushes = self._pushes, []
        for notification in pushes:
            try:
                self._limits.notify(notification)
            except Exception:  # noqa: BLE001 - informational only
                _LOGGER.warning(
                    "MCP push failed", extra={"event": "mcp_push_failed", "context": {}}
                )

    # -- the call ----------------------------------------------------------

    def call(
        self,
        credential_id: str,
        peer: str | None,
        name: str,
        arguments: dict[str, Any],
        label: str = "",
    ) -> dict[str, Any]:
        """Run one offered non-read tool; denials return a not-performed result.

        The authority is decided under the write lock from the credential
        store alone: its current scope and, for a full credential, its bound
        client against ``peer`` (#4402). ``label`` names the credential in the
        turn's receipt (#4533).
        """
        with self._limits.lock:
            limited = self._rate_limited(name)
        if limited:
            raise AppError(
                429, "Zu viele Aufrufe dieses Werkzeugs.", reason="rate_limited"
            )
        if name == _JOB_TOOL:
            return self._sync_job(credential_id, arguments)
        if name in READ_ONLY_TOOLS:
            # A food lookup writes nothing: no lock around its network call.
            return self._call(credential_id, False, name, arguments)
        with self._limits.lock:
            # Revoked, expired or another peer since the request was admitted.
            authority = self._limits.authority_of(credential_id, peer)
            if authority is None:
                raise AppError(401, "Anmeldung erforderlich.", reason="mcp_credential")
            result = self._call(
                credential_id, authority == _FULL, name, arguments, label
            )
        self._deliver()
        return result

    def _sync_job(
        self, credential_id: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """A job an MCP call queued (kept for a revoke, or a step of the open
        turn): its status and counts only, never its payload or provider text."""
        with self._database_manager().reader() as db:
            state = self._state(db)
            _turn_id, receipts = self._open_turn(db, state)
        known = {str(job.get("job")) for job in _jobs(state)} | {
            str(job) for step in receipts for job in step.get("sync_job_ids") or []
        }
        if str(arguments.get("job_id") or "") not in known:
            return _denied("sync_job_unknown", MCP_GUIDANCE)
        result = self._call(credential_id, False, _JOB_TOOL, arguments)
        job = result.get("job")
        if not isinstance(job, dict):
            return result
        return {
            "ok": True,
            "job": {key: job.get(key) for key in _JOB_FIELDS},
        }

    def _request(
        self, name: str, full: bool, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """The Coach's request envelope; the server sets provenance and the sync
        fields, except for a full credential's sync, whose fields the Coach's
        request validation checks as in the app (#4402)."""
        given = arguments.get("_request")
        given = given if isinstance(given, dict) else {}
        remote = full and REMOTE in MCP_FULL_ALLOWED.get(name, frozenset())
        return {
            "source_message_ids": [MCP_SOURCE_MESSAGE_ID],
            "target": given.get("target", "local"),
            "summary": given.get("summary", ""),
            "scope": given.get("scope", []),
            # Constraints would persist as plan constraints: none over MCP.
            "constraints": [],
            "period": given.get("period"),
            # No remote write over MCP but a full credential's sync (#4402).
            "remote_write": given.get("remote_write", False) if remote else False,
            "sync_scope": given.get("sync_scope") if remote else None,
        }

    def _call(
        self,
        credential_id: str,
        full: bool,
        name: str,
        arguments: dict[str, Any],
        label: str = "",
    ) -> dict[str, Any]:
        with self._database_manager().reader() as db:
            state = self._state(db)
            turn_id, receipts = self._open_turn(db, state)
            closed = self._closed_bulk_steps(db, state)
        gated = _stepped(name, full)
        if name in BODY_TOOLS and not self._recent_day(arguments.get("date")):
            return _denied(
                "body_date_outside_window",
                f"Körperwerte über MCP nur für die letzten {BODY_DAYS} Tage bis "
                "heute; ältere Tage in der Pacecraft-App eintragen.",
            )
        # A full credential's named illness decision stays with the server; the
        # tool never sees it (#4432).
        illness_action = arguments.get(ILLNESS_ACTION)
        arguments = {k: v for k, v in arguments.items() if k != ILLNESS_ACTION}
        if illness_action is not None and (
            not full
            or not isinstance(illness_action, str)
            or illness_action not in MCP_FULL_ILLNESS_ACTIONS.get(name, ())
        ):
            return _denied("illness_action_mismatch", MCP_GUIDANCE)
        # Every non-read Coach tool carries the request envelope (refreshes too).
        if name not in READ_ONLY_TOOLS:
            arguments = {**arguments, "_request": self._request(name, full, arguments)}
        item = {
            "name": name,
            "call_id": "mcp-" + self._new_id(),
            "arguments": json.dumps(arguments),
        }
        metadata = structured_tool_call_metadata(item, self._dialogue_tools(), receipts)
        now = self._now()
        # Only this credential's own steps replay: another client's identical
        # call runs as its own (#4533).
        recent = [
            step
            for step in [*closed, *receipts]
            if now - float(step.get("at") or 0) < REPLAY_SECONDS
            and step.get("credential") == credential_id
        ]
        cached = self._replayed(name, arguments, metadata, recent)
        if cached:
            return cached["result"] | {"replayed": True, "notice": _REPLAYED_NOTICE}
        context = {
            "messages": [{"id": MCP_SOURCE_MESSAGE_ID, "role": "user", "content": ""}],
            "current_user_message_id": MCP_SOURCE_MESSAGE_ID,
        }
        action: dict[str, Any] = {"operation": name}
        flags = _flags(full, None)
        kind: str | None = None
        try:
            action = self._preparation.prepare(
                metadata,
                receipts,
                question="",
                cancelled=False,
                context=context,
                allow_mutations=True,
            )
            gate = self._write_gate.open_mcp_turn(receipts, full=full)
            gate_arguments = {
                **metadata["arguments"],
                "_request": action.get("request"),
            }
            # Read by the adaptive apply's MCP approval rule and the sync
            # bounds (#4402), and its named illness decision (#4432).
            action["mcp_full"] = full
            action[MCP_ILLNESS_ACTION] = illness_action
            # A named delete or archive runs in a turn of its own, with no
            # daily cap; its impact is judged there (#4432).
            removing = full and DELETE in gate.impact(name, gate_arguments)
            if removing:
                turn_id, receipts = None, []
                gate = self._write_gate.open_mcp_turn([], full=full)
            kind, denial = self._admit(name, full, gate, gate_arguments, action, state)
            if denial is not None:
                return denial
            flags = _flags(full, kind, removing)
            turn_id, receipts = self._turn_for(kind, flags, (turn_id, receipts))
            result = self._execute(
                (credential_id, label),
                metadata,
                action,
                context,
                (turn_id, receipts),
                flags,
            )
            gate.settle(result)
        except (AppError, ValueError, TypeError, KeyError) as exc:
            # The Coach's own failure result (with plan findings); a failed
            # write keeps its step on the turn, as in a Coach turn.
            steps = list(receipts)
            result = self._failure.project(
                exc,
                name=name,
                call_id=metadata["call_id"],
                effect_key=metadata["effect_key"],
                step_key=metadata["step_key"],
                repair_key=metadata["repair_key"],
                scope_repair_key=metadata["scope_repair_key"],
                request_binding_key=metadata["request_binding_key"],
                plan_effect_key=metadata["plan_effect_key"],
                action=action,
                command_receipts=steps,
            )
            if gated:
                with self._database_manager().unit_of_work() as db:
                    self._record(
                        db,
                        turn_id,
                        steps,
                        result,
                        metadata,
                        (credential_id, label),
                        flags=flags,
                    )
            return result
        self._announce(kind, name, metadata["call_id"], result)
        return result

    def _replayed(
        self,
        name: str,
        arguments: dict[str, Any],
        metadata: dict[str, Any],
        recent: list[Any],
    ) -> dict[str, Any] | None:
        """The stored result of an identical earlier call; an undo preview is
        read again, as its digest must follow the state (#4597)."""
        if name == UNDO_TOOL and arguments.get("apply") is not True:
            return None
        return self._replay.lookup(metadata, recent)

    def _turn_for(
        self,
        kind: str | None,
        flags: dict[str, bool],
        turn: tuple[str | None, list[Any]],
    ) -> tuple[str | None, list[Any]]:
        """The MCP turn a call runs in: a snapshotted call its own, so its
        snapshot stays the turn's whole undo whatever is written next; a sync
        the turn it opens, a new one after such a call closed its own."""
        if flags.get("mcp_snapshot"):
            return None, []
        if kind == REMOTE and turn[0] is None:
            return MCP_TURN_PREFIX + self._new_id(), turn[1]
        return turn

    def _announce(
        self, kind: str | None, name: str, call_id: str, result: dict[str, Any]
    ) -> None:
        """The mcp_action push of a full credential's bulk call, approval or sync
        with its counts, and of its illness decision; a refresh has none."""
        if result.get("ok") is False:
            return
        illness = result.get(MCP_ILLNESS_ACTION)
        if isinstance(illness, dict):
            self._push(f"illness:{call_id}", f"Über MCP: {_illness_label(illness)}")
        removed = result.get("removed")
        if isinstance(removed, dict) and removed and kind != "bulk":
            # A delete or archive names its counts (#4432).
            self._push(f"removed:{call_id}", f"Über MCP: {removed_label(removed)}")
            return
        if kind in (None, REFRESH):
            return
        self._push(
            f"{kind}:{call_id}", f"Über MCP: {_action_label(kind, name, result)}"
        )

    def _admit(
        self,
        name: str,
        full: bool,
        gate: CoachTurnWriteGate,
        arguments: dict[str, Any],
        action: dict[str, Any],
        state: dict[str, Any],
    ) -> tuple[str | None, dict[str, Any] | None]:
        """The call's capped kind and its denial: the day's domain budget, the
        turn's write gate, then a full credential's rolling cap (#4402)."""
        request = arguments.get("_request")
        remote = isinstance(request, dict) and request.get("remote_write") is True
        kind = _full_kind(name, gate.impact(name, arguments), remote) if full else None
        domain = TOOL_DOMAIN.get(name)
        if domain is not None:
            used = self._daily(state).get(domain, {})
            write_budget, record_budget = DOMAIN_BUDGETS.get(domain, DEFAULT_BUDGET)
            if used.get("writes", 0) >= write_budget:
                return kind, _denied("cap_exceeded", MCP_CAP_GUIDANCE)
            # A bulk call's records count against the tool's own limits (#4402).
            added = 0 if kind == "bulk" else record_count(name, arguments)
            if used.get("records", 0) + added > record_budget:
                return kind, _denied("impact_not_confirmed", MCP_GUIDANCE)
        denial = gate.denial(name, arguments)
        if denial is not None:
            return kind, denial
        if kind == REMOTE:
            # The bounds before the cap: a refused sync spends no slot (#4402).
            self._execution.check_mcp_sync(name, arguments, action)
        if full and name in APPROVAL_TOOLS:
            # So does a refused illness decision of a replan apply (#4432).
            self._execution.check_mcp_illness(arguments, action)
        kinds = _cap_kinds(kind, name, bool(action.get(MCP_ILLNESS_ACTION)))
        if kinds and not self._reserve(*kinds):
            self._push(
                f"cap:{'+'.join(kinds)}:{_iso(self._now())[:13]}",
                "Über MCP: Limit erreicht",
            )
            return kind, _denied("cap_exceeded", MCP_FULL_CAP_GUIDANCE)
        return kind, None

    def _execute(
        self,
        credential: tuple[str, str],
        metadata: dict[str, Any],
        action: dict[str, Any],
        context: dict[str, Any],
        turn: tuple[str | None, list[Any]],
        flags: dict[str, bool],
    ) -> dict[str, Any]:
        name = metadata["name"]
        turn_id, receipts = turn
        credential_id = credential[0]
        recorder: AbstractContextManager[list[dict[str, str]]] = (
            change_history.collect_changes(MCP_TURN_PREFIX + credential_id)
            if name in TOOL_DOMAIN
            else nullcontext([])
        )
        local = _in_one_transaction(name, action)
        # The jobs a call queues, kept for a revoke to cancel (#4402).
        jobs: list[str] = []
        transaction: AbstractContextManager[Any] = (
            self._database_manager().unit_of_work() if local else nullcontext()
        )
        named = action.get(MCP_ILLNESS_ACTION)
        asked: list[bool] = []

        def confirm() -> bool:
            # Asked only when this write overrides a reported illness; only an
            # override named for this call says yes (#4432).
            asked.append(True)
            return named == "override"

        with (
            self._profile_mutation_coordinator
            if name in PROFILE_MUTATING_TOOLS
            else nullcontext(),
            transaction as db,
            recorder as changes,
            # No athlete message, no classifier: an illness finding is never
            # overridden over MCP, whatever accept_plan_findings says, but by a
            # full credential's named override (#4432).
            illness_confirmation(confirm),
        ):
            # The rows a bulk or removing call may change, for its undo.
            before = (
                capture(db, name, metadata["arguments"])
                if flags.get("mcp_snapshot")
                else None
            )
            reading = (
                self._limits.illness()
                if named or name in {"save_checkin", UNDO_TOOL}
                else {}
            )
            result = self._execution.execute(
                metadata,
                action=action,
                context=context,
                # A staged plan belongs to this credential's MCP conversation:
                # only the same credential commits it (#4402).
                conversation_id=MCP_TURN_PREFIX + credential_id,
                client_turn_id=turn_id or "",
                session_csrf_hash=MCP_TURN_PREFIX + credential_id,
                sync_job_ids=jobs,
                cancel_event=None,
            )
            effect = self._illness_effect(
                name, named, reading, bool(asked), metadata["arguments"]
            )
            if effect is not None:
                result = {**result, MCP_ILLNESS_ACTION: effect}
            if not _stepped(name, bool(flags)):
                return result
            # The receipt and the budgets commit with the write, or neither does;
            # a tool that commits on its own (a food lookup inside) gets its own.
            step = command_step(metadata, action, result, changes)
            steps = [*receipts, {**step, "sync_job_ids": jobs}]
            rows, removed = _snapshot_diff(
                before, capture(db, name, metadata["arguments"]) if before else {}
            )
            # Counted from the rows before and after, in its transaction.
            result = {**result, "removed": removed} if removed else result
            with (
                nullcontext(db)
                if db is not None
                else self._database_manager().unit_of_work()
            ) as record_db:
                turn_id, summary = self._record(
                    record_db,
                    turn_id,
                    steps,
                    result,
                    metadata,
                    credential,
                    rows,
                    flags,
                )
        return _with_receipt(result, turn_id, summary or {})

    def _illness_effect(
        self,
        name: str,
        named: Any,
        reading: dict[str, Any],
        asked: bool,
        arguments: dict[str, Any],
    ) -> dict[str, Any] | None:
        """The call's illness decision, derived from the stored state before
        and after it in its transaction; any decision its ``illness_action``
        does not name raises, rolling the call back (#4402, #4432)."""
        today = self._local_day()
        if name == "save_checkin":
            return self._checkin_decision(named, reading, arguments, today)
        if name == UNDO_TOOL:
            # Undoing a check-in must not end a reported illness (#4597).
            after = self._limits.illness().get("until")
            if _checkin_effect(reading.get("until"), after, today) is not None:
                raise AppError(409, MCP_GUIDANCE, reason="illness_clear_denied")
            return None
        if named == "override":
            if not asked:
                # No blocking illness finding: nothing to override.
                raise AppError(409, MCP_GUIDANCE, reason="illness_action_mismatch")
            return {"action": "override", "dates": [today, reading.get("until")]}
        return None

    def _checkin_decision(
        self, named: Any, reading: dict[str, Any], arguments: dict[str, Any], today: str
    ) -> dict[str, Any] | None:
        """A check-in's illness decision: the end it moves (#4432)."""
        payload = arguments.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        day = str(payload.get("checkin_date") or today)[:10]
        after = self._limits.illness()
        effect = _checkin_effect(reading.get("until"), after.get("until"), day)
        if effect is not None and named is None:
            # Over MCP a check-in may set or extend an illness, never end or
            # shorten one the plan guard reads as reported (#4402).
            raise AppError(409, MCP_GUIDANCE, reason="illness_clear_denied")
        if effect != named:
            raise AppError(409, MCP_GUIDANCE, reason="illness_action_mismatch")
        if effect is None:
            return None
        return {
            "action": effect,
            "dates": [today, reading.get("until")],
            "until": after.get("until"),
            "synced": bool(reading.get("synced"))
            and _covers(reading.get("pause"), today),
        }

    def _record(
        self,
        db: Any,
        turn_id: str | None,
        steps: list[Any],
        result: dict[str, Any],
        metadata: dict[str, Any],
        credential: tuple[str, str],
        snapshot: dict[str, Any] | None = None,
        flags: dict[str, bool] | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        """Keep the turn's receipt and spend the budgets, in the caller's transaction.

        Each step names its credential, and the receipt keeps every writing
        credential's label as it was, so a revoked one stays named (#4533).
        """
        credential_id, label = credential
        now = self._now()
        stamp = _iso(now)
        row = coach_store.command_row(db, turn_id, "receipt") if turn_id else None
        known = command_receipt(row["receipt"]) if row else {}
        if row is not None and (known.get("change_summary") or {}).get("undone_at"):
            # Undone since this call read the turn: the step opens a new turn.
            row, known, steps = None, {}, steps[-1:]
            turn_id = None
        turn_id = turn_id or MCP_TURN_PREFIX + self._new_id()
        # When the step ran, for the replay window; a full credential's mark.
        step = _counted(
            {**steps[-1], **(flags or {}), "at": now, "credential": credential_id},
            metadata["name"],
        )
        if snapshot:
            # Only the reference: the rows stay under their own key (#4402).
            step["snapshot"] = self._snapshots.store(
                db, turn_id, snapshot, _iso(now - RETENTION_SECONDS)
            )
        steps = [*steps[:-1], step]
        summary = change_summary(steps)
        receipt = {
            "command_receipts": steps,
            "change_summary": summary,
            "credentials": sorted({*(known.get("credentials") or []), credential_id}),
            "credential_labels": {
                **(known.get("credential_labels") or {}),
                **({credential_id: label} if label else {}),
            },
        }
        if row is None:
            coach_store.insert_command(
                db,
                self._new_id(),
                turn_id,
                None,
                {"intent": MCP_TURN_INTENT},
                target_system="local",
                status="completed",
                receipt=receipt,
                created_at=stamp,
                updated_at=stamp,
            )
        else:
            coach_store.merge_command_receipt(
                db, turn_id, receipt, stamp, only=(), repair=False
            )
        state = self._state(db)
        domains = self._daily(state)
        _spend(
            domains,
            metadata,
            # A failed write counts, as in a Coach turn, its records do not.
            records=result.get("ok") is not False and not step.get("mcp_bulk"),
        )
        queued = [
            {"credential": credential_id, "job": job, "at": now}
            for job in step.get("sync_job_ids") or []
        ]
        state["full_jobs"] = [*_jobs(state), *queued][-_JOBS_KEPT:]
        state.update(
            {
                "turn_id": turn_id,
                "last_write_at": now,
                "turn_closed": step.get("mcp_snapshot") is True,
                "daily": {"day": self._budget_day(), "domains": domains},
                # The day's removed records, for the evening digest (#4432).
                "removed": self._removed_today(state, turn_id, result),
            }
        )
        self._key_values.set(db, _STATE_KEY, json.dumps(state))
        return turn_id, summary

    def _removed_today(
        self, state: dict[str, Any], turn_id: str, result: dict[str, Any]
    ) -> dict[str, Any]:
        """Today's removed records by turn and kind, with this call's added; an
        undo drops its turn (``McpSnapshotStore.forget_removed``)."""
        stored = state.get("removed")
        stored = stored if isinstance(stored, dict) else {}
        day = self._local_day()
        turns = dict(stored.get("turns") or {}) if stored.get("day") == day else {}
        if result.get("removed"):
            counts = dict(turns.get(turn_id) or {})
            for kind, count in result["removed"].items():
                counts[kind] = int(counts.get(kind) or 0) + int(count)
            turns[turn_id] = counts
        return {"day": day, "turns": turns}

    def cancel_jobs(self, credential_id: str) -> int:
        """Cancel the jobs a revoked credential's calls queued that have not
        started (#4402); one still running fails if it returns to the queue.
        Under the write lock, so a call that was running records its job first.
        It fails closed: the entries go only after the cancel, and a running
        job's entry stays."""
        with self._limits.lock:
            with self._database_manager().reader() as db:
                jobs = [
                    str(job.get("job"))
                    for job in _jobs(self._state(db))
                    if job.get("credential") == credential_id
                ]
            if not jobs:
                return 0
            cancelled, running = self._limits.cancel_queued(jobs)
            with self._database_manager().unit_of_work() as db:
                state = self._state(db)
                state["full_jobs"] = [
                    job
                    for job in _jobs(state)
                    if job.get("credential") != credential_id
                    or job.get("job") in running
                ]
                self._key_values.set(db, _STATE_KEY, json.dumps(state))
            return cancelled

    def budget_use(self, db: Any) -> dict[str, Any]:
        """Today's use of each domain budget, counts only (#4401)."""
        used = self._daily(self._state(db))
        return {
            domain: {
                "writes": used.get(domain, {}).get("writes", 0),
                "write_budget": budget[0],
                "records": used.get(domain, {}).get("records", 0),
                "record_budget": budget[1],
            }
            for domain, budget in {
                **DOMAIN_BUDGETS,
                **dict.fromkeys(set(used) - set(DOMAIN_BUDGETS), DEFAULT_BUDGET),
            }.items()
        }

    def recent_turns(self, limit: int = 10) -> dict[str, Any]:
        """The newest MCP turns with their change summaries, for the MCP card,
        and the newest 50 older undoable turns whose undo snapshot is still
        kept, with the count of all of those (#4432)."""
        with self._database_manager().reader() as db:
            rows = list(coach_store.turns_with_prefix(db, MCP_TURN_PREFIX, limit))
            kept, total = coach_store.kept_undoable_turns(
                db, SNAPSHOT_PREFIX, KEPT_TURNS_LISTED
            )
        newest = {row["client_turn_id"] for row in rows}
        turns = []
        for row in [
            *rows,
            *(row for row in kept if row["client_turn_id"] not in newest),
        ]:
            receipt = command_receipt(row["receipt"])
            summary = receipt.get("change_summary")
            if not isinstance(summary, dict):
                continue
            turns.append(
                {
                    "client_turn_id": row["client_turn_id"],
                    "started_at": row["created_at"],
                    "changed_at": row["updated_at"],
                    "labels": summary.get("labels") or [],
                    "undoable": summary.get("undoable") is True,
                    "undone_at": summary.get("undone_at"),
                    "credentials": list(receipt.get("credentials") or []),
                    "credential_labels": dict(receipt.get("credential_labels") or {}),
                    # A step of a full credential marks the turn (#4402).
                    "full_access": any(
                        isinstance(step, dict) and step.get("mcp_full") is True
                        for step in receipt.get("command_receipts") or []
                    ),
                }
            )
        # The card names those it does not list (#4432).
        return {"turns": turns, "undoable_total": total, "unlisted": total - len(kept)}
