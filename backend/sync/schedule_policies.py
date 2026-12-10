"""Concrete schedule policies for daily and startup provider refreshes.

Each policy answers the scheduler's questions for one provider: whether it is
configured, whether a daily refresh must wait, and the refresh payload.

Live services (Garmin, its change check) are read at each decision. The
scheduler keeps the queue-activity checks and the daily due markers. ``blocked``
is consulted only by the daily run: startup never waited on a running sync or a
resync reset, and the protocol carries no trigger to say otherwise.

Provider identifiers come from the descriptor constants. Nothing here compares
provider names, so the coupling guard finds nothing in this module.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal, Protocol

from backend.canonical.vocabulary import GARMIN_ID
from backend.sync.garmin_change_check import GarminChangeCheck
from backend.sync.garmin_service import GarminSyncService
from backend.sync.gates import ProviderResyncGate

ScheduleTrigger = Literal["daily", "startup"]


class ProviderSchedulePolicy(Protocol):
    """Decides whether a provider is scheduled and what its refresh payload is."""

    def configured(self) -> bool:
        """Return whether the provider has the settings it needs."""

    def blocked(self) -> bool:
        """Return whether a scheduled refresh must wait."""

    def refresh_payload(self, trigger: ScheduleTrigger, reason: str) -> dict[str, Any]:
        """Return the job payload for a scheduled refresh."""


class GarminSchedulePolicy:
    """Scheduled when Garmin is configured, with its automatic sync window.

    ``blocked`` reports a Garmin resync reset when the gate is given. With an
    active change check (a Personal API key) the check decides when the refresh
    is due instead of the hourly marker (#2303).
    """

    def __init__(
        self,
        garmin: GarminSyncService,
        automatic_sync_days: int,
        resync_gate: ProviderResyncGate | None = None,
        change_check: GarminChangeCheck | None = None,
    ) -> None:
        self._garmin = garmin
        self._automatic_sync_days = automatic_sync_days
        self._resync_gate = resync_gate
        self._change_check = change_check

    def refresh_due(self, marker_due: Callable[[], bool]) -> bool:
        """The change check's answer, or the hourly marker without one."""
        if self._change_check is None or not self._change_check.active():
            return marker_due()
        return self._change_check.refresh_due(marker_due)

    def startup_due(self) -> bool:
        """An app start queues the refresh only when due (#4765): the change check
        is the cheap read; it is not asked when the service decides without it."""

        def change_due() -> bool:
            check = self._change_check
            return bool(
                check is not None
                and check.active()
                and check.refresh_due(lambda: False)
            )

        return self._garmin.startup_refresh_due(change_due)

    def during_refresh(self) -> None:
        """While a Garmin refresh runs, the change check still reads today's
        daytime values (#4507)."""
        if self._change_check is not None and self._change_check.active():
            self._change_check.during_refresh()

    def configured(self) -> bool:
        return self._garmin.configured()

    def blocked(self) -> bool:
        """Report a Garmin full resync reset, as for Wahoo."""
        return self._resync_gate is not None and self._resync_gate.is_resetting()

    def refresh_payload(self, _trigger: ScheduleTrigger, reason: str) -> dict[str, Any]:
        days, end_date = self._garmin.automatic_sync_window(self._automatic_sync_days)
        payload: dict[str, Any] = {"days": days, "reason": reason}
        if end_date is not None:
            payload["end_date"] = end_date.isoformat()
        return payload


def build_schedule_policies(
    *,
    garmin: GarminSyncService,
    garmin_automatic_sync_days: int,
    garmin_resync_gate: ProviderResyncGate | None = None,
    garmin_change_check: GarminChangeCheck | None = None,
) -> dict[str, ProviderSchedulePolicy]:
    """Return the provider policies keyed by provider id (Garmin only, #4866)."""
    return {
        GARMIN_ID: GarminSchedulePolicy(
            garmin, garmin_automatic_sync_days, garmin_resync_gate, garmin_change_check
        ),
    }
