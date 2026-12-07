"""Stage and commit local Coach training-plan artifacts."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import date
from typing import Any

from backend.db import coach_store
from backend.errors import AppError
from backend.planning import artifacts as planning_artifacts
from backend.planning import workouts as planning_workouts
from backend.planning.plan_guard_service import (
    NOTE_KEYS,
    PlanCheckError,
    PlanGuardService,
)
from backend.planning.planned_unit_edit_service import illness_block

_LOGGER = logging.getLogger("intervals_coach")
_REVISION_SQL = "SELECT revision FROM planning_state WHERE id=1"


class _Previewed(Exception):
    """Ends the trial commit of a draft so its transaction rolls back."""

    def __init__(self, notes: list[dict[str, Any]]) -> None:
        super().__init__()
        self.notes = notes


class TrainingPlanArtifactService:
    """Own the local artifact lifecycle and its atomic plan commit."""

    def __init__(
        self,
        database_manager: Any,
        local_plan_creation_service: Any,
        today: Callable[[], date],
        now: Callable[[], str],
        id_factory: Callable[[], Any],
        plan_guard: Callable[[], PlanGuardService] | None = None,
    ) -> None:
        self._database_manager = database_manager
        self._local_plan_creation_service = local_plan_creation_service
        self._today = today
        self._now = now
        self._id_factory = id_factory
        self._plan_guard = plan_guard

    def stage(
        self, arguments: dict[str, Any], conversation_id: str, client_turn_id: str
    ) -> dict[str, Any]:
        payload = planning_artifacts.structured_artifact_payload(arguments)
        planning_artifacts.validate_structured_plan_limits(payload)
        payload = {
            **payload,
            "workouts": [
                planning_workouts.normalize_workout(workout, today=self._today())
                for workout in payload["workouts"]
            ],
        }

        # Calendar validation is read-only and must complete before an artifact
        # is inserted, so a rejected draft leaves no durable state behind.
        self._local_plan_creation_service.validate_calendar(payload["workouts"])

        with self._database_manager.unit_of_work() as db:
            revision_row = db.execute(_REVISION_SQL).fetchone()
            base_revision = int((revision_row or {}).get("revision") or 0)
            artifact_id = str(self._id_factory())
            now = self._now()
            db.execute(
                "INSERT INTO coach_plan_artifacts "
                "(id, conversation_id, client_turn_id, base_revision, status, payload, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 'draft', ?, ?, ?)",
                (
                    artifact_id,
                    conversation_id,
                    client_turn_id,
                    base_revision,
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    now,
                    now,
                ),
            )
        return {
            "ok": True,
            "status": "draft",
            "artifact_id": artifact_id,
            "base_revision": base_revision,
        }

    def commit(
        self,
        artifact_id: str,
        conversation_id: str,
        *,
        explicit_artifact: bool = False,
    ) -> dict[str, Any]:
        with self._database_manager.unit_of_work() as db:
            artifact = db.execute(
                "SELECT * FROM coach_plan_artifacts WHERE id=?", (artifact_id,)
            ).fetchone()
            if not artifact:
                raise AppError(
                    404, "Planartefakt nicht gefunden.", reason="artifact_not_found"
                )
            if artifact["status"] == "committed":
                return {
                    "ok": True,
                    "status": "already_applied",
                    "artifact_id": artifact_id,
                }
            if artifact["status"] != "draft":
                raise AppError(
                    409,
                    "Das Planartefakt ist nicht mehr verfügbar.",
                    reason="artifact_not_available",
                )

            self._validate_committed_artifact(
                db,
                artifact,
                artifact_id,
                conversation_id,
                explicit_artifact=explicit_artifact,
            )
            # Keep JSON parsing errors visible; a corrupt persisted payload is
            # not a new, defaultable empty plan.
            payload = json.loads(artifact["payload"] or "{}")
            planning_artifacts.validate_structured_plan_limits(payload)
            entries = self._local_plan_creation_service.save(
                payload.get("workouts") or [],
                plan_name=str(payload.get("plan_name") or "Coach-Plan"),
                goal=str(payload.get("goal") or ""),
                db=db,
            )
            updated = db.execute(
                "UPDATE coach_plan_artifacts SET status='committed', updated_at=? "
                # A draft of the retired in-app Coach has no conversation (v35).
                "WHERE id=? AND COALESCE(conversation_id, '')=? AND status='draft'",
                (self._now(), artifact_id, conversation_id),
            )
            if updated.rowcount != 1:
                raise AppError(
                    409,
                    "Das Planartefakt wurde inzwischen verarbeitet.",
                    reason="artifact_revision_conflict",
                )
            plan_id = next(
                (entry["plan_id"] for entry in entries if entry.get("plan_id")), ""
            )
            return {
                "ok": True,
                "status": "committed",
                "artifact_id": artifact_id,
                "library_entry_ids": [entry["id"] for entry in entries],
                **({"plan_id": plan_id} if plan_id else {}),
            }

    def drafts(self) -> list[dict[str, Any]]:
        """Every open draft with its plan checks, whoever staged it (#4645).

        A draft whose base revision moved is stale and gets no trial.
        """
        with self._database_manager.reader() as db:
            rows = coach_store.open_plan_drafts(db)
            revision_row = db.execute(_REVISION_SQL).fetchone()
        current = int((revision_row or {}).get("revision") or 0)
        # Without the revision row (after a confirmed local purge, before the first
        # write) a trial would take the one-time revision reset with it and roll it
        # back; such drafts are listed unchecked (#4645).
        trial = revision_row is not None
        drafts = []
        for row in rows:
            try:
                payload = json.loads(row["payload"] or "{}")
            except ValueError:
                continue
            workouts = payload.get("workouts") or []
            days = sorted(
                str(item["date"])[:10] for item in workouts if item.get("date")
            )
            stale = int(row["base_revision"] or 0) != current
            drafts.append(
                {
                    "id": row["id"],
                    "name": str(payload.get("plan_name") or "Coach-Plan"),
                    "goal": str(payload.get("goal") or ""),
                    "start_date": days[0] if days else None,
                    "end_date": days[-1] if days else None,
                    "unit_count": len(workouts),
                    "stale": stale,
                    "created_at": row["created_at"],
                    **self._checks(row, stale, trial),
                }
            )
        return drafts

    def _checks(self, row: Any, stale: bool, trial: bool) -> dict[str, Any]:
        """A stale draft says why it cannot be approved; a fresh one gets its trial."""
        if stale:
            return {
                "plan_check_notes": [],
                "check_error": "Der lokale Plan wurde inzwischen geändert.",
            }
        if not trial:
            return {"plan_check_notes": []}
        try:
            return self._trial(str(row["id"]), str(row["conversation_id"] or ""))
        except Exception as exc:  # noqa: BLE001 - one draft never hides the others
            _LOGGER.warning("plan draft check failed: %s", type(exc).__name__)
            return {
                "plan_check_notes": [],
                "check_error": "Die Plan-Prüfung ist gerade nicht möglich.",
            }

    def _trial(self, artifact_id: str, conversation_id: str) -> dict[str, Any]:
        """The plan checks of a commit, run in a transaction that always rolls back.

        The same commit and the same checks as ``approve``, so the card shows
        what the approval would find; nothing stays written.
        """
        if self._plan_guard is None:
            return {"plan_check_notes": []}
        guard = self._plan_guard()
        try:
            with self._database_manager.unit_of_work():
                before = guard.findings()
                self.commit(artifact_id, conversation_id, explicit_artifact=True)
                raise _Previewed(guard.verify(before, []))
        except _Previewed as done:
            return {"plan_check_notes": done.notes}
        except PlanCheckError as error:
            notes = [{key: item[key] for key in NOTE_KEYS} for item in error.findings]
            return {
                "plan_check_notes": notes,
                "check_error": illness_block(error).message,
            }
        except AppError as error:
            return {"plan_check_notes": [], "check_error": error.message}

    def approve(
        self, artifact_id: str, *, accept: list[str] | None = None
    ) -> dict[str, Any]:
        """Commit an open draft on the athlete's own approval (#4645).

        The tool's commit under the tool's plan checks; the athlete's tap counts
        as naming the artifact, so a draft of another conversation or an MCP
        credential commits, and the health rule yields to a second tap
        (``accept``). A draft staged on an older plan stays refused.
        """
        assert self._plan_guard is not None
        guard = self._plan_guard()
        with self._database_manager.unit_of_work() as db:
            conversation_id = coach_store.plan_artifact_conversation(db, artifact_id)
            before = guard.findings()
            result = self.commit(
                artifact_id, conversation_id or "", explicit_artifact=True
            )
            if result["status"] != "committed":
                return result
            try:
                notes = guard.verify(before, accept or [])
            except PlanCheckError as error:
                raise illness_block(error) from error
        return {**result, "plan_check_notes": notes}

    def discard(self, artifact_id: str) -> dict[str, Any]:
        """Close an open draft without saving a plan (#4645)."""
        with self._database_manager.unit_of_work() as db:
            if not coach_store.discard_plan_draft(db, artifact_id, self._now()):
                known = coach_store.plan_artifact_conversation(db, artifact_id)
                if known is None:
                    raise AppError(
                        404, "Planartefakt nicht gefunden.", reason="artifact_not_found"
                    )
                raise AppError(
                    409,
                    "Das Planartefakt ist nicht mehr verfügbar.",
                    reason="artifact_not_available",
                )
        return {"ok": True, "status": "discarded", "artifact_id": artifact_id}

    def _validate_committed_artifact(
        self,
        db: Any,
        artifact: dict[str, Any],
        artifact_id: str,
        conversation_id: str,
        *,
        explicit_artifact: bool,
    ) -> None:
        if str(artifact.get("conversation_id") or "") != str(conversation_id):
            if not explicit_artifact:
                raise AppError(
                    409,
                    "Der Planentwurf gehört zu einer anderen Coach-Unterhaltung; bitte bestätige die Artefakt-ID.",
                    reason="artifact_conversation_conflict",
                )
            db.execute(
                "UPDATE coach_plan_artifacts SET conversation_id=?, updated_at=? "
                "WHERE id=? AND status='draft'",
                (conversation_id, self._now(), artifact_id),
            )

        revision_row = db.execute(_REVISION_SQL).fetchone()
        current_revision = int((revision_row or {}).get("revision") or 0)
        if int(artifact["base_revision"] or 0) != current_revision:
            raise AppError(
                409,
                "Der lokale Plan wurde inzwischen geändert.",
                reason="planning_revision_conflict",
            )
