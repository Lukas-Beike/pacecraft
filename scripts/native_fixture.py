"""Run named browser specs, each against its own fresh native fixture (#4883).

    <venv>/bin/python scripts/native_fixture.py [--project desktop]
        [--today YYYY-MM-DD] [--seed] [--base REF]
        (--spec e2e/<name>.spec.js ... | --changed)

For a Linux host without Docker (docs/testing.md); run it with the interpreter
that has `sqlcipher3` installed, which also starts the fixtures. Every spec gets a
new disposable fixture in its own temporary directory, started unseeded as in CI
(`--seed` opts into the demo data). The helper starts the fixture itself, keeps
its PID, and stops only that PID when the spec ends, on an error and on SIGTERM
or SIGHUP; it never matches other processes by name, so a fixture of another
lane survives. `--changed` selects the e2e specs the diff against `--base`
(default origin/develop) adds or changes. Exit 0: every spec passed; 1: a spec
failed or its fixture did not start; 2: bad input.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Iterable
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FAKE_PASSWORD = "e2e-fixture-password-1234"
PROJECTS = ("desktop", "mobile", "tablet-landscape")
REF = re.compile(r"[A-Za-z0-9][\w./-]*")
READY_SECONDS = 45
HOST_ENV = frozenset(
    {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "TZ",
        "TMPDIR",
        "PYTHONPATH",
        "DISPLAY",
        "PLAYWRIGHT_BROWSERS_PATH",
        "XDG_CACHE_HOME",
        "XDG_RUNTIME_DIR",
    }
)
RESULTS = Path(tempfile.gettempdir()) / "native-fixture-results"
LIVE: list[subprocess.Popen] = []  # the fixtures this run started, until stopped


class FixtureStartError(RuntimeError):
    """The fixture of one spec did not become ready."""


def known_specs() -> dict[str, Path]:
    """The specs of this checkout by name; only these ever reach a command."""
    return {p.relative_to(ROOT).as_posix(): p for p in (ROOT / "e2e").glob("*.spec.js")}


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def changed_specs(base: str) -> list[str]:
    """Specs under e2e/ that differ from the merge base or are untracked."""

    def git(*args: str) -> list[str]:
        out = subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, encoding="utf-8", check=True
        )
        return out.stdout.split()

    names = set(git("diff", "--name-only", git("merge-base", base, "HEAD")[0]))
    names |= set(git("ls-files", "--others", "--exclude-standard"))
    return sorted(names & known_specs().keys())


def pinned_day(spec: Path, today: date | None) -> date | None:
    """The day a spec runs on. Only a spec built on e2e/helpers/today.js moves its
    browser clock to the pinned day; for any other spec a pinned fixture day
    disagrees with the browser's real day and fails it on a clean develop (#4883)."""
    if today and "helpers/today" not in spec.read_text(encoding="utf-8"):
        print(f"{spec.name}: no helpers/today.js; run on the real day, --today ignored")
        return None
    return today


def host_env() -> dict[str, str]:
    """Only the host settings a process needs; a provider key or a backup path of
    the shell never reaches the fixture or the browser."""
    return {k: v for k, v in os.environ.items() if k in HOST_ENV}


def fixture_env(
    data_dir: Path, port: int, seed: bool, today: date | None
) -> dict[str, str]:
    env = host_env()
    env.update(
        AI_COACH_DISPOSABLE_FIXTURE="1",
        PORT=str(port),
        FIXTURE_APP_DIR=str(ROOT),
        FIXTURE_DATA_DIR=str(data_dir),
        BACKUP_DIR=str(data_dir.parent / "backups"),
    )
    if seed:
        env["FIXTURE_AUTO_SEED"] = "1"
    if today:
        env["FIXTURE_TODAY"] = today.isoformat()
    return env


def browser_env(port: int, scratch: Path, today: date | None) -> dict[str, str]:
    env = host_env()
    env.update(
        E2E_BASE_URL=f"http://127.0.0.1:{port}",
        E2E_APP_PASSWORD=FAKE_PASSWORD,
        E2E_AUTH_STATE_PATH=str(scratch / "state.json"),
        PLAYWRIGHT_HTML_OUTPUT_DIR=str(scratch / "report"),
    )
    if today:
        env["E2E_TODAY"] = today.isoformat()
    return env


