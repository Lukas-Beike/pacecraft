"""Atomic, scoped Coach updates to the athlete's local profile."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from backend.athlete.profile import (
    BODY_FIELDS,
    COACH_READ_ONLY_FIELDS,
    DEFAULT_PROFILE,
    REMOTE_SLEEP_FIELD,
    THRESHOLD_RECEIPT_FIELD,
    THRESHOLDS_FIELD,
    ProfileService,
    coach_profile,
)
from backend.coach.authorization import authorized_operations, require_coach_scope
from backend.db.manager import DatabaseManager
from backend.errors import AppError


def _changed_fields(changes: list[Any], current: Mapping[str, str]) -> dict[str, str]:
    """The new value of each named field; the whole batch fails on an invalid,
    duplicate or read-only field, or on any stale expected value."""
    updated: dict[str, str] = {}
    for change in changes:
        if (
            not isinstance(change, dict)
            or set(change) != {"field", "expected_value", "value"}
            or not isinstance(change.get("field"), str)
            or change["field"] not in DEFAULT_PROFILE
            or change["field"] in COACH_READ_ONLY_FIELDS
            # Körper owns weight and body fat (#3640).
            or change["field"] in BODY_FIELDS
            or change["field"] in updated
            or any(
                not isinstance(change.get(key), str) or len(change[key]) > 4000
                for key in ("expected_value", "value")
            )
        ):
            raise AppError(
                400,
                "Die Profiländerung enthält ungültige oder doppelte Felder.",
                reason="tool_arguments_invalid",
            )
        field = change["field"]
        if current[field] != change["expected_value"]:
            raise AppError(
                409,
                "Das Profil wurde inzwischen geändert. Lies es erneut und ergänze den aktuellen Stand.",
                reason="profile_conflict",
            )
        updated[field] = change["value"]
    return updated


class CoachProfileUpdateService:
    """Own field validation and optimistic conflict checks before profile save.

    ``thresholds``, over a Schreibend MCP credential only, go in the same
    transaction to the threshold change use case as a profile save in the app
    sends them (#4525): an LT1 so written is the athlete's own value
    (measured); an estimate comes only through adopt.
    """

    def __init__(
        self,
        profile: ProfileService,
        database_manager: DatabaseManager,
    ) -> None:
        self._profile = profile
        self._database_manager = database_manager

    def apply(
        self, arguments: dict[str, Any], intent: dict[str, Any]
    ) -> dict[str, Any]:
        if "update_profile" not in authorized_operations(intent):
            raise AppError(
                403,
                "Dieser Auftrag erlaubt keine Profiländerung.",
                reason="intent_scope_denied",
            )
        require_coach_scope(intent, "local_profile")
        thresholds = arguments.get(THRESHOLDS_FIELD)
        if thresholds is not None and intent.get("mcp_full") is not True:
            # The athlete's decision covers a Schreibend MCP credential only; the
            # in-app Coach would replace a measured LT1 without the #3956
            # confirmation (#4525 review).
            raise AppError(
                403,
                "Schwellen ändert der Coach nur über MCP; in der App im Schwellen-Editor.",
                reason="thresholds_mcp_only",
            )
        changes = arguments.get("changes", [] if thresholds is not None else None)
        fewest = 1 if thresholds is None else 0
        if not isinstance(changes, list) or not (
            fewest <= len(changes) <= len(DEFAULT_PROFILE)
        ):
            raise AppError(
                400,
                "Die Profiländerung benötigt gültige Felder.",
                reason="tool_arguments_invalid",
            )
        receipt: dict[str, Any] | None = None
        with (
            self._profile.mutation_coordinator,
            self._database_manager.unit_of_work(),
        ):
            current = self._profile.get()
            fields = _changed_fields(changes, current)
            saved: dict[str, Any] = dict(
                self._profile.save({**current, **fields}) if fields else current
            )
            # The sleep times' Garmin state names the write, not a field (#4802).
            remote = saved.pop(REMOTE_SLEEP_FIELD, None)
            if thresholds is not None:
                saved = dict(self._profile.patch({THRESHOLDS_FIELD: thresholds}))
                receipt = saved.pop(THRESHOLD_RECEIPT_FIELD)
                saved.pop(REMOTE_SLEEP_FIELD, None)
        result = {
            "ok": True,
            "stored_locally": True,
            "updated_fields": sorted(fields),
            "profile": coach_profile(saved),
            **({} if remote is None else {REMOTE_SLEEP_FIELD: remote}),
        }
        if receipt is None:
            return result
        # Its undo batch is the turn's; the athlete applies a zone preview in
        # Zonen & Schwellen, which lists it from the stored state.
        result[THRESHOLD_RECEIPT_FIELD] = {
            key: value for key, value in receipt.items() if key != "changes"
        }
        if not fields and not receipt["changes"]:
            result["status"] = "unchanged"
        return result
