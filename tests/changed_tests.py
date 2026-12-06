"""Select the Python test modules a local change can affect.

Local runs use this to skip unaffected modules. CI runs every shard, except on a
documentation-only pull request, where this selection is all it runs. A test
module is selected when its own file changed, when it transitively imports a
changed repository module, or when a string literal in it (or in a test support
module it imports) names the changed path, a parent directory of it, its file
name, or its dotted module name. The literal rule catches source-scanning
contract tests and ``mock.patch("backend...")`` targets that imports miss.
A bare top-level directory name only counts in a module that iterates
directories. A module whose literals name a changed data file under backend/
counts as changed. Every change selects the REPOSITORY_WIDE checks of tracked
files; a changed Python file anywhere under backend/ also selects the
BACKEND_GUARDS (#4706). Imports reached
only through ``server.py`` count only when ``server.py`` or a module under
SERVER_WIRED_PATHS changed: app-wide tests then
stay in CI unless they import the changed module another way. Changes under
FULL_SUITE_PATHS, a source that cannot be parsed, or a selection of at least
FULL_SUITE_SHARE of the test modules select the whole suite (returned as
``None``).
"""

from __future__ import annotations

import ast
import subprocess
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"

# Paths whose change affects most of the suite or its harness. A trailing slash
# marks a directory prefix; anything else is an exact path or a file prefix.
FULL_SUITE_PATHS = (
    # Connection, bootstrap and migrations sit under every database test.
    "backend/db/manager.py",
    "backend/db/bootstrap.py",
    "backend/db/migrations.py",
    "tests/run_tests.py",
    "tests/changed_tests.py",
    "tests/support.py",
    "tests/server_test_support.py",
    "requirements",
    "Dockerfile",
    "pyproject.toml",
)
# Slow tooling modules run locally only when one of their own inputs changed;
# CI runs them on every PR (on a docs-only one when selected, via --with-heavy).
# Each maps to the path prefixes it guards.
HEAVY_MODULES = {
    "test_fixture_standard_data": (
        "e2e/",
        "tests/fixtures/",
        "tests/server_test_support.py",
        "tests/test_fixture_standard_data.py",
    ),
    "test_ci_contracts": (
        ".github/",
        "Dockerfile",
        "pyproject.toml",
        "requirements",
        "playwright.config.cjs",
        "scripts/run_browser_tests.py",
        "scripts/run_sqlcipher_tests.py",
        "tests/run_sqlcipher_tests.ps1",
        "tests/fixtures/quality_baseline.json",
        # Required members of the container suite it checks.
        "tests/test_container_delivery.py",
        "tests/test_db_manager.py",
        "tests/test_security_resource_limits.py",
        "tests/test_session_auth_cache.py",
        "tests/run_tests.py",
        "tests/changed_tests.py",
        "tests/test_durations.json",
        "tests/test_ci_contracts.py",
    ),
}
# A changed fixture selects every test whose sources, or the modules it
# imports, name the fixtures directory as a path segment: loaders build fixture
# paths from parts, so the file name alone would miss them. A fixture in a
# subdirectory also needs that subdirectory named the same way by the module or
# a module it imports, unless one of them scans directories (#2516).
FIXTURES = "tests/fixtures/"
# Fixtures read only by their full name, never through a loader: they select
# the modules that name them, not every fixture reader (#4559).
NAMED_FIXTURES = frozenset({"tests/fixtures/quality_baseline.json"})
# Tests that reach their subject only through server.py's wiring follow these
# modules and their direct imports: the diagnostics report imports each
# section's producer, the wiring modules build those reached through the app
# context (#4557).
WIRED_SUBJECTS = {
    "test_prod_checks": (
        "backend.diagnostics.report",
        "backend.diagnostics.wiring",
        "backend.nutrition.wiring",
        "backend.nutrition.diary",
        "backend.sync.garmin_wiring",
        "backend.performance.wiring",
        "backend.coach.tool_wiring",
    ),
}
# Tests that check tracked files across the repository (line endings, guidance
# links to files such as tests/fixtures/providers/README.md), so any changed
# path can break them: every change selects them (#2502).
REPOSITORY_WIDE = ("test_line_endings", "test_ai_docs_contract")
# Cheap cross-cutting guards of the backend (a package cycle, a method module's
# card pin) that no import of the changed module reaches: any changed
# Python file under backend/ (any depth) selects them, so a focused local run
# does not leave them to CI (#4706).
BACKEND_GUARDS = ("test_backend_layer_contracts", "test_performance_method_cards")
CHECKS_EVERY_FILE = "checks every tracked file"
GUARDS_BACKEND = "guards every backend module"
# A selection this large saves little time; run everything and say why.
FULL_SUITE_SHARE = 0.8
# Too generic to identify one file by name alone.
GENERIC_NAMES = frozenset({"__init__.py", "AGENTS.md", "SKILL.md", "README.md"})
SOURCE_GLOBS = (
    "server.py",
    "backend/**/*.py",
    "tests/*.py",
    "scripts/*.py",
    "tools/*.py",
)
# Changes here are exercised mostly through the app that server.py assembles.
SERVER_WIRED_PATHS = ("server.py", "backend/http_api/", "backend/runtime/")
SCAN_CALLS = frozenset(
    {"glob", "iglob", "rglob", "iterdir", "walk", "listdir", "scandir"}
)
# The modules whose scanning functions a bare call names after a from-import.
SCAN_MODULES = frozenset({"os", "glob", "pathlib"})
COMPOSITION_ROOT = "server"


