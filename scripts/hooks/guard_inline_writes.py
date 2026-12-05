"""Claude Code PreToolUse hook: block a heredoc or inline script that writes a file (#4568).

Root AGENTS.md (#2723) says to write file content and edit scripts with the
Write or Edit tool, never through a heredoc or a `-c` one-liner: on the Windows
host the shell tool mangles encoding, line endings and backslashes. For the Bash
and PowerShell tools this hook blocks
- the body of a heredoc fed to an interpreter (python, node, bash, sh, perl,
  ruby, pwsh, powershell), and
- a shell segment that runs such an interpreter with an inline program
  (`python -c`, `node -e`, `pwsh -Command`, ...),
when that script text writes a file: `write_text(`, `open(..., 'w')`, `.write(`,
`writeFile(`, `Set-Content`, `Out-File` and the like. Read-only scripts such as
`python -c "print(...)"`, a script run by path and a commit-message heredoc
pass. Like the other guards it is a text safety net, not a parser. Exit 2 blocks.
"""

import json
import re
import sys

from guard_shell_backslashes import INLINE, INTERPRETER, _segments, split_heredocs

# Each repeat is bounded so a long command line cannot make the scan quadratic.
WRITES = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:write_text|write_bytes|createWriteStream)\s*\(",
        r"\b(?:write|append)File(?:Sync)?\s*\(",
        r"(?<!stdout)(?<!stderr)\.write\s*\(",
        r"""\bopen\s*\([^)]{0,300}?,\s*(?:mode\s*=\s*)?[rbu]*['"][rbt]*[wax+][rwabxt+]*['"]""",
        r"\b(?:Set|Add)-Content\b|\bOut-File\b",
        r"\[(?:System\.)?IO\.File\]::(?:Write|Append)",
    )
)


def _writes(text: str) -> bool:
    return any(pattern.search(text) for pattern in WRITES)


def _inline_write(segment: str) -> bool:
    words = segment.split()
    return (
        any(word in INLINE for word in words)
        and any(INTERPRETER.search(f" {word}") for word in words)
        and _writes(segment)
    )


def blocked(command: str) -> bool:
    heredocs, shell = split_heredocs(command)
    if any(INTERPRETER.search(line) and _writes(body) for line, body in heredocs):
        return True
    return any(_inline_write(segment) for segment in _segments(shell))


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    except ValueError:
        payload = None
    if not isinstance(payload, dict) or not isinstance(
        payload.get("tool_input") or {}, dict
    ):
        print("Blocked: unreadable hook input.", file=sys.stderr)
        return 2
    if payload.get("tool_name") not in ("Bash", "PowerShell"):
        return 0
    if blocked(str((payload.get("tool_input") or {}).get("command") or "")):
        print(
            "Blocked: this heredoc or inline script writes a file (#2723, #4568): "
            "the shell tool can change its encoding, line endings and backslashes. "
            "Write the file with the Write or Edit tool, or put the logic in a "
            "script written with Write and run it by path.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
