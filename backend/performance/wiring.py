"""Build the athlete data services: profile, body entries and body history."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from backend.athlete.body_entry import (
    BODY_FAT_ENTRY,
    BodyEntryHistory,
    BodyEntryService,
)
from backend.athlete.profile import ProfileService
from backend.athlete.skinfolds import SkinfoldService
from backend.db.repositories import ProfileRepository
from backend.performance.body import read_body_history


@dataclass(frozen=True)
class AthleteDataServices:
    profile: Callable[[], ProfileService]
    # The athlete's 3-site skinfolds and the body fat they give (#3099).
    # The body services take an optional ``on_change(day)`` that mirrors a
    # changed day to Garmin Connect (#3403); the HTTP routes pass it.
    skinfolds: Callable[..., SkinfoldService]
    # Weights and body fats the athlete enters by hand, one per day (#3252, #3402).
    weight_entries: Callable[..., BodyEntryService]
    body_fat_entries: Callable[..., BodyEntryService]
    # Their change history and undo (#3640); ``on_restore(day)`` follows an undo.
    body_entry_history: Callable[..., BodyEntryHistory]
    # Binds the athlete clock to the existing shared manager cache owner.
    profile_for: Callable[[Any], ProfileService]
    # The Körper tab's weight and body fat history; optional days 182 or 365.
    body_history: Callable[[int | None], dict[str, Any]]


def build_athlete_data(
    *,
    database_manager: Callable[[], Any],
    key_values: Any,
    profile_mutation_coordinator: Any,
    utc_now: Callable[[], Any],
    local_date: Callable[[], Any],
    observation_reader: Callable[[], Any],
) -> AthleteDataServices:
    """Fresh athlete services per call over shared repositories.

    Built before the application context: the athlete clock reads the profile
    service and the context holds that clock, so nothing here reads the context.
    """
    profiles = ProfileRepository(key_values)

    def profile_for(manager: Any) -> ProfileService:
        return ProfileService(
            manager,
            profiles,
            key_values,
            mutation_coordinator=profile_mutation_coordinator,
        )

    def profile() -> ProfileService:
        return profile_for(database_manager())

    def body_history(days: int | None = None) -> dict[str, Any]:
        return read_body_history(
            database_manager(), observation_reader(), local_date(), days
        )

    return AthleteDataServices(
        profile=profile,
        profile_for=profile_for,
        skinfolds=lambda on_change=None: SkinfoldService(
            database_manager(), profiles.get, utc_now, local_date, on_change
        ),
        weight_entries=lambda on_change=None: BodyEntryService(
            database_manager(), utc_now, local_date, on_change=on_change
        ),
        body_fat_entries=lambda on_change=None: BodyEntryService(
            database_manager(), utc_now, local_date, BODY_FAT_ENTRY, on_change
        ),
        body_entry_history=lambda on_restore=None: BodyEntryHistory(
            database_manager(), utc_now, on_restore
        ),
        body_history=body_history,
    )
