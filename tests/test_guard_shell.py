"""scripts/hooks/guard_shell.py runs every shell guard in one process (#2982)."""

import io
import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts/hooks/guard_shell.py"
sys.path.insert(0, str(HOOK.parent))
import guard_shell


def project_hooks() -> list[dict]:
    settings = json.loads(
        (ROOT / ".claude/settings.json").read_text(encoding="utf-8-sig")
    )
    return [
        hook
        for groups in settings["hooks"].values()
        for group in groups
        for hook in group["hooks"]
    ]


def hook_argv(script: str) -> list[str]:
    """The argument vector Claude Code spawns for the hook that runs `script`:
    exec form, the placeholder replaced, `python` read as this interpreter (#4574)."""
    (hook,) = [h for h in project_hooks() if h["args"][0].endswith(script)]
    return [
        sys.executable,
        *(arg.replace("${CLAUDE_PROJECT_DIR}", str(ROOT)) for arg in hook["args"]),
    ]


def run_hook(command: str, tool: str = "Bash") -> subprocess.CompletedProcess[bytes]:
    payload = {
        "tool_name": tool,
        "tool_input": {"command": command},
        "cwd": str(ROOT),
    }
    return subprocess.run(
        hook_argv("guard_shell.py"),
        input=json.dumps(payload).encode(),
        capture_output=True,
        check=False,
        cwd=ROOT,
    )


