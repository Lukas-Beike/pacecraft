"""The command that resolves a competition sync conflict."""

from __future__ import annotations

from typing import Any

from backend.planning.competition_service import CompetitionService


class SyncConflictCommandService:
    """Orchestrate the athlete's decision on a competition conflict."""

    def __init__(self, competition_service: CompetitionService) -> None:
        self._competition_service = competition_service

    def resolve_local(
        self, local_id: str, strategy: str = "keep_local"
    ) -> dict[str, Any]:
        """Resolve a competition conflict by its local ID."""
        return {
            "ok": True,
            **self._competition_service.resolve_conflict(
                str(local_id or "").strip(),
                str(strategy or "keep_local").strip().casefold(),
            ),
        }