def _git(*args: str, root: Path) -> list[str]:
    output = subprocess.run(
        ["git", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",  # a non-ASCII path left stdout None on Windows (#2895)
        errors="replace",
    ).stdout
    return [line.strip() for line in output.splitlines() if line.strip()]


def changed_paths(base: str, root: Path = ROOT) -> list[str]:
    """Committed, staged, unstaged, and untracked paths since the merge base."""
    merge_base = _git("merge-base", base, "HEAD", root=root)[0]
    paths = _git("diff", "--name-only", "--no-renames", merge_base, root=root)
    paths += _git("ls-files", "--others", "--exclude-standard", root=root)
    return sorted(set(paths))


def _module_name(path: Path, root: Path) -> str:
    relative = path.relative_to(root).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    if parts[0] == "tests":
        parts.pop(0)  # tests run with tests/ on sys.path
    return ".".join(parts)


def _path_literals(value: str) -> set[str]:
    """The path forms a string literal names; a glob such as "backend/**/*.py"
    also names its directory (#2887)."""
    literal = value.strip().replace("\\", "/").removeprefix("./")
    if not literal or "\n" in literal or len(literal) >= 200:
        return set()
    base = literal.split("*")[0].strip("/") if "*" in literal else ""
    return {literal.strip("/"), base} - {""}


def _scans(tree: ast.AST) -> bool:
    """Whether a module scans directories (#3727).

    A scan is a call: ``os.walk(...)``, ``path.rglob(...)``, or a bare
    ``listdir(...)`` imported from os, glob or pathlib. A variable or a method
    named ``walk``, and ``ast.walk``, are no directory scan.
    """
    calls = [node.func for node in ast.walk(tree) if isinstance(node, ast.Call)]
    if any(_attribute_scan(func) for func in calls):
        return True
    # The local names of scanning functions imported from those modules, so an
    # alias (``from glob import glob as g``) counts too.
    imported = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module in SCAN_MODULES
        for alias in node.names
        if alias.name in SCAN_CALLS
    }
    return any(isinstance(func, ast.Name) and func.id in imported for func in calls)


def _attribute_scan(func: ast.expr) -> bool:
    """Whether a call's function is a scanning method, ``ast.walk`` aside."""
    return (
        isinstance(func, ast.Attribute)
        and func.attr in SCAN_CALLS
        and not (isinstance(func.value, ast.Name) and func.value.id == "ast")
    )