class GuardShellTests(unittest.TestCase):
    def test_each_guard_still_blocks_what_it_blocks(self) -> None:
        # One command per guard, each blocked by that guard alone.
        for command, guard in (
            ("cat .env", "guard_private_paths"),
            ("cat ~/.t3/userdata/secrets/files/x", "guard_private_paths"),
            ("git reset --hard", "guard_destructive_git"),
            ("python - <<'EOF'\nprint('a\\\\b')\nEOF", "guard_shell_backslashes"),
            ("python -c \"open('a', 'w').write('x')\"", "guard_inline_writes"),
            (
                "gh api graphql -f query='mutation{resolveReviewThread(input:{})}'",
                "guard_resolve_thread",
            ),
            ('gh pr edit 1 --body ""', "guard_empty_body"),
        ):
            with self.subTest(guard=guard):
                result = run_hook(command)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(b"Blocked", result.stderr)

    def test_long_commands_get_every_guard_within_the_budget(self) -> None:
        # #3119: 20k unterminated heredoc openers or 100k separators once took
        # longer than the 10 s hook budget, so later guards never ran.
        openers = "\n".join(f"cat <<E{n}" for n in range(20_000))
        heredoc = "python - <<'EOF'\nprint('a\\\\b')\nEOF"
        for command, code in (
            (openers + "\ngit status", 0),
            (openers + '\ngh pr edit 1 --body ""', 2),  # the last guard
            (openers + "\n" + heredoc, 2),
            ("echo" + ";" * 100_000 + 'gh pr edit 1 --body ""', 2),
            ("echo" + ";" * 100_000, 0),
            ("gh pr edit x " * 6_000 + '--body ""', 2),
            # A PR body names its issue (#3535), so the passing case carries one.
            ("gh pr edit x --body 'Closes #1' " * 6_000, 0),
            ("gh pr edit x --body y " * 6_000, 2),
        ):
            with self.subTest(command=command[-30:], code=code):
                started = time.monotonic()
                result = run_hook(command)
                self.assertLess(time.monotonic() - started, 5)  # budget: 10 s
                self.assertEqual(result.returncode, code, result.stderr)

    def test_a_harmless_command_passes_every_guard(self) -> None:
        for command in ("git status --short", "python -m unittest discover -s tests"):
            with self.subTest(command=command):
                self.assertEqual(run_hook(command).returncode, 0)

    def test_unreadable_input_is_blocked(self) -> None:
        result = subprocess.run(
            [sys.executable, str(HOOK)],
            input=b"not json",
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 2)

    def test_a_failing_guard_blocks_the_call(self) -> None:
        # A guard that crashes blocks, as a crashed hook process did (fail-closed).
        broken = SimpleNamespace(main=lambda: 1 / 0)
        stderr = io.StringIO()
        with (
            mock.patch.dict(sys.modules, {"broken": broken}),
            mock.patch.object(guard_shell, "GUARDS", ("broken",)),
            mock.patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"{}"))),
            redirect_stderr(stderr),
        ):
            self.assertEqual(guard_shell.main(), 2)
        self.assertIn("broken failed (ZeroDivisionError)", stderr.getvalue())

    def test_a_guard_that_cannot_be_imported_blocks_the_call(self) -> None:
        # An import error blocks explicitly instead of exiting 1 for all guards.
        stderr = io.StringIO()
        with (
            mock.patch.object(guard_shell, "GUARDS", ("guard_missing",)),
            mock.patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"{}"))),
            redirect_stderr(stderr),
        ):
            self.assertEqual(guard_shell.main(), 2)
        self.assertIn("guard_missing failed (ModuleNotFoundError)", stderr.getvalue())

    def test_a_powershell_call_runs_through_the_guards(self) -> None:
        result = run_hook("Get-Content .env", tool="PowerShell")
        self.assertEqual(result.returncode, 2, result.stderr)

    def test_settings_run_every_guard_in_one_blocking_hook(self) -> None:
        # The five guards are all still run, now from one fail-closed hook (#2982).
        settings = json.loads(
            (ROOT / ".claude/settings.json").read_text(encoding="utf-8-sig")
        )
        shell = next(
            entry
            for entry in settings["hooks"]["PreToolUse"]
            if entry["matcher"] == "Bash|PowerShell"
        )
        (hook,) = shell["hooks"]
        self.assertEqual(
            hook["args"], ["${CLAUDE_PROJECT_DIR}/scripts/hooks/guard_shell.py"]
        )
        self.assertEqual(hook["onFailure"], "block")
        self.assertEqual(
            set(guard_shell.GUARDS),
            {
                "guard_private_paths",
                "guard_destructive_git",
                "guard_shell_backslashes",
                "guard_inline_writes",
                "guard_resolve_thread",
                "guard_empty_body",
            },
        )

    def test_every_project_hook_starts_without_a_shell_on_any_platform(self) -> None:
        # #4574: the hooks were PowerShell commands, so a host without PowerShell
        # blocked every shell call. Exec form spawns `python` directly: no shell
        # syntax, and the script is found from the project directory, not the cwd.
        smoke = {  # one input per hook script and the exit code it must answer with
            "guard_shell.py": (
                {"tool_name": "Bash", "tool_input": {"command": "git reset --hard"}},
                2,
            ),
            "thread_model_rule.py": (
                {
                    "tool_name": "mcp__t3-code__t3_thread_launch",
                    "tool_input": {"modelSelection": {"options": {"effort": "max"}}},
                },
                2,
            ),
            "orchestrator_question_flag.py": ({"tool_name": "x"}, 0),
        }
        hooks = project_hooks()
        pre_tool_use = json.loads(
            (ROOT / ".claude/settings.json").read_text(encoding="utf-8-sig")
        )["hooks"]["PreToolUse"]
        threads = "|".join(
            [
                *(
                    f"mcp__t3-code__{tool}"
                    for tool in (
                        "t3_thread_launch",
                        "create_threads",
                        "delegate_task",
                        "t3_thread_configure",
                        "t3_project_create",
                        "t3_project_update",
                    )
                ),
                "Agent",
            ]
        )
        self.assertEqual(
            [group["matcher"] for group in pre_tool_use], ["Bash|PowerShell", threads]
        )
        for hook in hooks:
            with self.subTest(hook=hook["args"][0]):
                self.assertEqual(hook["command"], "python")
                self.assertNotIn("shell", hook)
                script = hook["args"][0].replace("${CLAUDE_PROJECT_DIR}", str(ROOT))
                self.assertTrue(Path(script).is_file(), script)
                if hook["args"][0].endswith(("guard_shell.py", "thread_model_rule.py")):
                    # Fail closed: a hook that cannot start or times out blocks the call.
                    self.assertEqual(hook["onFailure"], "block")
                    self.assertEqual(hook["timeout"], 10)
        scripts = {Path(h["args"][0]).name for h in hooks} - {"graphify_local.py"}
        self.assertEqual(scripts, set(smoke))
        # The prerequisite the hooks start from; the argv above runs this interpreter.
        self.assertIsNotNone(shutil.which("python"), "python must be on PATH")
        with tempfile.TemporaryDirectory() as elsewhere:
            # The Graphify SessionStart worker starts from a foreign directory too.
            worker = hook_argv("graphify_local.py") + ["update", "--help"]
            result = subprocess.run(
                worker, capture_output=True, check=False, cwd=elsewhere
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            for script, (payload, code) in smoke.items():
                with self.subTest(script=script):
                    result = subprocess.run(
                        hook_argv(script),
                        input=json.dumps(payload).encode(),
                        capture_output=True,
                        check=False,
                        cwd=elsewhere,
                    )
                    self.assertEqual(result.returncode, code, result.stderr)
                    if code:
                        self.assertIn(b"Blocked", result.stderr)


if __name__ == "__main__":
    unittest.main()
