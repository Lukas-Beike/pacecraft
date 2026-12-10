"""Run the local checks for a change: affected tests, catalogues, compile, quality, JS.

    python scripts/check_changed.py [--base origin/develop] [--js] [--fix-format | --format-only | --guards]
        [--tests-since SHA]

A full-suite fallback of the test selection is named and left to CI, which
runs the full suite on every PR; --full runs it here (#3924).
--tests-since selects the Python, Node and workflow checks from SHA...HEAD
only (the head of a green full run of this branch, an ancestor of HEAD, not
HEAD); --fix-format still formats the files changed against --base, and
compile and quality always cover the whole tree (#3813).

--fix-format first formats the changed Python files with the ratchet's Ruff and
names them, then the steps run as without it; unchanged files, baselined
ones included, are never touched (#3382). --format-only does the same
formatting and stops: no test, compile or quality step, for a host under load
(#4705). --guards runs only the cheap repository-wide guards and the
generated-documents check (a stale document is rewritten and named), whatever
changed, for the same host (#4714).
A changed file with a format baseline entry is formatted only in its changed
lines, so its diff and its baseline entry stay as they are (#3526).
Every step runs even after a failure; stderr names each step, the format
included, as it starts. One line per step; for each failed step its
unittest FAIL/ERROR lines, the last lines of its output, and the path of a
temporary file with its full output. Node tests run with --js or when the diff against the
base touches a .js, .cjs or .mjs file. A changed workflow under
.github/workflows/ is linted with the pinned actionlint image in Docker, as CI
does (#3377); without Docker that step is reported as unrun. A change under
openspec/ or a test module (spec evidence names tests) runs
`scripts/spec_validate.py`, the strict validation of the main specs CI runs,
against --base also with --tests-since (#3880). Exit 0: all
passed; 1: a step failed; 2: bad base ref, a refused --tests-since or a
tool is missing.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from gh_cli import CliError, git

ROOT = Path(__file__).resolve().parents[1]
JS_SUFFIXES = (".js", ".cjs", ".mjs")
WORKFLOWS = ".github/workflows/"
SELECTION_LINES = ("Changed-test selection", "Full-suite fallback skipped")
SPECS = "openspec/"
TEST_RUNNER = "tests/run_tests.py"
# Spec evidence cites `tests/<file>.py:<name>`, so a renamed test breaks it too.
SPEC_EVIDENCE = re.compile(r"tests/[^/]+\.py$")
# The image and flags of .github/workflows/workflow-lint.yml (#3377); a test
# keeps them equal.
ACTIONLINT = [
    "rhysd/actionlint:1.7.12@sha256:b1934ee5f1c509618f2508e6eb47ee0d3520686341fec936f3b79331f9315667",
    "-oneline",
    "-shellcheck=",
    "-pyflakes=",
    "-ignore",
    'unexpected key "queue" for "concurrency" section',
]
# Steps that need a tool a workstation may lack: without it they are reported
# as unrun, not as a failure.
OPTIONAL = {"actionlint"}
DOCKER_DOWN = re.compile(
    r"Cannot connect to the Docker daemon|error during connect"
    r"|failed to connect to the docker API",
    re.IGNORECASE,
)
# The generated-catalogue and vocabulary document checks (#4878): seconds, and a stale
# kv catalogue or field map only shows in them, not in the changed-test selection.
CATALOGUE_MODULES = (
    "test_key_value_service",
    "test_canonical_field_map_doc",
    "test_canonical_vocabulary_accountability",
)
# The cheap repository-wide guards `--guards` runs (#4714): the pre-push hook's
# architecture guards, the repository-wide checks and the frontend design tokens.
GUARD_MODULES = (
    *CATALOGUE_MODULES,
    "test_provider_coupling_guard",
    "test_backend_layer_contracts",
    "test_server_composition_architecture",
    "test_server_module_architecture",
    "test_server_ownership_architecture",
    "test_line_endings",
    "test_ai_docs_contract",
    "test_css_design_tokens",
)
TAIL_LINES = 20
# The unittest lines that name a failed test; they sit far above the tail.
FAILED_TEST = re.compile(r"^(?:FAIL|ERROR): ")


class MissingTool(Exception):
    """A step's program is not installed."""


