"""scripts/native_fixture.py: selection, environment and PID-scoped stop; nothing real runs."""

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import native_fixture


def args(*extra):
    return native_fixture.parse(list(extra))


def spec_path(name):
    return native_fixture.ROOT / "e2e" / name


class NativeFixtureTests(unittest.TestCase):
    def test_fixture_env_is_unseeded_and_ignores_inherited_settings(self):
        inherited = {
            "FIXTURE_AUTO_SEED": "1",
            "E2E_TODAY": "2020-01-01",
            "WAHOO_CLIENT_SECRET": "host-secret",
            "BACKUP_DIR": "/host/backups",
            "TZ": "UTC",
        }
        with mock.patch.dict(os.environ, inherited):
            env = native_fixture.fixture_env(
                Path("/s/coach-fixture-data"), 1234, False, None
            )
            browser = native_fixture.browser_env(1234, Path("/s"), None)
        self.assertEqual(env["AI_COACH_DISPOSABLE_FIXTURE"], "1")
        self.assertEqual(env["PORT"], "1234")
        self.assertEqual(env["FIXTURE_DATA_DIR"], "/s/coach-fixture-data")
        self.assertEqual(env["BACKUP_DIR"], "/s/backups")
        self.assertNotIn("FIXTURE_AUTO_SEED", env)
        self.assertNotIn("E2E_TODAY", env)
        self.assertEqual(env["TZ"], "UTC")
        for name in ("WAHOO_CLIENT_SECRET", "BACKUP_DIR"):
            self.assertNotEqual(browser.get(name), inherited[name])
        self.assertNotIn("WAHOO_CLIENT_SECRET", env)
        self.assertNotIn("E2E_TODAY", browser)
        self.assertEqual(browser["E2E_BASE_URL"], "http://127.0.0.1:1234")
        self.assertEqual(browser["E2E_AUTH_STATE_PATH"], "/s/state.json")

    def test_seed_and_today_are_opt_in_and_reach_both_sides(self):
        chosen = args("--seed", "--today", "2026-12-02")
        env = native_fixture.fixture_env(
            Path("/s/coach-fixture-data"), 1, chosen.seed, chosen.today
        )
        self.assertEqual(env["FIXTURE_AUTO_SEED"], "1")
        self.assertEqual(env["FIXTURE_TODAY"], "2026-12-02")
        browser = native_fixture.browser_env(1, Path("/s"), chosen.today)
        self.assertEqual(browser["E2E_TODAY"], "2026-12-02")
        self.assertEqual(chosen.today, date(2026, 12, 2))

    def test_a_pinned_day_reaches_only_specs_that_move_the_browser_clock(self):
        day = date(2026, 12, 2)
        with redirect_stdout(io.StringIO()):
            energy, toast = spec_path("energy.spec.js"), spec_path("toast.spec.js")
            self.assertEqual(native_fixture.pinned_day(energy, day), day)
            self.assertIsNone(native_fixture.pinned_day(toast, day))
            self.assertIsNone(native_fixture.pinned_day(toast, None))

    def test_only_existing_e2e_specs_are_accepted(self):
        for bad in ("e2e/missing.spec.js", "../e2e/toast.spec.js", "scripts/x.py"):
            with (
                self.subTest(bad),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit),
            ):
                args("--spec", bad)
        chosen = args("--spec", "e2e/toast.spec.js", "--spec", "e2e/toast.spec.js")
        self.assertEqual(chosen.spec, ["e2e/toast.spec.js"])
        refused = io.StringIO()
        with redirect_stderr(refused), self.assertRaises(SystemExit):
            args("--changed", "--base=--upload-pack=x")
        self.assertIn("not a git ref", refused.getvalue())

    def test_changed_lists_only_changed_existing_specs(self):
        def run(argv, **_):
            outputs = {
                "merge-base": "abc\n",
                "diff": "e2e/toast.spec.js\ne2e/gone.spec.js\npublic/app.js\n",
                "ls-files": "e2e/offline-errors.spec.js\n",
            }
            return subprocess.CompletedProcess(argv, 0, outputs[argv[1]], "")

        with mock.patch.object(native_fixture.subprocess, "run", run):
            self.assertEqual(
                native_fixture.changed_specs("origin/develop"),
                ["e2e/offline-errors.spec.js", "e2e/toast.spec.js"],
            )

    def test_a_signal_while_the_fixture_starts_still_stops_it(self):
        proc = mock.Mock(pid=4242, **{"poll.return_value": None})
        with (
            tempfile.TemporaryDirectory() as scratch,
            mock.patch.object(native_fixture.subprocess, "Popen", return_value=proc),
            mock.patch.object(
                native_fixture, "wait_ready", side_effect=SystemExit(143)
            ),
            mock.patch.object(native_fixture.signal, "signal"),
            redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            real_start = native_fixture.start_fixture

            def run_spec(name, spec, chosen):
                real_start(False, Path(scratch), None)

            with mock.patch.object(native_fixture, "run_spec", run_spec):
                native_fixture.main(["--spec", "e2e/toast.spec.js"])
        proc.terminate.assert_called_once_with()
        self.assertEqual(native_fixture.LIVE, [])

    def test_a_fixture_that_does_not_start_fails_its_spec_and_the_run_continues(self):
        failing = mock.Mock(side_effect=native_fixture.FixtureStartError("log tail"))
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(native_fixture, "start_fixture", failing),
            mock.patch.object(native_fixture.signal, "signal"),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = native_fixture.main(
                ["--spec", "e2e/toast.spec.js", "--spec", "e2e/history-undo.spec.js"]
            )
        self.assertEqual(code, 1)
        self.assertEqual(failing.call_count, 2)
        self.assertIn("FAILED desktop: e2e/toast.spec.js", out.getvalue())
        self.assertIn("FAILED desktop: e2e/history-undo.spec.js", out.getvalue())
        self.assertIn("log tail", err.getvalue())

    def test_stop_ends_only_the_process_it_was_given(self):
        running = mock.Mock(**{"poll.return_value": None})
        native_fixture.stop(running)
        running.terminate.assert_called_once_with()
        running.kill.assert_not_called()
        exited = mock.Mock(**{"poll.return_value": 0})
        native_fixture.stop(exited)
        exited.terminate.assert_not_called()
        stuck = mock.Mock(**{"poll.return_value": None})
        stuck.wait.side_effect = [subprocess.TimeoutExpired("x", 10), 0]
        native_fixture.stop(stuck)
        stuck.kill.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
