"""Refuse a leftover merge-conflict marker in the lines a branch adds (#4730).

    python scripts/check_conflict_markers.py [--base origin/develop]

Compares HEAD with its fork point from --base and names each added line that
`git diff --check` reports as a leftover conflict marker (`<<<<<<<`, `=======`,
`>>>>>>>` or the diff3 `|||||||`); whitespace findings are left out, so the check
enforces markers only. Markdown, text and docs are the files no test parses, where a
scripted conflict resolution left a marker twice. The pre-push hook and
`scripts/check_changed.py` run it. Exit 0: none; 1: a marker (path:line printed);
2: bad base ref or git failure.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKER = "leftover conflict marker"


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def find_markers(base: str, root: Path = ROOT) -> list[str]:
    """`path:line` of each added line that is a leftover conflict marker."""
    fork = git(root, "merge-base", base, "HEAD")
    if fork.returncode != 0:
        raise ValueError(f"no common commit of {base} and HEAD")
    # A rewritten file shows its added lines only, so old markers on the base stay unnamed.
    check = git(root, "diff", "--check", "--no-ext-diff", fork.stdout.strip(), "HEAD")
    # Exit 2 means findings; a failure to run says so on stderr without a finding line.
    if check.returncode not in (0, 2):
        raise ValueError("git diff --check failed")
    return [
        line.removesuffix(f": {MARKER}")
        for line in check.stdout.splitlines()
        if line.endswith(f": {MARKER}")
    ]


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--base", default="origin/develop")
    args = parser.parse_args(argv)
    try:
        found = find_markers(args.base, root)
    except ValueError as error:
        print(f"Conflict-marker check could not run: {error}", file=sys.stderr)
        return 2
    for place in found:
        print(f"{place}: leftover conflict marker", file=sys.stderr)
    if found:
        print(
            "Push blocked: a conflict marker is left in the lines this branch adds "
            "(see above). Resolve the conflict, then commit again.",
            file=sys.stderr,
        )
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