class FormatFailed(Exception):
    """Ruff could not format a changed file (a syntax error mid-edit)."""


def quality_env() -> dict[str, str]:
    """The ratchet reads node_modules from PACECRAFT_NODE_MODULES, as in the
    pre-push hook, so a missing ESLint fails here with the npm ci hint instead
    of at the push (#2832); a value already set is kept. CI runs the ratchet
    without it and still skips ESLint."""
    modules = os.environ.get("PACECRAFT_NODE_MODULES") or str(ROOT / "node_modules")
    return {**os.environ, "PACECRAFT_NODE_MODULES": modules}


def run_step(
    argv: list[str], env: dict[str, str] | None = None
) -> tuple[bool, float, str]:
    """Run one step; return (passed, seconds, its combined output)."""
    started = time.monotonic()
    try:
        done = subprocess.run(
            argv,
            cwd=ROOT,
            env=env,
            check=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise MissingTool(f"{argv[0]} is not installed.") from exc
    seconds = time.monotonic() - started
    if (
        argv[0] == "docker"
        and done.returncode
        and DOCKER_DOWN.search(done.stdout or "")
    ):
        raise MissingTool("the Docker daemon is not reachable.")
    return done.returncode == 0, seconds, done.stdout or ""


def failure_report(name: str, output: str) -> list[str]:
    """The failed test names, the tail and where the full output was kept."""
    lines = output.strip().splitlines()
    named = [line for line in lines if FAILED_TEST.match(line)]
    report = [*named, *lines[-TAIL_LINES:]]
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            prefix=f"check-changed-{name}-",
            suffix=".log",
            delete=False,
        ) as log:
            log.write(output)
    except OSError:
        # A full or unwritable temp directory must not stop the later steps.
        return report
    return [*report, f"full output: {log.name}"]


def run_steps(
    steps: list[tuple[str, list[str]]], envs: dict[str, dict[str, str]] | None = None
) -> int:
    """Run all steps and print the report; 0 passed, 1 failed, 2 tool missing.

    `envs` gives a step by name its own environment; the others inherit ours.
    """
    failed = missing = False
    for name, argv in steps:
        # A step can take minutes (a wide test selection): name it as it starts,
        # on stderr, so a piped or backgrounded run is not silent (#3865).
        sys.stdout.flush()
        print(f"running {name}", file=sys.stderr, flush=True)
        try:
            passed, seconds, output = run_step(argv, (envs or {}).get(name))
        except MissingTool as exc:
            # unrun() first: every missing tool is reported, not just the first.
            missing = unrun(name, str(exc)) or missing
            continue
        # The test selection, and why it fell back to the full suite (#3924).
        shown = [f"  {x}" for x in output.splitlines() if x.startswith(SELECTION_LINES)]
        status = f"{'ok' if passed else 'FAILED'} {name} ({seconds:.1f}s)"
        print("\n".join([status, *shown]), flush=True)
        if not passed:
            failed = True
            for line in failure_report(name, output):
                print(f"  {line}")
    if missing:
        return 2
    return 1 if failed else 0


def unrun(name: str, reason: str) -> bool:
    """Report a step that could not run; True when that fails the whole run,
    False for an optional step, which is only reported as unrun."""
    if name in OPTIONAL:
        print(f"unrun {name}: {reason}")
        return False
    print(f"FAILED {name} (0.0s)\n  {reason}")
    return True


def changed_files(base: str, root: Path = ROOT) -> list[str]:
    """Committed, staged, unstaged and new files that differ from the base."""
    fork = git("merge-base", base, "HEAD", cwd=root).strip()
    changed = git("diff", "--name-only", fork, cwd=root).splitlines()
    changed += git("ls-files", "--others", "--exclude-standard", cwd=root).splitlines()
    return changed


def format_baselined(root: Path = ROOT) -> set[str]:
    """The files the quality baseline records as unformatted debt."""
    baseline = root / "tests/fixtures/quality_baseline.json"
    if not baseline.is_file():
        return set()
    diagnostics = json.loads(baseline.read_text(encoding="utf-8")).get(
        "diagnostics", []
    )
    return {item["path"] for item in diagnostics if item.get("tool") == "format"}


