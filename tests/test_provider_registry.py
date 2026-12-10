"""Contract tests for the provider table and the sync registry.

Garmin is the one sync provider (#4866). The literal tables below pin what the
table derives for it; Wahoo and Intervals.icu are connections, not providers.
"""

from __future__ import annotations

import dataclasses
import sqlite3
import unittest
from datetime import UTC, datetime
from typing import Any

from support import make_config

from backend.http_api.sync_commands import PROVIDER_NOT_CONFIGURED_MESSAGES
from backend.sync.freshness import (
    PROVIDER_REFRESH_LABELS,
    PROVIDER_REFRESH_STALE_SECONDS,
    provider_freshness_state,
)
from backend.sync.jobs import JOB_TYPES
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
from backend.sync.provider_table import (
    DEFAULT_PROVIDER_DESCRIPTORS,
    Capability,
)

NOW = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)
TWO_DAYS = 48 * 60 * 60

EXPECTED_STALE_SECONDS: dict[tuple[str, str], int] = {("garmin", "data"): TWO_DAYS}
EXPECTED_LABELS: dict[tuple[str, str], str] = {("garmin", "data"): "Garmin"}
EXPECTED_PROJECTION: list[tuple[str, str, str, bool]] = [
    ("garmin", "data", "Garmin", True),
]


def _empty_database() -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript(
        """
        CREATE TABLE provider_refresh_history (
            id TEXT PRIMARY KEY, provider TEXT NOT NULL, area TEXT NOT NULL,
            started_at TEXT NOT NULL, finished_at TEXT, phase TEXT,
            status TEXT NOT NULL, error_code TEXT
        );
        CREATE TABLE sync_jobs (
            id TEXT PRIMARY KEY, provider TEXT NOT NULL, type TEXT NOT NULL,
            status TEXT NOT NULL, available_at TEXT
        );
        """
    )
    return db


class DefaultDescriptorTests(unittest.TestCase):
    def test_stale_seconds_follow_the_table(self) -> None:
        self.assertEqual(EXPECTED_STALE_SECONDS, PROVIDER_REFRESH_STALE_SECONDS)

    def test_labels_follow_the_table(self) -> None:
        self.assertEqual(EXPECTED_LABELS, PROVIDER_REFRESH_LABELS)

    def test_garmin_is_the_only_sync_provider(self) -> None:
        self.assertEqual(("garmin",), DEFAULT_PROVIDER_REGISTRY.ids())
        self.assertEqual(
            tuple(
                (provider_id, area.area)
                for provider_id, area in DEFAULT_PROVIDER_REGISTRY.freshness_areas()
            ),
            tuple(EXPECTED_LABELS),
        )

    def test_projection_order_labels_and_read_only(self) -> None:
        db = _empty_database()
        self.addCleanup(db.close)
        result = provider_freshness_state(
            db,
            config=make_config(),
            get_value=lambda key: None,
            profile={},
            garmin_has_core_error=False,
            garmin_tokenstore_exists=False,
            now=NOW,
        )
        self.assertEqual(
            EXPECTED_PROJECTION,
            [
                (row["provider"], row["area"], row["label"], row["read_only"])
                for row in result
            ],
        )

    def test_every_area_is_read_only(self) -> None:
        # Pacecraft writes nothing to a sync provider's training data (#4866).
        writable = [
            (provider_id, area.area)
            for provider_id, area in DEFAULT_PROVIDER_REGISTRY.freshness_areas()
            if not area.read_only
        ]
        self.assertEqual([], writable)

    def test_max_sync_days_follow_the_window_rule(self) -> None:
        for provider_id in ("garmin", "unknown"):
            with self.subTest(provider_id=provider_id):
                self.assertEqual(
                    90, DEFAULT_PROVIDER_REGISTRY.max_sync_days(provider_id)
                )

    def test_accepts_sync_days_within_limit_or_whole_history(self) -> None:
        cases = {
            ("garmin", 1): True,
            ("garmin", 90): True,
            ("garmin", 91): False,
            ("garmin", 0): False,
            ("garmin", -2): False,
            ("garmin", -1): True,
        }
        for (provider_id, days), expected in cases.items():
            with self.subTest(provider_id=provider_id, days=days):
                self.assertEqual(
                    expected,
                    DEFAULT_PROVIDER_REGISTRY.accepts_sync_days(provider_id, days, -1),
                )

    def test_capabilities_are_assigned_per_provider(self) -> None:
        registry = DEFAULT_PROVIDER_REGISTRY
        for capability in (
            Capability.ACTIVITIES,
            Capability.DAILY_HEALTH,
            Capability.BODY,
        ):
            with self.subTest(capability=capability):
                self.assertEqual(("garmin",), registry.ids_with(capability))

    def test_registry_exposes_default_descriptors_unchanged(self) -> None:
        self.assertEqual(DEFAULT_PROVIDER_DESCRIPTORS, DEFAULT_PROVIDER_REGISTRY.all())

    def test_default_descriptors_are_frozen(self) -> None:
        descriptor = DEFAULT_PROVIDER_REGISTRY.get("garmin")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            descriptor.max_sync_days = 1  # type: ignore[misc]

    def test_table_entries_are_unique_and_consistent(self) -> None:
        # The table is fixed data; this replaces the former runtime validation.
        table = DEFAULT_PROVIDER_DESCRIPTORS
        ids = [entry.provider_id for entry in table]
        areas = [(e.provider_id, a.area) for e in table for a in e.freshness_areas]
        routes = [e.manual_sync.path for e in table if e.manual_sync is not None]
        routes += [e.full_resync_path for e in table if e.full_resync_path]
        for values in (ids, areas, routes):
            self.assertEqual(len(values), len(set(values)), values)
        self.assertTrue(all(route.startswith("/") for route in routes), routes)
        for entry in table:
            with self.subTest(provider=entry.provider_id):
                self.assertLessEqual(entry.default_sync_days or 0, entry.max_sync_days)


