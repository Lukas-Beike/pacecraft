"""Focused contracts for the disposable standard demo fixture data shapes."""

import os
import sys
import unittest
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zoneinfo import ZoneInfo

from canonical_daily_health_support import mapped_expenditure

# Safe server setup first: temporary DATA_DIR, fake configuration, and no read of a real .env.
from server_test_support import server

from backend.db import garmin_store
from backend.http_api import auth as http_auth
from backend.providers import http as provider_http

# Importing the fixture rewrites os.environ and sys.path and replaces shared server
# callables. Capture those replacements, restore the process state at once, and let
# setUp re-apply the replacements for this module's tests only.
_SERVER_HOOKS = (
    (provider_http.JsonHttpClient, "request"),
    (server, "initialise_database"),
    (server, "HTTP_API"),
    (http_auth.RATE_LIMITER, "allow"),
)
with ExitStack() as stack:
    for target, attribute in _SERVER_HOOKS:
        stack.enter_context(patch.object(target, attribute, getattr(target, attribute)))
    stack.enter_context(patch.dict(os.environ))
    stack.enter_context(patch.object(sys, "path", list(sys.path)))
    from e2e import fixture_runtime

    _FIXTURE_HOOKS = [getattr(target, attribute) for target, attribute in _SERVER_HOOKS]


class FixtureImportIsolationTests(unittest.TestCase):
    """Outside StandardFixtureTestCase subclasses, the fixture replacements must not apply."""

    def test_fixture_hooks_and_environment_are_restored_after_import(self):
        for (target, attribute), fixture_value in zip(_SERVER_HOOKS, _FIXTURE_HOOKS):
            with self.subTest(attribute=attribute):
                self.assertIsNot(getattr(target, attribute), fixture_value)
        self.assertNotEqual(os.environ.get("DATA_DIR"), "/data/coach-fixture-data")
        # The fixture always allows logins; other modules need the real rate limiter.
        self.assertNotIn("allow", vars(http_auth.RATE_LIMITER))

    def test_runner_today_pins_the_athlete_day_and_keeps_the_time(self):
        # #3200: run_browser_tests.py --today sets FIXTURE_TODAY; without it nothing changes.
        clock = fixture_runtime.server.ATHLETE_CLOCK
        zone, real_now = ZoneInfo("Europe/Berlin"), datetime.now
        with patch.object(clock, "_now", real_now):
            with patch.dict(os.environ, {"FIXTURE_TODAY": ""}):
                fixture_runtime.pin_athlete_day()
                self.assertIs(clock._now, real_now)
            with patch.dict(os.environ, {"FIXTURE_TODAY": "2026-11-16"}):
                fixture_runtime.pin_athlete_day()
            pinned, real = clock._now(zone), datetime.now(zone)
        self.assertEqual(pinned.date(), date(2026, 11, 16))
        self.assertLess(
            abs(pinned.hour * 60 + pinned.minute - real.hour * 60 - real.minute), 2
        )
        self.assertEqual(pinned.tzinfo, zone)


class StandardFixtureTestCase(unittest.TestCase):
    """Applies the fixture replacements per test."""

    def setUp(self):
        self.today = date(2026, 10, 6)
        for (target, attribute), value in zip(_SERVER_HOOKS, _FIXTURE_HOOKS):
            patcher = patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @contextmanager
    def _temporary_fixture_database(self, prefix):
        server = fixture_runtime.server
        original = (
            server.CONFIG_HOLDER.value,
            server.DATA_DIR,
            server.DB_PATH,
            server.LOG_PATH,
        )
        with TemporaryDirectory(prefix=prefix) as directory:
            root = Path(directory)
            try:
                server.database_manager.reset()
                server.CONFIG_HOLDER.value = replace(
                    server.CONFIG_HOLDER.value, app_password=""
                )
                server.DATA_DIR = root
                server.DB_PATH = root / "fixture.db"
                server.LOG_PATH = root / "fixture.log"
                yield server
            finally:
                server.database_manager.reset()
                (
                    server.CONFIG_HOLDER.value,
                    server.DATA_DIR,
                    server.DB_PATH,
                    server.LOG_PATH,
                ) = original

    @staticmethod
    def _counts(server):
        with server.database_manager().unit_of_work() as db:
            return {
                "meals": db.execute(
                    "SELECT COUNT(*) AS count FROM nutrition_logs"
                ).fetchone()["count"],
                "templates": db.execute(
                    "SELECT COUNT(*) AS count FROM nutrition_templates"
                ).fetchone()["count"],
                "products": db.execute(
                    "SELECT COUNT(*) AS count FROM nutrition_products"
                ).fetchone()["count"],
                "garmin": len(garmin_store.read_view(db).get("daily_stats") or []),
                "version": server.KEY_VALUE_REPOSITORY.get(
                    db, "preview_demo_seed_version"
                ),
            }


