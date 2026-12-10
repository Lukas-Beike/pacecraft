from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import Any

from support import make_config, temp_database

from backend.canonical.vocabulary import GARMIN_ID
from backend.config import Config
from backend.db import row_factory
from backend.db.repositories import KeyValueRepository
from backend.sync.freshness import provider_freshness_state
from backend.sync.freshness_sources import (
    DEFAULT_FRESHNESS_SOURCES,
    GARMIN_CORE_ERROR_SIGNAL,
    GARMIN_TOKENSTORE_SIGNAL,
    FreshnessInputs,
)
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY

NOW = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)
GARMIN_AT_KEY = "last_garmin_sync_at"
TABLE_AREAS = DEFAULT_PROVIDER_REGISTRY.freshness_areas()


def _inputs(
    *,
    config: Config | None = None,
    values: dict[str, Any] | None = None,
    profile: dict[str, Any] | None = None,
    signals: dict[str, Any] | None = None,
) -> FreshnessInputs:
    merged_signals: dict[str, Any] = {
        GARMIN_CORE_ERROR_SIGNAL: False,
        GARMIN_TOKENSTORE_SIGNAL: False,
    }
    merged_signals.update(signals or {})
    stored = dict(values or {})
    return FreshnessInputs(
        config=make_config() if config is None else config,
        get_value=stored.get,
        profile=dict(profile or {}),
        signals=merged_signals,
    )


class DefaultFreshnessSourceTests(unittest.TestCase):
    def test_sources_cover_exactly_the_registry_freshness_areas(self) -> None:
        declared = {
            (provider_id, area.area)
            for provider_id, area in DEFAULT_PROVIDER_REGISTRY.freshness_areas()
        }
        bound = {
            (provider_id, area)
            for provider_id, areas in DEFAULT_FRESHNESS_SOURCES.items()
            for area in areas
        }
        self.assertEqual(bound, declared)
        self.assertIsInstance(DEFAULT_FRESHNESS_SOURCES, MappingProxyType)

    def test_garmin_is_configured_by_any_single_credential_source(self) -> None:
        source = DEFAULT_FRESHNESS_SOURCES[GARMIN_ID]["data"]
        cases: tuple[tuple[Config, dict[str, bool], bool], ...] = (
            (make_config(garmin_fixture_path="fixture"), {}, True),
            (make_config(garmin_email="athlete@example.test"), {}, True),
            (make_config(), {GARMIN_TOKENSTORE_SIGNAL: True}, True),
            (make_config(), {}, False),
        )
        for config, signals, expected in cases:
            with self.subTest(config=config, signals=signals):
                self.assertIs(
                    source.configured(_inputs(config=config, signals=signals)),
                    expected,
                )

    def test_garmin_fallbacks_read_last_sync_and_core_error_signal(self) -> None:
        source = DEFAULT_FRESHNESS_SOURCES[GARMIN_ID]["data"]
        inputs = _inputs(
            values={
                "last_garmin_sync_at": "2026-09-15T10:00:00+00:00",
                "last_garmin_error": "not-the-fallback",
            },
            signals={GARMIN_CORE_ERROR_SIGNAL: True},
        )
        self.assertEqual(source.fallback_at(inputs), "2026-09-15T10:00:00+00:00")
        self.assertIs(source.fallback_error(inputs), True)

    def test_garmin_reads_missing_signals_as_absent_instead_of_raising(self) -> None:
        source = DEFAULT_FRESHNESS_SOURCES[GARMIN_ID]["data"]
        bare = FreshnessInputs(
            config=make_config(),
            get_value=lambda key: None,
            profile={},
            signals={},
        )
        self.assertFalse(source.configured(bare))
        self.assertIs(source.fallback_error(bare), False)


class _DatabaseCase(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(
            self, "freshness-sources.sqlite", row_factory=row_factory, schema=True
        )
        self.key_values = KeyValueRepository(lambda: NOW.isoformat())

    def set_values(self, **values: str) -> None:
        with self.manager.unit_of_work() as db:
            for key, value in values.items():
                self.key_values.set(db, key, value)


class FreshnessProjectionTests(_DatabaseCase):
    def _project(self, **config: str) -> dict[tuple[str, str], dict[str, Any]]:
        with self.manager.unit_of_work() as db:
            items = provider_freshness_state(
                db,
                config=make_config(**config),
                get_value=lambda key: self.key_values.get(db, key),
                profile={},
                garmin_has_core_error=False,
                garmin_tokenstore_exists=False,
                now=NOW,
            )
        return {(item["provider"], item["area"]): item for item in items}

    def test_projection_lists_every_table_area_in_table_order(self) -> None:
        self.assertEqual(
            [(provider, area.area) for provider, area in TABLE_AREAS],
            list(self._project()),
        )

    def _garmin(self, configured: bool = True) -> dict[str, Any]:
        config = {"garmin_email": "athlete@example.test"} if configured else {}
        return self._project(**config)[GARMIN_ID, "data"]

    def test_the_garmin_area_carries_label_read_only_flag_and_its_stale_threshold(
        self,
    ) -> None:
        threshold = timedelta(hours=48)
        cases = (
            (NOW - threshold + timedelta(hours=1), "fresh", False),
            (NOW - threshold, "fresh", False),
            (NOW - threshold - timedelta(hours=1), "stale", True),
        )
        for last_sync, state, stale in cases:
            with self.subTest(state=state):
                self.set_values(**{GARMIN_AT_KEY: last_sync.isoformat()})
                item = self._garmin()
                self.assertEqual(item["label"], "Garmin")
                self.assertTrue(item["read_only"])
                self.assertTrue(item["configured"])
                self.assertEqual(item["state"], state)
                self.assertIs(item["stale"], stale)
                self.assertEqual(item["last_success_at"], last_sync.isoformat())
                self.assertTrue(item["has_last_good"])

    def test_an_unconfigured_garmin_is_not_configured(self) -> None:
        unconfigured = self._garmin(configured=False)
        self.assertFalse(unconfigured["configured"])
        self.assertEqual(unconfigured["state"], "not_configured")


if __name__ == "__main__":
    unittest.main()