class RegistryLookupTests(unittest.TestCase):
    def test_unknown_provider_lookup_raises_key_error(self) -> None:
        with self.assertRaises(KeyError):
            DEFAULT_PROVIDER_REGISTRY.get("unknown")

    def test_retired_providers_are_unknown(self) -> None:
        for provider_id in ("intervals", "wahoo", "weather", "calendar"):
            with (
                self.subTest(provider_id=provider_id),
                self.assertRaises(KeyError),
            ):
                DEFAULT_PROVIDER_REGISTRY.get(provider_id)

    def test_unknown_provider_uses_sync_window_default(self) -> None:
        self.assertEqual(90, DEFAULT_PROVIDER_REGISTRY.max_sync_days("unknown"))
        self.assertEqual(7, DEFAULT_PROVIDER_REGISTRY.max_sync_days("unknown", 7))

    def test_non_text_provider_identifier_uses_default_instead_of_raising(self) -> None:
        self.assertEqual(
            90,
            DEFAULT_PROVIDER_REGISTRY.max_sync_days(["garmin"]),  # type: ignore[arg-type]
        )


GARMIN_JOB_TYPES = frozenset({"refresh", "historical_backfill", "wellness_backfill"})
GARMIN_NOT_CONFIGURED_MESSAGE = (
    "Garmin ist nicht eingerichtet. Unter Mehr → Anbindungen bei Garmin anmelden "
    "oder einen Schlüssel der Garmin Personal API hinterlegen."
)


