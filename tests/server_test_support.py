"""Safe shared application setup for server integration tests."""

from __future__ import annotations

import importlib
import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import replace
from functools import partial
from pathlib import Path
from unittest.mock import patch

from support import (
    VIOLATIONS,
    create_test_session,  # noqa: F401 - compatibility export for tests
    reset_application_state,
)

# Give the application deterministic, fake configuration before importing it.
# A server imported earlier already built its configuration without these
# values, for the whole test process (#2789).
_early = sys.modules.get("server")
if _early and _early.ENV_CONFIG.intervals_api_key != "test-intervals-key":
    raise RuntimeError("import server through server_test_support only")
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="intervals-coach-test-")
os.environ.update(
    {
        "INTERVALS_API_KEY": "test-intervals-key",
        "INTERVALS_ATHLETE_ID": "0",
        "GARMIN_EMAIL": "test-garmin@example.invalid",
        "GARMIN_PASSWORD": "test-garmin-password",
        "GARMINTOKENS": os.path.join(os.environ["DATA_DIR"], "garmin_tokens"),
        "GARMIN_FIXTURE_PATH": os.path.join(
            os.environ["DATA_DIR"], "missing-garmin-fixture.json"
        ),
        "CALENDAR_ICAL_URL": "https://calendar.example.invalid/feed.ics",
        "APP_PASSWORD": "test-password-123",
        "DATA_RETENTION_DAYS": "-1",
        "PORT": "8090",
        "COOKIE_SECURE": "false",
    }
)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# Not a static import: the selector would then tie every server test to the nutrition wiring.
nutrition_wiring = importlib.import_module("backend.nutrition.wiring")

_original_read_text = Path.read_text


def _isolated_read_text(path, *args, **kwargs):
    if path.name == ".env":
        return ""
    return _original_read_text(path, *args, **kwargs)


class _InertThread:
    """A thread that never starts: the app's background calendar refresh would read
    Intervals.icu with the fake key (the network guard refuses it, #4877); the
    calendar's own tests build `IntervalsCalendar` directly with their own factory."""

    def __init__(self, *args, **kwargs):
        pass

    def start(self):
        pass


patch.object(
    nutrition_wiring,
    "IntervalsCalendar",
    partial(nutrition_wiring.IntervalsCalendar, thread_factory=_InertThread),
).start()
with patch.object(Path, "read_text", _isolated_read_text):
    import server

from backend.sync import intervals_nutrition_push

# A delayed diagnostics write would outlive the test class and its temporary data.
server.DIAGNOSTIC_CAPTURE.close()
# A diary save would push to Intervals.icu (the fake key counts as configured) on a
# thread that outlives the test and reaches for the network (#4867); the push tests
# inject their own starter.
intervals_nutrition_push._run_in_background = lambda run: None

server.CONFIG_HOLDER.value = replace(
    server.CONFIG_HOLDER.value,
    garmin_email="",
    garmin_password="",
    garmin_fixture_path="",
    secure_cookies=False,
)
_BASE_LOGGER_LEVEL = server.LOGGER.level
_BASE_LOGGER_PROPAGATE = server.LOGGER.propagate
_BASE_LOGGER_DISABLED = server.LOGGER.disabled


class ServerTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        refused_before = len(VIOLATIONS)

        def no_network_call_was_refused():
            # A refusal inside a worker thread only prints there (#4877).
            if refused := VIOLATIONS[refused_before:]:
                raise AssertionError(f"Real network calls were refused: {refused}")

        cls.addClassCleanup(no_network_call_was_refused)
        cls._original_config = server.CONFIG_HOLDER.value
        cls._original_data_dir = server.DATA_DIR
        cls._original_db_path = server.DB_PATH
        cls._original_log_path = server.LOG_PATH
        server.CONFIG_HOLDER.value = replace(
            server.CONFIG_HOLDER.value, app_password=""
        )
        cls._template_dir = Path(
            tempfile.mkdtemp(prefix="intervals-coach-test-template-")
        )
        cls._class_data_dir = Path(
            tempfile.mkdtemp(prefix="intervals-coach-test-class-")
        )
        server.DATA_DIR = cls._template_dir
        server.DB_PATH = cls._template_dir / "intervals-coach.db"
        server.LOG_PATH = cls._template_dir / "intervals-coach.log"
        server.initialise_database()
        class_db_path = cls._class_data_dir / "intervals-coach.db"
        shutil.copy2(server.DB_PATH, class_db_path)
        server.DATA_DIR = cls._class_data_dir
        server.DB_PATH = class_db_path
        server.LOG_PATH = cls._class_data_dir / "intervals-coach.log"
        server.initialise_database()
        for handler in list(server.LOGGER.handlers):
            server.LOGGER.removeHandler(handler)
            handler.close()
        server.observability.configure_logging(
            server.LOGGER, server.DATA_DIR, server.LOG_PATH, server.REDACTOR
        )
        cls.addClassCleanup(cls._restore_test_config)

    @classmethod
    def _restore_test_config(cls):
        server.database_manager.reset()
        server.CONFIG_HOLDER.value = cls._original_config
        server.DATA_DIR = cls._original_data_dir
        server.DB_PATH = cls._original_db_path
        server.LOG_PATH = cls._original_log_path
        for handler in list(server.LOGGER.handlers):
            server.LOGGER.removeHandler(handler)
            handler.close()
        server.LOGGER.setLevel(_BASE_LOGGER_LEVEL)
        server.LOGGER.propagate = _BASE_LOGGER_PROPAGATE
        server.LOGGER.disabled = _BASE_LOGGER_DISABLED
        shutil.rmtree(cls._template_dir, ignore_errors=True)
        shutil.rmtree(cls._class_data_dir, ignore_errors=True)

    def setUp(self):
        reset_application_state(server)
