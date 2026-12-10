"""scripts/check_changed.py with a fake subprocess; nothing real runs."""

import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Iterator
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_changed
import gh_cli


class FakeRun:
    """Stands in for subprocess.run; `failing` names a word in the argv to fail."""

    def __init__(self, failing=(), missing=(), extra=""):
        self.failing = failing
        self.missing = missing
        self.extra = extra
        self.calls, self.envs = [], []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        self.envs.append(kwargs.get("env"))
        if any(word in argv[0] for word in self.missing):
            raise FileNotFoundError(argv[0])
        failed = any(word in argv for word in self.failing)
        output = (
            "FAIL: test_x (mod.Case.test_x)\n"
            + "\n".join(f"line {n}" for n in range(30))
            + self.extra
            if failed
            else "fine"
        )
        return subprocess.CompletedProcess(argv, 1 if failed else 0, output, None)


def fake_git(changed, untracked=()):
    def git(*args, **_kwargs):
        if args[0] == "merge-base":
            return "abc123\n"
        if args[0] == "diff":
            return "\n".join(changed)
        return "\n".join(untracked)

    return git


def run_main(module, argv, runner, git=None):
    out, err = io.StringIO(), io.StringIO()
    with (
        mock.patch.object(check_changed.subprocess, "run", runner),
        mock.patch.object(check_changed, "git", git or fake_git(["backend/x.py"])),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        code = module.main(argv)
    return code, out.getvalue(), err.getvalue()


class CheckChangedTests(unittest.TestCase):
    def test_runs_the_steps_in_order_with_the_base(self):
        runner = FakeRun()
        code, out, err = run_main(check_changed, ["--base", "origin/main"], runner)
        self.assertEqual(code, 0)
        steps = [line.split()[1] for line in out.splitlines()]
        self.assertEqual(
            steps, ["tests", "catalogue", "compile", "quality", "conflict-markers"]
        )
        # #3865: each step is named on stderr as it starts, so a long run is not silent.
        self.assertEqual(err.splitlines(), [f"running {step}" for step in steps])
        self.assertTrue(all(line.startswith("ok ") for line in out.splitlines()))
        first = runner.calls[0]
        self.assertEqual(first[0], sys.executable)
        self.assertEqual(first[-3:], ["--changed", "--base", "origin/main"])
        # A full-suite fallback is left to CI unless --full asks for it (#3924).
        self.assertIn("--skip-full-fallback", first)
        full = FakeRun()
        run_main(check_changed, ["--full"], full)
        self.assertNotIn("--skip-full-fallback", full.calls[0])
        # #4878: the kv catalogue and the field map documents are checked on every run,
        # whatever the selection picked, and by the --guards bundle too.
        catalogue = runner.calls[1]
        self.assertEqual(catalogue[1], "tests/run_tests.py")
        self.assertEqual(
            [
                catalogue[i + 1]
                for i, word in enumerate(catalogue)
                if word == "--module"
            ],
            list(check_changed.CATALOGUE_MODULES),
        )
        self.assertLessEqual(
            set(check_changed.CATALOGUE_MODULES), set(check_changed.GUARD_MODULES)
        )
        self.assertEqual(runner.calls[2][1:3], ["-m", "compileall"])
        # #2832: only the ratchet reads this checkout's node_modules, as the
        # pre-push hook does, so a missing ESLint fails here, not at the push.
        envs = dict(zip(steps, runner.envs, strict=True))
        modules = str(check_changed.ROOT / "node_modules")
        with mock.patch.dict("os.environ", {"PACECRAFT_NODE_MODULES": ""}):
            quality = check_changed.quality_env()
        self.assertEqual(quality["PACECRAFT_NODE_MODULES"], modules)
        self.assertEqual(quality.get("PATH"), check_changed.os.environ.get("PATH"))
        self.assertIsNotNone(envs["quality"])
        self.assertEqual((envs["tests"], envs["compile"]), (None, None))
        # A shared install someone already points at is kept.
        with mock.patch.dict("os.environ", {"PACECRAFT_NODE_MODULES": "shared"}):
            self.assertEqual(
                check_changed.quality_env()["PACECRAFT_NODE_MODULES"], "shared"
            )

    def test_the_test_selection_and_a_skipped_fallback_are_shown(self):
        # #3924: the reason of a full-suite fallback was hidden behind "ok tests".
        lines = (
            "Changed-test selection against origin/develop: x.py matches full-suite "
            "path x.py\nFull-suite fallback skipped: CI runs the full suite on the PR"
        )

        def run(argv, **_kwargs):
            output = lines if "--changed" in argv else "fine"
            return subprocess.CompletedProcess(argv, 0, output, None)

        code, out, _ = run_main(check_changed, [], run)
        self.assertEqual(code, 0)
        self.assertIn("  Changed-test selection against origin/develop: x.py", out)
        self.assertIn("  Full-suite fallback skipped: CI runs", out)

    def test_a_failure_does_not_stop_later_steps_and_shows_a_tail(self):
        runner = FakeRun(failing=("compileall",))
        logs = tempfile.TemporaryDirectory()
        self.addCleanup(logs.cleanup)
        with mock.patch.object(check_changed.tempfile, "tempdir", logs.name):
            code, out, _ = run_main(check_changed, [], runner)
        self.assertEqual(code, 1)
        self.assertEqual(len(runner.calls), 5)
        self.assertIn("FAILED compile", out)
        self.assertIn("ok quality", out)
        self.assertIn("line 29", out)
        self.assertIn("line 10", out)
        self.assertNotIn("line 9\n", out)
        # The failed test's name sits far above the tail but is still shown,
        # and the whole output is kept in a temporary file.
        self.assertIn("FAIL: test_x (mod.Case.test_x)", out)
        log = Path(out.split("full output: ", 1)[1].splitlines()[0])
        self.assertEqual(log.parent, Path(logs.name))
        self.assertIn("line 5\n", log.read_text(encoding="utf-8"))
        # An unwritable temp directory drops only the log line.
        with mock.patch.object(
            check_changed.tempfile, "NamedTemporaryFile", side_effect=OSError
        ):
            code, out, _ = run_main(check_changed, [], runner)
        self.assertEqual(code, 1)
        self.assertIn("ok quality", out)
        self.assertNotIn("full output:", out)
        # A cp1252 console cannot encode the Node reporter's mark (#2637): the
        # report writes UTF-8 instead of ending in a traceback.
        console = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        errors = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        runner = FakeRun(failing=("compileall",), extra="\n✖ node �")
        with (
            mock.patch.object(check_changed.subprocess, "run", runner),
            mock.patch.object(check_changed, "git", fake_git(["backend/x.py"])),
            mock.patch.object(check_changed.tempfile, "tempdir", logs.name),
            redirect_stdout(console),
            redirect_stderr(errors),
        ):
            code = check_changed.main([])
        console.flush()
        self.assertEqual(code, 1)
        self.assertIn("✖ node �", console.buffer.getvalue().decode("utf-8"))
        self.assertEqual(errors.encoding, "utf-8")

    def test_node_tests_run_with_the_flag_or_when_the_diff_has_js(self):
        cases = [
            (["--js"], ["backend/x.py"], True),
            ([], ["public/app.js"], True),
            ([], ["tests/a.test.cjs"], True),
            ([], ["backend/x.py", "README.md"], False),
        ]
        for argv, changed, expected in cases:
            with self.subTest(argv=argv, changed=changed):
                runner = FakeRun()
                run_main(check_changed, argv, runner, fake_git(changed))
                node = [call for call in runner.calls if call[0] == "node"]
                self.assertEqual(len(node), int(expected))
                if expected:
                    self.assertEqual(node[0][1], "--test")
                    self.assertTrue(
                        all(path.endswith(".cjs") for path in node[0][2:]), node[0]
                    )
                    self.assertGreater(len(node[0]), 3)

    def test_a_changed_spec_is_validated_strictly_as_in_ci(self):
        # #3880: a too long requirement first failed CI's ai-docs job (#3878).
        cases = [
            (["openspec/specs/performance-and-readiness/spec.md"], True),
            (["openspec/config.yaml"], True),
            # Spec evidence names tests: a renamed test can break it.
            (["tests/test_step_test.py"], True),
            (["backend/x.py", "docs/operations.md", "tests/a.test.cjs"], False),
        ]
        for changed, expected in cases:
            with self.subTest(changed=changed):
                runner = FakeRun()
                code, out, _ = run_main(check_changed, [], runner, fake_git(changed))
                specs = [
                    call
                    for call in runner.calls
                    if "spec_validate.py" in " ".join(call)
                ]
                self.assertEqual(
                    specs, [[sys.executable, "scripts/spec_validate.py"]] * expected
                )
                self.assertEqual("ok specs" in out, expected)
                self.assertEqual(code, 0)
        runner = FakeRun(failing=("scripts/spec_validate.py",))
        changed = fake_git(["openspec/specs/x/spec.md"])
        code, out, _ = run_main(check_changed, [], runner, changed)
        self.assertEqual(code, 1)
        self.assertIn("FAILED specs", out)

    def test_a_changed_workflow_is_linted_with_the_pinned_actionlint(self):
        # #3377: the same image and flags as .github/workflows/workflow-lint.yml.
        lint = (check_changed.ROOT / ".github/workflows/workflow-lint.yml").read_text(
            encoding="utf-8"
        )
        for part in check_changed.ACTIONLINT:
            self.assertIn(part.replace('"', ""), lint.replace('"', ""))
        changed = [".github/workflows/workflow-lint.yml", ".github/workflows/gone.yml"]
        runner = FakeRun()
        code, out, _ = run_main(check_changed, [], runner, fake_git(changed))
        self.assertEqual(code, 0)
        docker = [call for call in runner.calls if call[0] == "docker"]
        self.assertEqual(len(docker), 1)
        self.assertEqual(docker[0][1:3], ["run", "--rm"])
        self.assertEqual(docker[0][-1], ".github/workflows/workflow-lint.yml")
        self.assertIn("ok actionlint", out)
        # No changed workflow: no Docker call.
        runner = FakeRun()
        run_main(check_changed, [], runner, fake_git(["backend/x.py"]))
        self.assertFalse(any(call[0] == "docker" for call in runner.calls))
        # A lint finding fails the run.
        runner = FakeRun(failing=("-oneline",))
        code, out, _ = run_main(check_changed, [], runner, fake_git(changed))
        self.assertEqual(code, 1)
        self.assertIn("FAILED actionlint", out)

    def test_actionlint_without_docker_is_reported_as_unrun(self):
        changed = fake_git([".github/workflows/workflow-lint.yml"])
        code, out, _ = run_main(
            check_changed, [], FakeRun(missing=("docker",)), changed
        )
        self.assertEqual(code, 0)
        self.assertIn("unrun actionlint: docker is not installed.", out)
        down = FakeRun(
            failing=("-oneline",), extra="\nCannot connect to the Docker daemon"
        )
        code, out, _ = run_main(check_changed, [], down, changed)
        self.assertEqual(code, 0)
        self.assertIn("unrun actionlint: the Docker daemon is not reachable.", out)
        desktop = "\nfailed to connect to the docker API at npipe:////./pipe/x"
        code, out, _ = run_main(
            check_changed, [], FakeRun(failing=("-oneline",), extra=desktop), changed
        )
        self.assertEqual(code, 0)
        self.assertIn("unrun actionlint", out)
        # The same text from a failing test step stays a test failure.
        tests = FakeRun(failing=("--changed",), extra=desktop)
        code, out, _ = run_main(check_changed, [], tests, changed)
        self.assertEqual(code, 1)
        self.assertIn("FAILED tests", out)

    def test_untracked_js_counts_as_a_change(self):
        git = fake_git(["backend/x.py"], untracked=["public/new.mjs"])
        runner = FakeRun()
        run_main(check_changed, [], runner, git)
        self.assertEqual(sum(call[0] == "node" for call in runner.calls), 1)

    def test_missing_tool_is_exit_two_and_other_steps_still_run(self):
        runner = FakeRun(missing=("node",))
        code, out, _ = run_main(check_changed, ["--js"], runner)
        self.assertEqual(code, 2)
        self.assertIn("FAILED node-tests", out)
        self.assertIn("node is not installed", out)
        self.assertIn("ok quality", out)
        # Every missing tool is reported, not only the first one.
        runner = FakeRun(missing=(sys.executable, "node"))
        code, out, _ = run_main(check_changed, ["--js"], runner)
        self.assertEqual(code, 2)
        self.assertEqual(out.count(" is not installed."), 6)

    @staticmethod
    def since_git(changed, calls, ancestor=True, known=True):
        """A git that resolves commits, answers the ancestor check, and diffs."""
        diff = fake_git(changed)

        def git(*args, **kwargs):
            calls.append(args)
            if args[0] == "rev-parse":
                if not known:
                    raise gh_cli.CliError("git rev-parse failed: fatal: bad revision")
                name = args[-1].split("^")[0]
                return "head0\n" if name == "HEAD" else name
            if args[:2] == ("merge-base", "--is-ancestor") and not ancestor:
                raise gh_cli.CliError("git merge-base failed: no output")
            return diff(*args, **kwargs)

        return git

    def test_tests_since_selects_tests_only_from_the_follow_up_diff(self):
        # #3813: a follow-up commit after a green full run reruns its tests only.
        runner, calls = FakeRun(), []
        code, out, _ = run_main(
            check_changed,
            ["--tests-since", "green1", "--base", "origin/main"],
            runner,
            self.since_git(["backend/x.py"], calls),
        )
        self.assertEqual(code, 0)
        self.assertEqual(runner.calls[0][-3:], ["--changed", "--base", "green1"])
        self.assertEqual(runner.calls[3][1:], ["tools/quality_baseline.py"])
        self.assertIn(("merge-base", "--is-ancestor", "green1", "HEAD"), calls)
        # Node tests follow the follow-up diff: no JS in it, none run.
        self.assertIn(("merge-base", "green1", "HEAD"), calls)
        self.assertNotIn("node-tests", out)
        # The spec validation follows the whole branch against --base (#3880).
        self.assertIn(("merge-base", "origin/main", "HEAD"), calls)

    def test_tests_since_refuses_head_an_unknown_or_a_rebased_commit(self):
        for argv, git_kwargs, reason in (
            (["--tests-since", "HEAD"], {}, "is HEAD"),
            (["--tests-since", "nope"], {"known": False}, "bad revision"),
            (["--tests-since", "old"], {"ancestor": False}, "not an ancestor"),
            (
                ["--tests-since", "old", "--fix-format"],
                {"ancestor": False},
                "not an ancestor",
            ),
        ):
            with self.subTest(argv=argv):
                runner, calls = FakeRun(), []
                git = self.since_git(["backend/x.py"], calls, **git_kwargs)
                with mock.patch.object(check_changed, "format_step") as fmt:
                    code, _, err = run_main(check_changed, argv, runner, git)
                self.assertEqual(code, 2)
                self.assertIn(reason, err)
                self.assertEqual(runner.calls, [])
                fmt.assert_not_called()
                self.assertFalse([c for c in calls if c[0] == "diff"])

    def test_unknown_base_is_exit_two(self):
        def git(*_args, **_kwargs):
            raise gh_cli.CliError("git merge-base failed: bad revision")

        runner = FakeRun()
        code, _, err = run_main(check_changed, ["--base", "nope"], runner, git)
        self.assertEqual(code, 2)
        self.assertIn("bad revision", err)
        self.assertEqual(runner.calls, [])


@contextmanager
def base_repository(files: dict[str, str]) -> Iterator[Path]:
    """A temporary repository whose branch ``base`` commits ``files``."""
    isolated = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    with (
        mock.patch.dict(os.environ, isolated),
        tempfile.TemporaryDirectory() as directory,
    ):
        root = Path(directory)

        def git(*args):
            subprocess.run(
                ["git", "-C", str(root), *args], check=True, capture_output=True
            )

        git("init", "-q", "-b", "base")
        git("config", "user.email", "test@example.invalid")
        git("config", "user.name", "Test")
        for name, text in files.items():
            (root / name).write_text(text, encoding="utf-8")
        git("add", ".")
        git("commit", "-q", "-m", "base")
        yield root


class FormatChangedTests(unittest.TestCase):
    def test_fix_format_formats_exactly_the_changed_python_files(self):
        # #3382: `ruff format tests` rewrote 22 baselined files nobody changed.
        ugly = "x  =  1\n"
        names = ("kept.py", "changed.py", "gone.py")
        with base_repository(dict.fromkeys(names, ugly)) as root:
            (root / "changed.py").write_text("x  =  2\n", encoding="utf-8")
            (root / "new.py").write_text(ugly, encoding="utf-8")
            (root / "notes.md").write_text("a  b\n", encoding="utf-8")
            (root / "gone.py").unlink()

            formatted = check_changed.format_changed("base", root)

            self.assertEqual(formatted, ["changed.py", "new.py"])
            self.assertEqual(
                (root / "changed.py").read_text(encoding="utf-8"), "x = 2\n"
            )
            self.assertEqual((root / "new.py").read_text(encoding="utf-8"), "x = 1\n")
            # An unchanged file stays as it is, however it is formatted.
            self.assertEqual((root / "kept.py").read_text(encoding="utf-8"), ugly)
            self.assertEqual((root / "notes.md").read_text(encoding="utf-8"), "a  b\n")
            # Gitar on #3389: a syntax error mid-edit is a reported failure.
            (root / "broken.py").write_text("def (:\n", encoding="utf-8")
            with (
                redirect_stderr(io.StringIO()),
                self.assertRaisesRegex(check_changed.FormatFailed, "ruff format"),
            ):
                check_changed.format_changed("base", root)

    def test_a_format_baselined_file_is_formatted_only_in_its_changed_lines(self):
        # #3526: formatting a baselined file whole pulled unrelated lines into the
        # diff and made its baseline entry obsolete; only the changed hunks move.
        debt = "a = [ 1,2 ]\nb = [ 3,4 ]\nc = [ 5,6 ]\nd = [ 7,8 ]\ne = [ 9,0 ]\n"
        with base_repository({"debt.py": debt}) as root:
            # Two separate hunks, lines 2 and 4; lines 1, 3 and 5 keep their debt.
            changed = debt.replace("b = [ 3,4 ]", "b = [ 3,4,5 ]").replace(
                "d = [ 7,8 ]", "d = [ 7,8,9 ]"
            )
            (root / "debt.py").write_text(changed, encoding="utf-8")

            formatted = check_changed.format_changed(
                "base", root, baselined={"debt.py"}
            )

            self.assertEqual(formatted, ["debt.py (changed lines)"])
            self.assertEqual(
                (root / "debt.py").read_text(encoding="utf-8"),
                "a = [ 1,2 ]\nb = [3, 4, 5]\nc = [ 5,6 ]\nd = [7, 8, 9]\ne = [ 9,0 ]\n",
            )
            # The baseline is read from the repository's quality baseline.
            self.assertIn(
                "tests/test_sync_freshness.py", check_changed.format_baselined()
            )

    def test_the_flag_formats_before_the_steps_and_names_the_files(self):
        runner = FakeRun()
        with mock.patch.object(
            check_changed, "format_changed", return_value=["backend/x.py"]
        ) as formatted:
            code, out, err = run_main(check_changed, ["--fix-format"], runner)
        self.assertEqual(code, 0)
        formatted.assert_called_once_with("origin/develop")
        self.assertIn("formatted 1 changed Python file: backend/x.py", out)
        # The format is named first, then each step (#3865).
        self.assertEqual(err.splitlines()[:2], ["running format", "running tests"])
        # Without the flag nothing is formatted.
        with mock.patch.object(check_changed, "format_changed") as formatted:
            run_main(check_changed, [], FakeRun())
        formatted.assert_not_called()

    def test_format_only_formats_and_runs_no_step(self):
        # #4705: a host under load formats without the selected tests.
        for error, exit_code in (
            (None, 0),
            (check_changed.FormatFailed("ruff format failed (exit 2)"), 1),
            (check_changed.MissingTool("ruff is not installed."), 2),
        ):
            runner = FakeRun()
            with (
                self.subTest(exit_code=exit_code),
                mock.patch.object(
                    check_changed,
                    "format_changed",
                    return_value=["backend/x.py"],
                    side_effect=error,
                ) as formatted,
            ):
                code, out, err = run_main(check_changed, ["--format-only"], runner)
            self.assertEqual(code, exit_code)
            formatted.assert_called_once_with("origin/develop")
            self.assertEqual(runner.calls, [])
            self.assertEqual(err.splitlines(), ["running format"])
            if error is None:
                self.assertEqual(
                    out.strip(), "formatted 1 changed Python file: backend/x.py"
                )
            else:
                self.assertIn(f"FAILED format (0.0s)\n  {error}", out)

    def test_guards_runs_the_documents_check_and_the_guard_modules_only(self):
        # #4714: cheap repository-wide guards no focused run reaches.
        runner = FakeRun()
        code, out, err = run_main(check_changed, ["--guards"], runner)
        self.assertEqual(code, 0)
        self.assertEqual(err.splitlines(), ["running docs", "running guards"])
        self.assertEqual(len(runner.calls), 2)
        docs, guards = runner.calls
        self.assertEqual(docs[1:3], ["scripts/regenerate_docs.py", "--check"])
        self.assertEqual(guards[1], "tests/run_tests.py")
        named = [guards[i + 1] for i, word in enumerate(guards) if word == "--module"]
        self.assertEqual(named, list(check_changed.GUARD_MODULES))
        # The architecture guards the pre-push hook runs are part of the bundle.
        hook = (Path(check_changed.ROOT) / ".githooks/pre-push").read_text("utf-8")
        pushed = re.findall(r"--module (test_\w+)", hook)
        # Five since test_layering_contracts left with the training (#4866).
        self.assertEqual(len(pushed), 5)
        self.assertLessEqual(set(pushed), set(named))
        # A failed guard fails the run.
        code, out, _err = run_main(check_changed, ["--guards"], FakeRun(["--check"]))
        self.assertEqual(code, 1)
        self.assertIn("FAILED docs", out)
        for flags in (["--format-only"], ["--fix-format"], ["--js"], ["--full"]):
            with (
                self.subTest(flags=flags),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                run_main(check_changed, ["--guards", *flags], FakeRun())
            self.assertEqual(raised.exception.code, 2)

    def test_format_only_refuses_flags_that_would_be_ignored_and_a_bad_base(self):
        for flags in (["--fix-format"], ["--js"], ["--full"], ["--tests-since", "x"]):
            with (
                self.subTest(flags=flags),
                redirect_stderr(io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                run_main(check_changed, ["--format-only", *flags], FakeRun())
            self.assertEqual(raised.exception.code, 2)
        runner = FakeRun()
        with mock.patch.object(
            check_changed, "format_changed", side_effect=check_changed.CliError("bad")
        ):
            code, _out, err = run_main(check_changed, ["--format-only"], runner)
        self.assertEqual(code, 2)
        self.assertIn("error: bad", err)
        self.assertEqual(runner.calls, [])

    def test_a_failed_or_missing_formatter_reports_and_the_steps_still_run(self):
        # Gitar on #3389: no traceback; the steps run, exit 1 or 2 as for a step.
        for error, exit_code in (
            (check_changed.FormatFailed("ruff format failed (exit 2)"), 1),
            (check_changed.MissingTool("ruff is not installed."), 2),
        ):
            with (
                self.subTest(exit_code=exit_code),
                mock.patch.object(check_changed, "format_changed", side_effect=error),
            ):
                runner = FakeRun()
                code, out, _err = run_main(check_changed, ["--fix-format"], runner)
                self.assertEqual(code, exit_code)
                self.assertIn(f"FAILED format (0.0s)\n  {error}", out)
                self.assertEqual(len(runner.calls), 5)


if __name__ == "__main__":
    unittest.main()