def changed_ranges(base: str, path: str, root: Path = ROOT) -> list[tuple[int, int]]:
    """The added line ranges of ``path`` against the base, as (first, end) with
    the end exclusive, last range first, so formatting one keeps the earlier
    line numbers valid."""
    fork = git("merge-base", base, "HEAD", cwd=root).strip()
    ranges = []
    for line in git("diff", "-U0", fork, "--", path, cwd=root).splitlines():
        hunk = re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", line)
        if hunk and (count := int(hunk.group(2) or 1)):
            first = int(hunk.group(1))
            ranges.append((first, first + count))
    return sorted(ranges, reverse=True)


def format_changed(
    base: str, root: Path = ROOT, *, baselined: set[str] | None = None
) -> list[str]:
    """Format the changed Python files that still exist with the ratchet's own
    Ruff, and return them; an unchanged file is never touched (#3382), and a
    format-baselined one only in its changed lines (#3526)."""
    files = sorted(
        {
            path
            for path in changed_files(base, root)
            if path.endswith(".py") and (root / path).is_file()
        }
    )
    debt = format_baselined(root) if baselined is None else baselined
    whole = [path for path in files if path not in debt]
    ranged = [path for path in files if path in debt]
    if whole:
        _ruff_format(root, whole)
    for path in ranged:
        for first, end in changed_ranges(base, path, root):
            _ruff_format(root, [path], f"--range={first}-{end}")
    return whole + [f"{path} (changed lines)" for path in ranged]


def _ruff_format(root: Path, files: list[str], *options: str) -> None:
    spec = importlib.util.spec_from_file_location(
        "quality_baseline", ROOT / "tools/quality_baseline.py"
    )
    assert spec and spec.loader
    quality = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(quality)
    try:
        done = subprocess.run(
            [*quality.tool_command("ruff"), "format", "--quiet", *options, *files],
            cwd=root,
            check=False,
        )
    except FileNotFoundError as exc:
        raise MissingTool("ruff is not installed.") from exc
    if done.returncode:
        raise FormatFailed(
            f"ruff format failed (exit {done.returncode}); fix what it names above"
        )


def format_step(base: str) -> int:
    """Run --fix-format as a step and report it: 0 done, 1 Ruff failed (a syntax
    error mid-edit), 2 Ruff missing; the other steps run either way."""
    print("running format", file=sys.stderr, flush=True)
    try:
        files = format_changed(base)
    except (FormatFailed, MissingTool) as exc:
        print(f"FAILED format (0.0s)\n  {exc}", flush=True)
        return 2 if isinstance(exc, MissingTool) else 1
    plural = "" if len(files) == 1 else "s"
    print(
        f"formatted {len(files)} changed Python file{plural}: "
        + (", ".join(files) or "none"),
        flush=True,
    )
    return 0


def build_steps(
    base: str,
    js: bool,
    workflows: list[str] | None = None,
    tests_base: str | None = None,
    specs: bool = False,
    full: bool = False,
) -> list[tuple[str, list[str]]]:
    python = sys.executable
    selection = tests_base or base
    # CI runs the full suite on every PR; a fallback runs here only on --full.
    skip = [] if full else ["--skip-full-fallback"]
    runner = [python, TEST_RUNNER, *skip, "--changed", "--base", selection]
    catalogue = [arg for name in CATALOGUE_MODULES for arg in ("--module", name)]
    steps = [
        ("tests", runner),
        ("catalogue", [python, TEST_RUNNER, *catalogue]),
        (
            "compile",
            [python, "-m", "compileall", "-q", "server.py", "backend", "tests"],
        ),
        ("quality", [python, "tools/quality_baseline.py"]),
        # A leftover conflict marker in the lines the branch adds (#4730).
        (
            "conflict-markers",
            [python, "scripts/check_conflict_markers.py", "--base", base],
        ),
    ]
    if js:
        files = sorted(
            path.relative_to(ROOT).as_posix() for path in ROOT.glob("tests/*.cjs")
        )
        steps.append(("node-tests", ["node", "--test", *files]))
    if workflows:
        mount = f"{ROOT}:/repo"
        docker = ["docker", "run", "--rm", "-v", mount, "-w", "/repo"]
        steps.append(("actionlint", [*docker, *ACTIONLINT, *workflows]))
    if specs:
        steps.append(("specs", [python, "scripts/spec_validate.py"]))
    return steps


