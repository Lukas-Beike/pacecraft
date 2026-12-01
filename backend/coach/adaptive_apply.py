"""Authorize an adaptive Coach application after a separately published preview."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from backend.canonical.vocabulary import ProviderId
from backend.coach.authorization import (
    authorized_operations,
    require_coach_scope,
    scope_values,
)
from backend.db import coach_store
from backend.db.manager import DatabaseManager
from backend.errors import STRUCTURED_AUTHORIZATION_ERROR, AppError
from backend.planning import plan_checks
from backend.planning.adaptive_preview_service import AdaptiveReplanPreviewService
from backend.planning.plan_guard_service import (
    PLAN_FINDINGS_ARGUMENT,
    PlanGuardService,
)
from backend.sync.adaptive import IllnessPauseSyncService

# How long a preview stays approvable over MCP (#4402).
MCP_APPROVAL_WINDOW = timedelta(minutes=30)
# A full credential's named illness decision, set by the MCP write path (#4432).
MCP_ILLNESS_ACTION = "mcp_illness_action"
_MCP_GUIDANCE = "Nicht über MCP möglich; in der Pacecraft-App erledigen."


def _parse_time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


class CoachAdaptiveApplyService:
    """Own the authorization and next-message approval boundary for adaptive apply.

    The write gate's classifier confirms that the athlete's message asks to apply
    the change; this service enforces that it is the first athlete message after
    the preview was published, so no later message can approve an older preview.
    A full MCP credential has its own explicit rule (``_require_mcp_approval``).
    """

    def __init__(
        self,
        preview: AdaptiveReplanPreviewService,
        illness_sync: IllnessPauseSyncService,
        database_manager: DatabaseManager,
        plan_guard: Callable[[], PlanGuardService] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._now = now
        self._plan_guard = plan_guard
        self._preview = preview
        self._illness_sync = illness_sync
        self._database_manager = database_manager

    def apply(
        self,
        arguments: dict[str, Any],
        intent: dict[str, Any],
        client_turn_id: str,
    ) -> dict[str, Any]:
        if "apply_adaptive_replan" not in authorized_operations(intent):
            raise AppError(
                403, STRUCTURED_AUTHORIZATION_ERROR, reason="intent_scope_denied"
            )
        adjustment_id = str(arguments.get("adjustment_id") or "").strip()
        require_coach_scope(
            intent, f"adaptive_replan:{adjustment_id}", "adaptive_replan"
        )
        sync_illness = bool(arguments.get("sync_illness_to_intervals"))
        if sync_illness and (
            intent.get("target_system") != ProviderId.INTERVALS
            or "intervals_sync" not in scope_values(intent)
        ):
            raise AppError(
                403,
                "Der Intervals.icu-Sync der Krankheitspause muss ausdrücklich benannt werden.",
                reason="intent_scope_denied",
            )
        latest = self._preview.latest_preview()
        if (
            not latest
            or str(latest.get("id")) != adjustment_id
            or latest.get("status") != "preview"
        ):
            raise AppError(
                409, "Bitte zuerst die aktuelle adaptive Planungsvorschau erstellen."
            )
        illness: dict[str, Any] | None = None
        if intent.get("mcp_full") is True:
            illness = self._require_mcp_approval(
                latest, arguments, intent.get(MCP_ILLNESS_ACTION)
            )
        else:
            self._require_next_message(latest, intent, client_turn_id)
        sync_flag = bool(sync_illness)
        applied, notes = self._apply_checked(adjustment_id, arguments)
        # Only an apply that took effect made the illness decision (#4432): a
        # partial apply is also stale, so its status decides, never the flag.
        took_effect = applied.get("status") in {"applied", "partial"}
        result = {
            "ok": True,
            **self._illness_sync.complete(applied, sync_illness_to_intervals=sync_flag),
            **({MCP_ILLNESS_ACTION: illness} if illness and took_effect else {}),
        }
        return {**result, "plan_check_notes": notes} if notes else result

    def _require_mcp_approval(
        self, latest: dict[str, Any], arguments: dict[str, Any], action: Any
    ) -> dict[str, Any] | None:
        """A full MCP credential's approval (#4402): no athlete message exists,
        so the call names the latest stored preview (checked by the caller),
        at most 30 minutes old, with ``approved: true``. Applying sets the
        preview's status, so it applies once. Ending an approved illness pause
        or approving the stage of the return after an illness needs the
        matching ``illness_action`` (#4432), derived from the stored preview
        and pause; the illness effect it names is returned."""
        created = _parse_time(latest.get("created_at"))
        if (
            arguments.get("approved") is not True
            or created is None
            or not timedelta(0) <= self._now() - created <= MCP_APPROVAL_WINDOW
        ):
            raise AppError(
                403,
                "Über MCP braucht die Freigabe die aktuelle Vorschau (höchstens "
                "30 Minuten alt) und approved: true; sonst eine neue Vorschau "
                "erstellen.",
                reason="adaptive_approval_required",
            )
        return self._matched_illness(latest, action)

    def check_mcp_illness(self, arguments: dict[str, Any], action: Any) -> None:
        """Refuse a full MCP apply whose illness decision does not match the
        latest preview, before its caps are spent; the run checks again (#4432)."""
        latest = self._preview.latest_preview()
        adjustment_id = str(arguments.get("adjustment_id") or "").strip()
        if latest and str(latest.get("id")) == adjustment_id:
            self._matched_illness(latest, action)

    def _matched_illness(
        self, latest: dict[str, Any], action: Any
    ) -> dict[str, Any] | None:
        """The illness decision ``action`` names, when it is exactly the one
        applying ``latest`` makes; any other naming refuses."""
        effects = self._illness_effects(latest)
        if action is None and effects:
            # Without its argument an illness decision stays in the app.
            raise AppError(409, _MCP_GUIDANCE, reason=next(iter(effects.values()))[0])
        if action is None:
            return None
        if set(effects) != {action}:
            raise AppError(409, _MCP_GUIDANCE, reason="illness_action_mismatch")
        return {"action": action, **effects[action][1]}

    def _illness_effects(
        self, latest: dict[str, Any]
    ) -> dict[str, tuple[str, dict[str, Any]]]:
        """The illness decisions applying ``latest`` makes, each with the
        refusal it keeps without its ``illness_action`` and its dates."""
        effects: dict[str, tuple[str, dict[str, Any]]] = {}
        previous = self._preview.latest_illness_pause()
        pause = previous[1] if previous else None
        day = str(latest.get("checkin_date") or "")
        if (
            pause
            and str(pause.get("start_date") or "")
            <= day
            <= str(pause.get("end_date") or "")
            and str((latest.get("illness_pause") or {}).get("end_date") or "")
            < str(pause.get("end_date") or "")
        ):
            effects["end_pause"] = (
                "illness_pause_end_denied",
                {
                    "dates": [pause.get("start_date"), pause.get("end_date")],
                    "synced": self._preview.pause_synced(pause),
                },
            )
        block = latest.get("illness_return")
        if isinstance(block, dict) and block.get("pending"):
            effects["approve_return"] = (
                "illness_return_denied",
                {"dates": [day], "stage": block.get("stage")},
            )
        return effects

    def _require_next_message(
        self, latest: dict[str, Any], intent: dict[str, Any], client_turn_id: str
    ) -> None:
        """In the app the approval is the first athlete message after the preview."""
        with self._database_manager.unit_of_work() as db:
            current_user = coach_store.user_message_for_turn(db, client_turn_id)
            publication = coach_store.message_by_id(
                db, latest.get("published_message_id"), "id", "assistant"
            )
            first_reply = (
                coach_store.first_user_message_after(db, publication["id"])
                if publication
                else None
            )
        if (
            not current_user
            or not first_reply
            or current_user["id"] != first_reply["id"]
            or current_user["id"]
            not in (intent.get("request") or {}).get("source_message_ids", [])
        ):
            raise AppError(
                403,
                "Die Vorschau muss zuerst angezeigt und in der darauf folgenden "
                "Nachricht ausdrücklich freigegeben werden. Bitte eine neue Vorschau "
                "erstellen und erneut fragen.",
                reason="adaptive_approval_required",
            )

    def _apply_checked(
        self, adjustment_id: str, arguments: dict[str, Any]
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Apply the local replan under the plan guard; a block rolls it back.

        The remote illness sync runs only afterwards, outside this transaction.
        """
        if self._plan_guard is None:
            return self._illness_sync.apply_local(adjustment_id), []
        accepted = arguments.get(PLAN_FINDINGS_ARGUMENT)
        guard = self._plan_guard()
        with self._database_manager.unit_of_work():
            before = guard.findings()
            applied = self._illness_sync.apply_local(adjustment_id)
            # The replan rewrites existing units but cannot author a focus,
            # strength exercises or a heart-rate cap: a legacy unit that lacked
            # them before passes, a unit the replan leaves without them blocks.
            notes = guard.verify(
                before,
                accepted if isinstance(accepted, list) else [],
                inherited=plan_checks.REQUIRED_CODES,
            )
        return applied, notes
