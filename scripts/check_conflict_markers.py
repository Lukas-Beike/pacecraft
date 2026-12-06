"""Refuse a leftover merge-conflict marker in the lines a branch adds (#4730).

    python scripts/check_conflict_markers.py [--base origin/develop]
    python scripts/check_conflict_markers.py [--base origin/develop] --pushed < refs

Compares a tip (HEAD, or each pushed tip with --pushed, which reads the pre-push
hook's `<local ref> <local sha> <remote ref> <remote sha>` lines from stdin and skips
deletions) with its fork point from --base and names each added line that
`git diff --check` reports as a leftover conflict marker (`<<<<<<<`, `=======`,
`>>>>>>>` or the diff3 `|||||||`); whitespace findings are left out, so the check
enforces markers only. A bare `=======` in a Markdown, text or reStructuredText file
is a heading underline unless the file holds another marker. Markdown, text and docs
are the files no test parses, where a scripted conflict resolution left a marker
twice. The pre-push hook and `scripts/check_changed.py` run it. Exit 0: none;
1: a marker (path:line printed); 2: bad base ref, bad ref line or git failure.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKER = "leftover conflict marker"
PROSE = (".md", ".txt", ".rst")
OBJECT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # A fixed git subcommand and revisions that revision_ok refuses to start with "-".
    return subprocess.run(  # NOSONAR
        ["git", *args],  # NOSONAR
        cwd=root,  # NOSONAR
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def revision_ok(value: str) -> bool:
    """A name or object id git reads as a revision, never as an option."""
    return bool(value) and not value.startswith("-")


def line_text(root: Path, rev: str, path: str, number: int) -> str:
    shown = git(root, "show", f"{rev}:{path}")
    lines = shown.stdout.split("\n")
    return lines[number - 1] if 0 < number <= len(lines) else ""


def find_markers(base: str, root: Path = ROOT, rev: str = "HEAD") -> list[str]:
    """`path:line` of each added line that is a leftover conflict marker."""
    if not (revision_ok(base) and revision_ok(rev)):
        raise ValueError("a revision may not start with '-'")
    fork = git(root, "merge-base", base, rev)
    if fork.returncode != 0:
        raise ValueError(f"no common commit of {base} and {rev}")
    # A rewritten file shows its added lines only, so old markers on the base stay unnamed.
    check = git(root, "diff", "--check", "--no-ext-diff", fork.stdout.strip(), rev)
    # Exit 2 means findings; a failure to run says so on stderr without a finding line.
    if check.returncode not in (0, 2):
        raise ValueError("git diff --check failed")
    found = [
        line.removesuffix(f": {MARKER}")
        for line in check.stdout.splitlines()
        if line.endswith(f": {MARKER}")
    ]
    return [place for place in found if not heading_underline(place, found, root, rev)]


def heading_underline(place: str, found: list[str], root: Path, rev: str) -> bool:
    """A bare `=======` of a prose file that no other marker of the file accompanies."""
    path = place.rpartition(":")[0]
    if not path.endswith(PROSE):
        return False
    # Every finding of the file is a bare "=======": no "<<<<<<<", ">>>>>>>" or "|||||||".
    return all(
        line_text(root, rev, path, int(other.rpartition(":")[2])).strip() == "======="
        for other in found
        if other.rpartition(":")[0] == path
    )


def pushed_tips(updates: str) -> list[str]:
    """The tips a push sends, from the hook's lines; deletions have none."""
    tips = []
    for line in updates.splitlines():
        if not line.strip():
            # No pushed refs (a push with nothing to send) leaves only a blank line.
            continue
        parts = line.split()
        if len(parts) != 4 or not OBJECT_ID.fullmatch(parts[1]):
            raise ValueError("bad pushed ref line")
        if set(parts[1]) != {"0"}:
            tips.append(parts[1])
    return tips


def main(
    argv: list[str] | None = None, root: Path = ROOT, stdin: str | None = None
) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--base", default="origin/develop")
    parser.add_argument("--pushed", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.pushed:
            updates = sys.stdin.read() if stdin is None else stdin
            tips = pushed_tips(updates)
        else:
            tips = ["HEAD"]
        found = [place for tip in tips for place in find_markers(args.base, root, tip)]
    except ValueError as error:
        print(f"Conflict-marker check could not run: {error}", file=sys.stderr)
        return 2
    for place in dict.fromkeys(found):
        print(f"{place}: {MARKER}", file=sys.stderr)
    if found:
        print(
            "Push blocked: a conflict marker is left in the lines this branch adds "
            "(see above). Resolve the conflict, then commit again.",
            file=sys.stderr,
        )
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
