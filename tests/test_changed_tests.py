"""Changed-test selection: affected modules in, unrelated modules out."""

import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import changed_tests

FILES = {
    "server.py": "import backend.app.wiring\nimport backend.http_api.routes\n",
    "README.md": "",
    "backend/__init__.py": "",
    "backend/app/__init__.py": "",
    "backend/app/wiring.py": "from . import engine\n",
    "backend/app/engine.py": "DATA = 'data.json'\n",
    "backend/app/data.json": "{}",
    "backend/http_api/__init__.py": "",
    "backend/http_api/routes.py": "",
    "backend/other.py": "VALUE = 2\n",
    "public/app.js": "",
    "tools/__init__.py": "",
    "tools/helper.py": "",
    "tests/fake_support.py": "from backend.app.engine import DATA\n",
    "tests/test_engine.py": "from backend.app.engine import DATA\n",
    "tests/test_via_support.py": "import fake_support\n",
    "tests/test_other.py": "from backend import other\n",
    "tests/test_app_wide.py": "import server\n",
    "tests/test_patch.py": "PATCH = 'backend.other.VALUE'\n",
    "tests/test_frontend_text.py": "ASSET = 'public/app.js'\n",
    "tests/test_scan.py": "from pathlib import Path\n"
    "FILES = Path('backend').rglob('*.py')\n",
    "tests/test_named_dir.py": "NAME = 'backend'\n",
    # A variable named like a scanning function is no scan (#3727).
    "tests/test_named_walk.py": "walk = None\nNAME = 'vendor'\n",
    "tests/test_os_walk.py": "import os\nNAME = 'vendor'\nFILES = os.walk(NAME)\n",
    "tests/test_bare_listdir.py": "from os import listdir\n"
    "NAME = 'vendor'\nFILES = listdir(NAME)\n",
    "tests/test_aliased_glob.py": "from glob import glob as g\n"
    "NAME = 'vendor'\nFILES = g(NAME + '/*')\n",
    "tests/test_docs.py": "DOC = 'README.md'\n",
    "tests/test_tool.py": "from tools import helper\n",
    "tests/test_lazy.py": "def load():\n    from backend.app import old\n",
    "tests/fixtures/providers/demo/day.json": "{}",
    "tests/fixtures/other.json": "{}",
    "tests/fixtures/golden/chart.txt": "",
    "tests/fixture_loader.py": "from pathlib import Path\n"
    "ROOT = Path(__file__).parent / 'fixtures' / 'providers'\n",
    "tests/test_fixture_reader.py": "import fixture_loader\n",
    "tests/test_baseline.py": "BASELINE = 'tests/fixtures/other.json'\n",
    "tests/test_fixture_scan.py": "from pathlib import Path\n"
    "FILES = Path('tests/fixtures').rglob('*')\n",
    "tests/fixture_walker.py": "import os\ndef names(root):\n    return os.listdir(root)\n",
    "tests/test_fixture_helper_scan.py": "import fixture_walker\nROOT = 'tests/fixtures'\n",
    "tests/test_prose.py": "NOTE = 'Shared fixtures for this test.'\n",
    # Names its roots only through globs, like test_source_encoding (#2887).
    "tests/test_glob_scan.py": "from pathlib import Path\n"
    "FILES = [Path('.').glob(g) for g in ('backend/**/*.py', 'public/**/*.js')]\n",
    "tests/test_line_endings.py": "",
    "tests/test_ai_docs_contract.py": "",
}
# Repository-wide checks every changed path selects (#2502).
REPOSITORY_WIDE = {"test_line_endings", "test_ai_docs_contract"}


def _write_tree(root: Path) -> None:
    for relative, text in FILES.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _isolate_git_config(case: unittest.TestCase) -> None:
    """Keep global signing, hooks, and templates out of temporary repositories."""
    patcher = mock.patch.dict(
        os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    )
    patcher.start()
    case.addCleanup(patcher.stop)


class SelectModulesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        _write_tree(self.root)

    def select(self, *paths):
        modules, _reason = changed_tests.select_modules(list(paths), self.root)
        return modules

    def test_a_changed_frontend_file_names_the_node_tests_that_load_it(self):
        # #3496: #3483 broke six card tests that extract from nutrition.js, and
        # the Python selection never ran them.
        tests = self.root / "tests"
        (tests / "card.test.cjs").write_text(
            'extractFunctions("nutrition.js", ["nutritionCard"]);', "utf-8"
        )
        (tests / "chart.test.cjs").write_text(
            'extractFunctions("analysis.js", ["energyTable"]);', "utf-8"
        )
        # Gitar #3501: a test may require the file by its path.
        (tests / "format.test.cjs").write_text(
            'const f = require("../public/nutrition.js");', "utf-8"
        )
        self.assertEqual(
            ["tests/card.test.cjs", "tests/format.test.cjs"],
            changed_tests.node_tests(["public/nutrition.js"], self.root),
        )
        self.assertEqual(
            [], changed_tests.node_tests(["public/styles.css", "README.md"], self.root)
        )

    def test_a_changed_backend_module_selects_the_cheap_backend_guards(self):
        # #4706: a package cycle and a method card's pin failed only in CI, since
        # no test imports the module that broke them.
        guards = {"test_backend_layer_contracts", "test_performance_method_cards"}
        for name in guards:
            (self.root / "tests" / f"{name}.py").write_text("", encoding="utf-8")
        for path in ("backend/other.py", "backend/app/engine.py"):
            with self.subTest(path=path):
                modules = self.select(path)
                self.assertLessEqual(guards, set(modules))
                self.assertEqual(
                    {modules[name] for name in guards}, {"guards every backend module"}
                )
        # Only backend Python counts: not data, tools, docs or tests.
        for path in ("backend/app/data.json", "tools/helper.py", "README.md"):
            with self.subTest(path=path):
                self.assertFalse(guards & set(self.select(path)))

    def test_transitive_imports_and_support_modules_select_importers(self):
        self.assertEqual(
            set(self.select("backend/app/engine.py")),
            {"test_engine", "test_via_support", "test_scan", "test_glob_scan"}
            | REPOSITORY_WIDE,
        )

    def test_app_wide_tests_need_a_composition_root_change(self):
        self.assertNotIn("test_app_wide", self.select("backend/app/wiring.py"))
        self.assertIn("test_app_wide", self.select("server.py"))
        self.assertIn("test_app_wide", self.select("backend/http_api/routes.py"))

    def test_package_init_runs_for_every_submodule_import(self):
        self.assertIn("test_engine", self.select("backend/app/__init__.py"))

    def test_data_file_selects_tests_of_the_module_that_names_it(self):
        self.assertIn("test_engine", self.select("backend/app/data.json"))

    def test_deleted_module_selects_its_lazy_importers(self):
        self.assertEqual(
            set(self.select("backend/app/old.py")),
            {"test_lazy", "test_scan", "test_glob_scan"} | REPOSITORY_WIDE,
        )

    def test_root_documents_and_tool_modules_select_their_tests(self):
        self.assertEqual(set(self.select("README.md")), {"test_docs"} | REPOSITORY_WIDE)
        self.assertEqual(
            set(self.select("tools/helper.py")), {"test_tool"} | REPOSITORY_WIDE
        )

    def test_literals_select_patch_targets_and_named_paths(self):
        self.assertEqual(
            set(self.select("backend/other.py")),
            {"test_other", "test_patch", "test_scan", "test_glob_scan"}
            | REPOSITORY_WIDE,
        )
        self.assertEqual(
            set(self.select("public/app.js")),
            {"test_frontend_text", "test_glob_scan"} | REPOSITORY_WIDE,
        )

    def test_bare_directory_name_counts_only_in_a_scanning_module(self):
        selected = self.select("backend/app/engine.py")
        self.assertIn("test_scan", selected)
        self.assertNotIn("test_named_dir", selected)
        # #3727: only a call scans; a name that matches a scanning function does not.
        vendor = self.select("vendor/notes.txt")
        self.assertIn("test_os_walk", vendor)
        self.assertIn("test_bare_listdir", vendor)
        self.assertIn("test_aliased_glob", vendor)
        self.assertNotIn("test_named_walk", vendor)

    def test_changed_test_selects_itself_and_unrelated_paths_only_repo_checks(self):
        self.assertEqual(
            set(self.select("tests/test_other.py")), {"test_other"} | REPOSITORY_WIDE
        )
        # A CRLF line or a renamed link target can fail them from any path.
        self.assertEqual(set(self.select("docs/notes.md")), REPOSITORY_WIDE)
        self.assertEqual(self.select(), {})

    def test_heavy_tooling_modules_run_only_when_their_inputs_change(self):
        skips = changed_tests.heavy_skips(["backend/sync/garmin.py"])
        self.assertEqual(set(skips), set(changed_tests.HEAVY_MODULES))
        self.assertIn("CI runs it", skips["test_ci_contracts"])
        self.assertNotIn(
            "test_ci_contracts",
            changed_tests.heavy_skips([".github/workflows/publish-container.yml"]),
        )
        self.assertNotIn(
            "test_fixture_standard_data",
            changed_tests.heavy_skips(["e2e/fixture_runtime.py"]),
        )

    def test_fixture_selects_modules_naming_the_fixtures_directory(self):
        # Loaders build fixture paths from parts, so the directory segment counts
        # wherever it appears; prose does not, and the repository-wide check runs.
        # A fixture in a subdirectory needs that segment too, or a scan (#2516).
        # A scan in an imported helper counts too, and a top-level fixture keeps the
        # broad rule when it changes together with a subdirectory one.
        scanners = {"test_fixture_scan", "test_fixture_helper_scan"}
        everyone = {"test_fixture_reader", "test_baseline"} | scanners
        for fixtures, expected in (
            (
                ("tests/fixtures/providers/demo/day.json",),
                {"test_fixture_reader"} | scanners,
            ),
            (("tests/fixtures/other.json",), everyone),
            (("tests/fixtures/golden/chart.txt",), scanners),
            (
                ("tests/fixtures/other.json", "tests/fixtures/golden/chart.txt"),
                everyone,
            ),
        ):
            with self.subTest(fixtures=fixtures):
                self.assertEqual(
                    set(self.select(*fixtures)), expected | REPOSITORY_WIDE
                )

    def test_full_suite_paths_and_unparsable_sources_select_everything(self):
        modules, reason = changed_tests.select_modules(
            ["backend/db/migrations.py"], self.root
        )
        self.assertIsNone(modules)
        self.assertIn("backend/db/migrations.py", reason)
        (self.root / "tests/test_broken.py").write_text("def (:\n", encoding="utf-8")
        self.assertIsNone(self.select("backend/other.py"))

    def test_full_suite_paths_name_existing_repository_paths(self):
        root = changed_tests.ROOT
        for module in changed_tests.REPOSITORY_WIDE:
            with self.subTest(module=module):
                self.assertTrue((root / "tests" / f"{module}.py").is_file(), module)
        for prefix in changed_tests.FULL_SUITE_PATHS:
            with self.subTest(prefix=prefix):
                self.assertTrue(
                    (root / prefix).exists() or list(root.glob(prefix + "*")), prefix
                )

    def test_a_selection_covering_most_modules_falls_back_with_a_reason(self):
        with mock.patch.object(changed_tests, "FULL_SUITE_SHARE", 0.01):
            modules, reason = changed_tests.select_modules(
                ["backend/other.py"], self.root
            )
        self.assertIsNone(modules)
        # The reason names the changed path behind the fallback (#3924).
        self.assertRegex(
            reason,
            r"^\d+ of \d+ test modules affected, most through backend/other\.py; "
            r"full suite$",
        )

    def test_canonical_and_store_changes_select_focused_modules(self):
        for path, module in (
            ("backend/db/garmin_activity_store.py", "test_energy_inputs"),
            ("backend/nutrition/training_calendar.py", "test_training_calendar"),
        ):
            with self.subTest(path=path):
                modules, _reason = changed_tests.select_modules([path])
                self.assertIsNotNone(modules)
                self.assertIn(module, modules)

    def test_a_diagnostics_producer_change_selects_the_prod_leaf_check(self):
        # #4557: test_prod_checks reaches the producers only through
        # server.DIAGNOSTICS, so #4544's new energy leaves passed locally.
        for path in (
            "backend/nutrition/energy_view.py",
            "backend/nutrition/wiring.py",
            "backend/diagnostics/report.py",
            "backend/sync/wahoo_weight_push.py",
            "backend/sync/garmin_change_check.py",
            "backend/nutrition/sync_status.py",
            "backend/coach/mcp_writes.py",
        ):
            with self.subTest(path=path):
                modules, _reason = changed_tests.select_modules([path])
                self.assertIsNotNone(modules)
                self.assertIn("test_prod_checks", modules)

    def test_the_quality_baseline_selects_its_readers_not_every_fixture_reader(self):
        # #4559: the fixtures-wide rule selected 286 modules for this one file.
        baseline = "tests/fixtures/quality_baseline.json"
        modules, _reason = changed_tests.select_modules([baseline])
        self.assertIsNotNone(modules)
        self.assertIn("test_quality_baseline", modules)
        # check_changed.py names it; its test reads the baselined files.
        self.assertIn("test_check_changed", modules)
        self.assertNotIn("test_coach_dialogue", modules)
        self.assertLess(len(modules), 20)

    def test_a_daily_health_kind_change_selects_the_tests_counting_its_reads(self):
        # #3592: these modules count one read per daily-health kind; the services
        # they build import the module, so the import closure selects them.
        modules, _reason = changed_tests.select_modules(
            ["backend/performance/daily_health.py"]
        )
        self.assertIsNotNone(modules)
        for module in (
            "test_performance_daily_health",
            "test_energy_balance",
        ):
            with self.subTest(module=module):
                self.assertIn(module, modules)

    def test_repository_selection_is_narrower_than_the_suite(self):
        modules, _reason = changed_tests.select_modules(
            ["backend/nutrition/macro_ranges.py"]
        )
        self.assertIn("test_nutrition_macro_ranges", modules)
        self.assertNotIn("test_fixture_standard_data", modules)
        # #2887: the encoding scan globs backend/, so a backend edit selects it.
        self.assertIn("test_source_encoding", modules)
        # A frontend-only change with Node tests and their golden fixtures (#2516)
        # keeps the Python readers of the changed files and the repository checks.
        modules, _reason = changed_tests.select_modules(
            [
                "public/app.js",
                "tests/frontend-harness.cjs",
                "tests/chart-golden.test.cjs",
                "tests/fixtures/chart-golden/activity-analysis.txt",
            ]
        )
        self.assertIsNotNone(modules)
        self.assertLessEqual(
            {"test_server_frontend", *changed_tests.REPOSITORY_WIDE}, set(modules)
        )
        self.assertNotIn("test_coach_dialogue", modules)