def wait_ready(proc: subprocess.Popen, port: int) -> bool:
    """True once the fixture answers; False when it exited or never answered."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + READY_SECONDS
    while proc.poll() is None and time.monotonic() < deadline:
        try:
            for path in ("/api/health", "/"):
                with opener.open(f"http://127.0.0.1:{port}{path}", timeout=2) as reply:
                    if reply.status != 200:
                        raise OSError
            return True
        except OSError:
            time.sleep(0.5)
    return False


def stop(proc: subprocess.Popen) -> None:
    """Stop the process this helper started, by its PID object, never by name."""
    if proc in LIVE:
        LIVE.remove(proc)
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def start_fixture(
    seed: bool, scratch: Path, today: date | None
) -> tuple[subprocess.Popen, int]:
    """A ready fixture and its port. A start that loses its port to another process
    exits at once, so it is retried on a new port with new data (three tries)."""
    tail = ""
    for attempt in range(3):
        port = free_port()
        data_dir = scratch / f"{attempt}" / "coach-fixture-data"
        data_dir.mkdir(parents=True)
        log = scratch / f"fixture-{attempt}.log"
        with log.open("wb") as sink:
            proc = subprocess.Popen(
                [sys.executable, str(ROOT / "e2e/fixture_runtime.py")],
                cwd=ROOT,
                env=fixture_env(data_dir, port, seed, today),
                stdout=sink,
                stderr=subprocess.STDOUT,
            )
            LIVE.append(proc)  # main's finally stops it on any later signal
        print(f"fixture pid {proc.pid} on port {port}", flush=True)
        if wait_ready(proc, port):
            return proc, port
        stop(proc)
        tail = "\n".join(log.read_text(errors="replace").splitlines()[-8:])
    raise FixtureStartError(tail)


def pick(value: str, options: Iterable[str]) -> str:
    """The option equal to `value`: what reaches a command is the checkout's own
    string, never the argument that selected it."""
    for option in options:
        if option == value:
            return option
    raise ValueError(value)


def run_spec(requested: str, spec: Path, args: argparse.Namespace) -> int:
    name = pick(requested, known_specs())
    project = pick(args.project, PROJECTS)
    today = pinned_day(spec, args.today)
    with tempfile.TemporaryDirectory(prefix="native-fixture-") as scratch_name:
        scratch = Path(scratch_name)
        try:
            proc, port = start_fixture(args.seed, scratch, today)
        except FixtureStartError as error:
            print(f"{name}: the fixture did not start:\n{error}", file=sys.stderr)
            return 1
        RESULTS.mkdir(exist_ok=True)
        results = Path(tempfile.mkdtemp(prefix=f"{spec.stem}-", dir=RESULTS))
        try:
            code = subprocess.run(
                [
                    "node",
                    "node_modules/@playwright/test/cli.js",
                    "test",
                    re.escape(name) + "$",
                    "--project",
                    project,
                    "--workers=1",
                    "--pass-with-no-tests",  # a spec with no @responsive test on mobile
                    "--output",
                    str(results),
                ],
                cwd=ROOT,
                env=browser_env(port, scratch, today),
                check=False,
            ).returncode
        finally:
            stop(proc)
    if code:
        print(f"{name}: traces and screenshots in {results}")
    else:
        shutil.rmtree(results, ignore_errors=True)
    return code


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--project", choices=PROJECTS, default="desktop")
    parser.add_argument(
        "--spec", action="append", default=[], help="e2e/<name>.spec.js"
    )
    parser.add_argument("--changed", action="store_true")
    parser.add_argument("--base", default="origin/develop")
    parser.add_argument("--today", type=date.fromisoformat)
    parser.add_argument(
        "--seed", action="store_true", help="demo data, as FIXTURE_AUTO_SEED=1"
    )
    args = parser.parse_args(argv)
    if (ROOT / ".env").exists():  # the server would load it into the fixture
        parser.error(
            "the checkout holds a local settings file; the fixture never runs with one"
        )
    if args.changed:
        if not REF.fullmatch(args.base):
            parser.error(f"not a git ref: {args.base}")
        try:
            args.spec += changed_specs(args.base)
        except subprocess.CalledProcessError:
            parser.error(f"cannot compare with {args.base}")
    bad = [s for s in args.spec if s not in known_specs()]
    if bad:
        parser.error(f"not an e2e spec: {', '.join(bad)}")
    args.spec = list(dict.fromkeys(args.spec))
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse(sys.argv[1:] if argv is None else argv)
    if not args.spec:
        print("No spec selected; nothing to run.")
        return 0
    for name in (signal.SIGTERM, signal.SIGHUP):  # raise, so the finally blocks run
        signal.signal(name, lambda *_: sys.exit(143))
    specs = known_specs()
    try:
        failed = [n for n in args.spec if run_spec(n, specs[n], args) != 0]
    finally:
        while LIVE:  # stop() takes the process off the list
            stop(LIVE[-1])
    for name in failed:
        print(f"FAILED {args.project}: {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