def guard_steps() -> list[tuple[str, list[str]]]:
    """The generated-documents check, which rewrites a stale document in place and
    fails naming it, and the cross-cutting guard modules, about a minute together."""
    python = sys.executable
    modules = [arg for name in GUARD_MODULES for arg in ("--module", name)]
    return [
        ("docs", [python, "scripts/regenerate_docs.py", "--check", str(ROOT)]),
        ("guards", [python, TEST_RUNNER, *modules]),
    ]


def run_alone(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """--format-only and --guards: no test selection, so no other mode flag."""
    flags = (args.format_only, args.guards, args.fix_format, args.js, args.full)
    if sum(flags) > 1 or args.tests_since:
        parser.error("--format-only and --guards run alone (or with --base)")
    if args.guards:
        return run_steps(guard_steps())
    try:
        return format_step(args.base)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def since_green_run(sha: str, root: Path = ROOT) -> None:
    """Refuse a --tests-since commit this branch was not built on, or HEAD
    itself: after a rebase the earlier green run tested other develop code, and
    HEAD would select no test at all (#3813)."""
    commit = git("rev-parse", "--verify", f"{sha}^{{commit}}", cwd=root).strip()
    if commit == git("rev-parse", "HEAD", cwd=root).strip():
        raise CliError(f"--tests-since {sha} is HEAD; pass the green run's head")
    try:
        git("merge-base", "--is-ancestor", commit, "HEAD", cwd=root)
    except CliError:
        raise CliError(
            f"--tests-since {sha} is not an ancestor of HEAD (rebased since?); "
            "run without it"
        ) from None


def main(argv: list[str] | None = None) -> int:
    # Step output can hold characters a cp1252 console cannot encode (#2637);
    # like spec_validate.py and pr_state.py, write UTF-8 and never crash on it.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/develop")
    parser.add_argument("--js", action="store_true", help="always run the Node tests")
    parser.add_argument(
        "--fix-format",
        action="store_true",
        help="first format the changed Python files, and only those (#3382)",
    )
    parser.add_argument(
        "--format-only",
        action="store_true",
        help="format the changed Python files like --fix-format, then stop: "
        "no tests, compile or quality step (#4705)",
    )
    parser.add_argument(
        "--tests-since",
        metavar="SHA",
        help="select tests from SHA...HEAD only: the head of a green full run of "
        "this branch, before small follow-up commits (#3813)",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="run the full suite when the selector falls back to it (#3924)",
    )
    parser.add_argument(
        "--guards",
        action="store_true",
        help="run only the cheap repository-wide guards and the generated-documents "
        "check, whatever changed (#4714)",
    )
    args = parser.parse_args(argv)
    if args.format_only or args.guards:
        return run_alone(parser, args)
    try:
        if args.tests_since:
            since_green_run(args.tests_since)
        # Node tests and actionlint follow the test selection's diff.
        changed = changed_files(args.tests_since or args.base)
        # Spec validation is cheap and whole-tree: it follows --base (#3880).
        branch = changed_files(args.base) if args.tests_since else changed
        formatted = format_step(args.base) if args.fix_format else 0
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    js = args.js or any(path.endswith(JS_SUFFIXES) for path in changed)
    workflows = sorted(
        {
            path
            for path in changed
            if path.startswith(WORKFLOWS)
            and path.endswith((".yml", ".yaml"))
            and (ROOT / path).is_file()
        }
    )
    specs = any(path.startswith(SPECS) or SPEC_EVIDENCE.match(path) for path in branch)
    steps = build_steps(args.base, js, workflows, args.tests_since, specs, args.full)
    return max(run_steps(steps, {"quality": quality_env()}), formatted)


if __name__ == "__main__":
    sys.exit(main())