class StandardFixtureDataTests(StandardFixtureTestCase):
    def test_daily_calories_have_measured_zero_values_and_today_provisional(self):
        garmin = fixture_runtime._fixture_demo_garmin(self.today)
        today = mapped_expenditure(
            garmin, self.today.isoformat(), self.today, strict=False
        )
        zero_day = mapped_expenditure(
            garmin,
            (self.today - timedelta(days=12)).isoformat(),
            self.today,
            strict=False,
        )

        self.assertTrue(today["provisional"])
        self.assertIsNotNone(today["active_kcal"])
        self.assertIsNotNone(today["resting_kcal"])
        self.assertIsNotNone(today["total_kcal"])
        self.assertEqual(today["projected_total_kcal"], 1548 + 420)
        self.assertIsNone(zero_day["projected_total_kcal"])
        # Canonical energy (#1415): a measured zero active energy is kept; zero
        # resting and total energy are implausible and rejected by the mapper.
        self.assertEqual(
            (zero_day["active_kcal"], zero_day["resting_kcal"], zero_day["total_kcal"]),
            (0, None, None),
        )

    def test_garmin_payload_holds_only_body_and_energy_sections(self):
        garmin = fixture_runtime._fixture_demo_garmin(self.today)
        self.assertEqual(
            {"weight", "daily_stats"},
            {key for key, value in garmin.items() if isinstance(value, list) and value},
        )
        self.assertEqual(len(garmin["daily_stats"]), 90)
        self.assertTrue(any(row.get("bodyFat") for row in garmin["weight"]))

    def test_demo_seed_populates_and_repeats_in_temporary_database(self):
        with self._temporary_fixture_database("fixture-demo-test-") as server:
            fixture_runtime.initialise_fixture()
            first = fixture_runtime.seed_preview_demo()
            seeded = self._counts(server)
            profile = server.ATHLETE_DATA.profile().get()
            repeated = fixture_runtime.seed_preview_demo()
            after_repeat = self._counts(server)

        self.assertEqual(first, {"ready": True})
        self.assertEqual(repeated, {"ready": True})
        self.assertEqual(seeded["version"], fixture_runtime.FIXTURE_DEMO_SEED_VERSION)
        self.assertEqual(seeded["meals"], 21)
        self.assertEqual(seeded["templates"], 1)
        self.assertEqual(seeded["products"], 3)
        self.assertGreater(seeded["garmin"], 0)
        self.assertEqual(profile["name"], "Demo-Athlet")
        self.assertEqual(str(profile["height_cm"]), "180")
        self.assertEqual(str(profile["sleep_target_hours"]), "8")
        self.assertEqual(after_repeat, seeded)

    def test_auto_seeded_restarts_keep_data_stable(self):
        with (
            self._temporary_fixture_database("fixture-restart-test-") as server,
            patch.dict("os.environ", {"FIXTURE_AUTO_SEED": "1"}),
        ):
            fixture_runtime.initialise_fixture()
            first = self._counts(server)
            fixture_runtime.initialise_fixture()
            restarted = self._counts(server)

        self.assertEqual(restarted, first)
        self.assertEqual(first["meals"], 21)

    def test_unseeded_start_stores_no_demo_data(self):
        with self._temporary_fixture_database("fixture-unseeded-test-") as server:
            with patch.dict("os.environ", {"FIXTURE_AUTO_SEED": "0"}):
                fixture_runtime.initialise_fixture()
            counts = self._counts(server)
        self.assertEqual((counts["meals"], counts["version"]), (0, None))


if __name__ == "__main__":
    unittest.main()