class OrchestrationTests(unittest.TestCase):
    def test_garmin_supports_every_job_type_and_no_other_provider_does(self) -> None:
        self.assertEqual(JOB_TYPES, GARMIN_JOB_TYPES)
        for job_type in sorted(JOB_TYPES):
            with self.subTest(job_type=job_type):
                self.assertTrue(
                    DEFAULT_PROVIDER_REGISTRY.supports_job("garmin", job_type)
                )
                self.assertFalse(
                    DEFAULT_PROVIDER_REGISTRY.supports_job("wahoo", job_type)
                )

    def test_unknown_provider_or_job_type_is_not_supported(self) -> None:
        self.assertFalse(DEFAULT_PROVIDER_REGISTRY.supports_job("unknown", "refresh"))
        self.assertFalse(DEFAULT_PROVIDER_REGISTRY.supports_job("garmin", "nope"))
        non_text_id: Any = ["garmin"]
        self.assertFalse(DEFAULT_PROVIDER_REGISTRY.supports_job(non_text_id, "refresh"))
        non_text_job: Any = ["refresh"]
        self.assertFalse(DEFAULT_PROVIDER_REGISTRY.supports_job("garmin", non_text_job))

    def test_refresh_fields_are_garmins_refresh_job_fields(self) -> None:
        self.assertEqual(
            frozenset({"days", "reason", "end_date"}),
            DEFAULT_PROVIDER_REGISTRY.refresh_fields("garmin"),
        )
        with self.assertRaises(KeyError):
            DEFAULT_PROVIDER_REGISTRY.refresh_fields("unknown")

    def test_sync_period_defaults_match_server_table(self) -> None:
        self.assertEqual(
            {"garmin": 84}, DEFAULT_PROVIDER_REGISTRY.sync_period_defaults()
        )

    def test_scheduler_orders_name_garmin_alone(self) -> None:
        self.assertEqual(("garmin",), DEFAULT_PROVIDER_REGISTRY.daily_order())
        self.assertEqual(("garmin",), DEFAULT_PROVIDER_REGISTRY.startup_order())
        self.assertEqual(
            frozenset({"garmin"}), DEFAULT_PROVIDER_REGISTRY.daily_marker_ids()
        )

    def test_garmin_is_the_one_coach_refresh_target_and_waits_for_completion(
        self,
    ) -> None:
        self.assertEqual(("garmin",), DEFAULT_PROVIDER_REGISTRY.coach_refresh_targets())
        self.assertTrue(
            DEFAULT_PROVIDER_REGISTRY.get("garmin").coach_waits_for_completion
        )

    def test_manual_and_full_resync_routes_name_garmin_alone(self) -> None:
        self.assertEqual(
            (("/api/garmin/sync", "garmin"),), DEFAULT_PROVIDER_REGISTRY.manual_routes()
        )
        self.assertEqual(
            (("/api/garmin/full-resync", "garmin"),),
            DEFAULT_PROVIDER_REGISTRY.full_resync_routes(),
        )

    def test_manual_route_payload_matches_the_sync_command_builder(self) -> None:
        route = DEFAULT_PROVIDER_REGISTRY.get("garmin").manual_sync
        assert route is not None
        self.assertTrue(route.uses_sync_period)
        self.assertEqual((("reason", "manual"),), route.payload)

    def test_not_configured_message_is_garmins(self) -> None:
        self.assertEqual(
            GARMIN_NOT_CONFIGURED_MESSAGE,
            DEFAULT_PROVIDER_REGISTRY.get("garmin").not_configured_message,
        )
        self.assertEqual(
            GARMIN_NOT_CONFIGURED_MESSAGE, PROVIDER_NOT_CONFIGURED_MESSAGES["garmin"]
        )

    def test_period_error_message_names_the_provider_window(self) -> None:
        self.assertEqual(
            "Der Zeitraum für garmin muss -1 oder zwischen 1 und 90 Tagen liegen.",
            DEFAULT_PROVIDER_REGISTRY.period_error_message("garmin"),
        )


class UnknownProviderTests(unittest.TestCase):
    def test_period_message_for_unknown_provider_uses_default_window(self) -> None:
        self.assertEqual(
            "Der Zeitraum für unknown muss -1 oder zwischen 1 und 90 Tagen liegen.",
            DEFAULT_PROVIDER_REGISTRY.period_error_message("unknown"),
        )


if __name__ == "__main__":
    unittest.main()
