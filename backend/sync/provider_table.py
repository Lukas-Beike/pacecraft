"""The fixed table of the providers synchronization knows.

One entry per provider holds its freshness areas and labels, sync-window
limits and the orchestration policy (job types, scheduling order, Coach refresh
targets, manual and full-resync HTTP routes). A further provider is a new entry.
``ProviderRegistry`` (backend/sync/provider_registry.py) reads the table and
names none; backend/sync/state.py maps providers to their stored key names.

Pacecraft reads only Garmin (#4866): Wahoo is the profile-weight target and
Intervals.icu a read-only connection check, neither of them a sync provider.
The Garmin identifier is a canonical provider id (backend/canonical/vocabulary.py).

Capabilities describe what each provider can supply. ``ProviderRegistry.ids_with``
reads them.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from backend.canonical.vocabulary import GARMIN_ID

_TWO_DAYS_SECONDS = 48 * 60 * 60
DEFAULT_MAX_SYNC_DAYS = 90
_GARMIN_DEFAULT_SYNC_DAYS = 84
GARMIN_NOT_CONFIGURED_MESSAGE = (
    "Garmin ist nicht eingerichtet. Unter Mehr → Anbindungen bei Garmin anmelden "
    "oder einen Schlüssel der Garmin Personal API hinterlegen."
)
# The labels of the two connections that are no sync providers; their gates
# still serialize the Intervals.icu read and the Wahoo connection (#4866).
CONNECTION_LABELS = {"intervals": "Intervals.icu", "wahoo": "Wahoo"}


class Capability(StrEnum):
    ACTIVITIES = "activities"
    DAILY_HEALTH = "daily_health"
    BODY = "body"


@dataclass(frozen=True, slots=True)
class FreshnessArea:
    """One freshness-tracked area of a provider and how it is presented."""

    area: str
    label: str
    stale_after_s: int
    read_only: bool


@dataclass(frozen=True, slots=True)
class SchedulePolicy:
    """When a provider is scheduled and whether it keeps daily markers.

    ``None`` for a rank means the provider is never scheduled in that run.
    ``daily_marker`` enables the hourly due-check plus attempt and success
    markers used by the daily refresh.
    """

    daily_rank: int | None = None
    startup_rank: int | None = None
    daily_marker: bool = False


@dataclass(frozen=True, slots=True)
class ManualSyncRoute:
    """A user-facing POST route that enqueues a provider refresh.

    ``payload`` holds the fixed job fields the route adds, as ordered pairs.
    """

    path: str
    uses_sync_period: bool
    payload: tuple[tuple[str, object], ...] = ()


@dataclass(frozen=True, slots=True)
class ProviderDescriptor:
    """Provider-neutral description of one configured data provider.

    The orchestration fields default to the generic refresh-only behaviour.
    ``coach_rank`` of ``None`` means the provider is not a Coach refresh target.
    """

    provider_id: str
    label: str
    capabilities: frozenset[Capability]
    freshness_areas: tuple[FreshnessArea, ...]
    max_sync_days: int
    job_types: frozenset[str] = frozenset({"refresh"})
    refresh_fields: frozenset[str] = frozenset({"reason"})
    default_sync_days: int | None = None
    schedule: SchedulePolicy = SchedulePolicy()
    coach_rank: int | None = None
    coach_waits_for_completion: bool = False
    not_configured_message: str | None = None
    manual_sync: ManualSyncRoute | None = None
    full_resync_path: str | None = None


DEFAULT_PROVIDER_DESCRIPTORS: tuple[ProviderDescriptor, ...] = (
    ProviderDescriptor(
        provider_id=GARMIN_ID,
        label="Garmin",
        capabilities=frozenset(
            {Capability.ACTIVITIES, Capability.DAILY_HEALTH, Capability.BODY}
        ),
        freshness_areas=(
            FreshnessArea(
                area="data",
                label="Garmin",
                stale_after_s=_TWO_DAYS_SECONDS,
                read_only=True,
            ),
        ),
        max_sync_days=DEFAULT_MAX_SYNC_DAYS,
        # historical_backfill is accepted here; backend/sync/jobs.py rejects it for
        # providers that do not declare it. wellness_backfill is the one-off,
        # insert-only wellness history walk (backend/sync/garmin_wellness_history.py),
        # queued once at startup.
        job_types=frozenset({"refresh", "historical_backfill", "wellness_backfill"}),
        # Refresh payload fields; backend/sync/jobs.py enforces them via the registry.
        refresh_fields=frozenset({"days", "reason", "end_date"}),
        default_sync_days=_GARMIN_DEFAULT_SYNC_DAYS,
        schedule=SchedulePolicy(daily_rank=2, startup_rank=2, daily_marker=True),
        coach_rank=2,
        # A waiting MCP refresh reads current daily values.
        coach_waits_for_completion=True,
        not_configured_message=GARMIN_NOT_CONFIGURED_MESSAGE,
        manual_sync=ManualSyncRoute(
            path="/api/garmin/sync",
            uses_sync_period=True,
            payload=(("reason", "manual"),),
        ),
        full_resync_path="/api/garmin/full-resync",
    ),
)