class ChangedPathsTests(unittest.TestCase):
    def setUp(self):
        _isolate_git_config(self)

    def test_runner_reports_an_unknown_base_instead_of_a_traceback(self):
        runner = Path(changed_tests.__file__).with_name("run_tests.py")
        result = subprocess.run(
            [sys.executable, str(runner), "--changed", "--base", "refs/missing"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--changed cannot diff against refs/missing", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_runner_treats_a_suite_without_affected_tests_as_empty(self):
        import run_tests

        selection = ({"test_changed_tests": "changed"}, "1 module")
        with (
            mock.patch.object(
                sys, "argv", ["run_tests.py", "--changed", "--suite", "container"]
            ),
            mock.patch.object(changed_tests, "changed_paths", return_value=["x.py"]),
            mock.patch.object(changed_tests, "select_modules", return_value=selection),
            mock.patch("sys.stdout"),
        ):
            self.assertEqual(run_tests.main(), 0)

    def test_a_skipped_full_suite_fallback_names_its_reason_and_stops(self):
        import run_tests

        # A local fallback took 20 minutes without saying why (#3924).
        fallback = (None, "x.py matches full-suite path x.py")
        with (
            mock.patch.object(
                sys, "argv", ["run_tests.py", "--skip-full-fallback", "--changed"]
            ),
            mock.patch.object(changed_tests, "changed_paths", return_value=["x.py"]),
            mock.patch.object(changed_tests, "select_modules", return_value=fallback),
            mock.patch.object(run_tests, "discover_tests") as discover,
            mock.patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(run_tests.main(), 0)
        discover.assert_not_called()
        self.assertIn("x.py matches full-suite path x.py", output.getvalue())
        self.assertIn("Full-suite fallback skipped: CI runs", output.getvalue())

    def test_with_heavy_keeps_the_selected_slow_modules_for_ci(self):
        import run_tests

        # The runner pops skipped modules from the selection: a fresh one per run.
        def selection(_paths):
            return {"test_changed_tests": "names docs/x.md"}, "1 module"

        heavy = {"test_changed_tests": "slow tooling module"}
        for flags, listed in (([], False), (["--with-heavy"], True)):
            with (
                self.subTest(flags=flags),
                mock.patch.object(
                    sys, "argv", ["run_tests.py", "--changed", "--list", *flags]
                ),
                mock.patch.object(
                    changed_tests, "changed_paths", return_value=["docs/x.md"]
                ),
                mock.patch.object(
                    changed_tests, "select_modules", side_effect=selection
                ),
                mock.patch.object(changed_tests, "heavy_skips", return_value=heavy),
                mock.patch("sys.stdout", new_callable=io.StringIO) as output,
            ):
                self.assertEqual(run_tests.main(), 0)
                self.assertEqual(
                    "test_changed_tests.ChangedPathsTests" in output.getvalue(), listed
                )

    def test_reports_committed_uncommitted_and_untracked_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _git(root, "init", "-q", "-b", "base")
            _git(root, "config", "user.email", "test@example.invalid")
            _git(root, "config", "user.name", "Test")
            (root / "kept.py").write_text("", encoding="utf-8")
            (root / "edited.py").write_text("", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "base")
            _git(root, "switch", "-q", "-c", "work")
            (root / "committed.py").write_text("", encoding="utf-8")
            _git(root, "add", ".")
            _git(root, "commit", "-q", "-m", "work")
            (root / "edited.py").write_text("x = 1\n", encoding="utf-8")
            (root / "new.py").write_text("", encoding="utf-8")
            self.assertEqual(
                changed_tests.changed_paths("base", root),
                ["committed.py", "edited.py", "new.py"],
            )


if __name__ == "__main__":
    unittest.main()