class _Source:
    def __init__(self, path: Path, root: Path):
        self.module = _module_name(path, root)
        self.path = path.relative_to(root).as_posix()
        self.package = path.name == "__init__.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        self.imports: set[str] = set()
        self.literals: set[str] = set()
        self.scans = _scans(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                base = self._absolute(node)
                self.imports.add(base)
                self.imports.update(f"{base}.{alias.name}" for alias in node.names)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.literals.update(_path_literals(node.value))

        # Path segments of the path-like literals, for the fixture rule.
        self.segments = {
            part
            for literal in self.literals
            if " " not in literal
            for part in literal.split("/")
        }

    def _absolute(self, node: ast.ImportFrom) -> str:
        if not node.level:
            return node.module or ""
        parts = self.module.split(".")
        keep = len(parts) - node.level + (1 if self.package else 0)
        return ".".join(parts[: max(keep, 0)] + ([node.module] if node.module else []))


def _load_sources(root: Path) -> dict[str, _Source]:
    sources = {}
    for pattern in SOURCE_GLOBS:
        for path in sorted(root.glob(pattern)):
            source = _Source(path, root)
            sources[source.module] = source
    # `from tests import run_tests` names the same module as `import run_tests`,
    # and tests that put scripts/ or tools/ on sys.path import them bare.
    for name in list(sources):
        if name.startswith("test") or "." not in name:
            sources.setdefault(f"tests.{name}", sources[name])
        if name.startswith(("scripts.", "tools.")):
            sources.setdefault(name.partition(".")[2], sources[name])
    return sources


def _resolve(name: str, sources: dict[str, _Source]) -> list[str]:
    """The module ``name`` loads plus its parent packages, which import runs too."""
    while name and name not in sources:
        name = name.rpartition(".")[0]
    resolved = []
    while name:
        if name in sources:
            resolved.append(sources[name].module)
        name = name.rpartition(".")[0]
    return resolved


def _closure(
    module: str, sources: dict[str, _Source], through_server: bool
) -> set[str]:
    seen: set[str] = set()
    pending = [module]
    while pending:
        current = pending.pop()
        if current == COMPOSITION_ROOT and not through_server:
            continue
        for name in sources[current].imports:
            for resolved in _resolve(name, sources):
                if resolved not in seen:
                    seen.add(resolved)
                    pending.append(resolved)
    return seen


def _needles(path: str) -> tuple[set[str], set[str]]:
    """Literals that name ``path``: exact values, and dotted-module prefixes."""
    parts = path.split("/")
    exact = {"/".join(parts[:index]) for index in range(1, len(parts) + 1)}
    exact |= {"/".join(parts[index:]) for index in range(1, len(parts))}
    if parts[-1] in GENERIC_NAMES and len(parts) > 1:
        exact.discard(parts[-1])
    dotted = set()
    if path.endswith(".py"):
        module = ".".join(Path(path).with_suffix("").parts)
        dotted.add(module.removesuffix(".__init__").removeprefix("tests."))
    return exact, dotted


def _names(source: _Source, literal: str, exact: set[str], dotted: set[str]) -> bool:
    if "/" not in literal and "." not in literal and not source.scans:
        return False  # a bare directory name names nothing without a scan
    return literal in exact or any(
        literal == module or literal.startswith(module + ".") for module in dotted
    )


def full_suite_reason(paths: list[str]) -> str | None:
    for path in paths:
        for prefix in FULL_SUITE_PATHS:
            if path == prefix.rstrip("/") or path.startswith(prefix):
                return f"{path} matches full-suite path {prefix}"
    return None


def node_tests(paths: list[str], root: Path = ROOT) -> list[str]:
    """The node harness tests that load a changed ``public/*.js`` file by name,
    through ``extractFunctions("nutrition.js", …)`` or
    ``require("../public/format.js")``; CI's browser job runs them (#3496)."""
    needles = {
        f'{lead}{Path(path).name}"'
        for path in paths
        if path.startswith("public/") and path.endswith(".js")
        for lead in ('"', "/")
    }
    return sorted(
        test.relative_to(root).as_posix()
        for test in (root / "tests").glob("*.test.cjs")
        if any(needle in test.read_text(encoding="utf-8") for needle in needles)
    )


def heavy_skips(paths: list[str]) -> dict[str, str]:
    """Return {heavy module: reason} for slow modules no changed path guards."""
    return {
        module: f"slow tooling module; CI runs it, none of {', '.join(inputs)} changed"
        for module, inputs in HEAVY_MODULES.items()
        if not any(path.startswith(prefix) for path in paths for prefix in inputs)
    }


def select_modules(
    paths: list[str], root: Path = ROOT
) -> tuple[dict[str, str] | None, str]:
    """Return {test module: reason}, or None and the reason to run everything."""
    reason = full_suite_reason(paths)
    if reason:
        return None, reason
    try:
        sources = _load_sources(root)
    except SyntaxError as error:
        return None, f"cannot parse {error.filename}"
    # Deleted or renamed modules count too: a lazy import of one still breaks.
    changed_modules = {
        _module_name(root / path, root): path for path in paths if path.endswith(".py")
    }
    needles = {path: _needles(path) for path in paths}
    fixtures = [
        p.removeprefix(FIXTURES)
        for p in paths
        if p.startswith(FIXTURES) and p not in NAMED_FIXTURES
    ]
    folders = (
        None
        if any("/" not in fixture for fixture in fixtures)
        else {fixture.split("/")[0] for fixture in fixtures}
    )
    for path, (exact, dotted) in needles.items():
        if path.endswith(".py") or not (
            path.startswith("backend/") or path in NAMED_FIXTURES
        ):
            continue
        for source in sources.values():
            if not source.path.startswith("tests/") and any(
                _names(source, x, exact, dotted) for x in source.literals
            ):
                changed_modules.setdefault(source.module, path)
    gone = {m for m in changed_modules if m not in sources}
    through_server = any(
        path == prefix or path.startswith(prefix)
        for path in paths
        for prefix in SERVER_WIRED_PATHS
    )
    backend_changed = any(
        path.startswith("backend/") and path.endswith(".py") for path in paths
    )
    selected: dict[str, str] = {}
    for module, source in sources.items():
        if module != source.module or not Path(source.path).name.startswith("test_"):
            continue
        if source.path in paths:
            selected[module] = f"changed {source.path}"
            continue
        # Any changed path can break a repository-wide check (#2502).
        if module in REPOSITORY_WIDE and paths:
            selected[module] = CHECKS_EVERY_FILE
            continue
        if module in BACKEND_GUARDS and backend_changed:
            selected[module] = GUARDS_BACKEND
            continue
        reach = _closure(module, sources, through_server)
        for subject in WIRED_SUBJECTS.get(module, ()):
            if subject in sources:
                reach.add(subject)
                for name in sources[subject].imports:
                    reach.update(_resolve(name, sources))
        hit = next(
            (changed_modules[m] for m in sorted(reach) if m in changed_modules), None
        )
        if not hit and gone:
            names = source.imports.union(*(sources[m].imports for m in reach))
            hit = next(
                (
                    changed_modules[m]
                    for m in sorted(gone)
                    if any(n == m or n.startswith(m + ".") for n in names)
                ),
                None,
            )
        if hit:
            selected[module] = f"imports {hit}"
            continue
        texts = [source] + [
            sources[m] for m in sorted(reach) if sources[m].path.startswith("tests/")
        ]
        for path, (exact, dotted) in needles.items():
            owner = next(
                (
                    s
                    for s in texts
                    if any(_names(s, x, exact, dotted) for x in s.literals)
                ),
                None,
            )
            if owner:
                selected[module] = f"{owner.path} names {path}"
                break
        if module in selected or not fixtures:
            continue
        texts = [source, *(sources[m] for m in sorted(reach))]
        owner = next((s for s in texts if "fixtures" in s.segments), None)
        if owner and (
            folders is None or any(s.scans or folders & s.segments for s in texts)
        ):
            selected[module] = f"{owner.path} names {FIXTURES.rstrip('/')}"
    total = sum(
        1
        for module, source in sources.items()
        if module == source.module and Path(source.path).name.startswith("test_")
    )
    if total and len(selected) >= FULL_SUITE_SHARE * total:
        # Name the changed path behind most of them (#3924).
        paths_hit = Counter(
            why.rsplit(" ", 1)[-1]
            for why in selected.values()
            if why not in (CHECKS_EVERY_FILE, GUARDS_BACKEND)
        )
        top = paths_hit.most_common(1)
        lead = f", most through {top[0][0]}" if top else ""
        return (
            None,
            f"{len(selected)} of {total} test modules affected{lead}; full suite",
        )
    return selected, f"{len(selected)} modules affected by {len(paths)} paths"
