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
pass; so do `cat > file <<EOF` and `tee`, which the issue leaves out (the
interpreter scripts are what it names). It also blocks an in-place edit by
`sed -i` or `perl -i` wherever the command is, repository or not (#4699); a
deliberately disguised name, `$S -i` or `subprocess.run(['sed', '-i', ...])`
passes. Commit and PR text mentioning these
words belongs in `-F` or `--body-file`. Like the other guards it is a text
safety net, not a parser. Exit 2 blocks.
"""

import json
import re
import shlex
import sys
from itertools import dropwhile
from pathlib import Path

from guard_shell_backslashes import (
    INLINE,
    INTERPRETER,
    _segments,
    _unquoted_heredocs,
    split_heredocs,
)

# Every repeat is bounded so a long command line cannot make the scan slow.
MODE = r"""['"][rbt]*[wax+][rwabxt+]*['"]"""
# A path argument may hold one level of brackets: open(os.path.join(a, 'b'), 'w').
ARGUMENT = r"(?:[^()]|\([^()]{0,80}\)){0,200}?"
# Not the streams of the process or of a buffer in memory.
STREAM_WRITE = (
    r"(?<!stdout)(?<!stderr)(?<!stdin)(?<!\.buffer)(?<!StringIO\(\))"
    r"\.write(?:lines)?\s*\("
)
WRITES = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"\b(?:write_text|write_bytes|createWriteStream)\s*\(",
        r"\b(?:write|append)File(?:Sync)?\s*\(",
        STREAM_WRITE,
        rf"\bopen\s*\({ARGUMENT},\s{{0,20}}(?:mode\s*=\s*)?[rbu]*{MODE}",
        rf"\bopen\s*\(\s{{0,20}}mode\s*=\s*{MODE}",
        rf"\.open\s*\(\s{{0,20}}(?:mode\s*=\s*)?{MODE}",
        r"\b(?:Set|Add)-Content\b|\bOut-File\b",
        r"\[(?:System\.)?IO\.File\]::(?:Write|Append)",
    )
)
INLINE_FLAGS = INLINE | {"-p", "-pe", "-ne", "--print"}
# In-place edits (#4699): `sed -i`, `sed -Ei`, `sed --in-place` (and its
# abbreviations, `--i` being the only long option starting with i), `perl -pi -e`,
# `perl -0777pi`. The cluster before the `i` holds only switches without an
# argument, so `perl -Mwarnings` and `sed -n` are not read as in-place flags.
# Each entry: the command name, its in-place flags, whether it is perl.
TOOLS = (
    (re.compile(r"g?sed(?:\.exe)?"), re.compile(r"-[nErsuzb]*i|--i"), False),
    (
        re.compile(r"perl[\d.]*(?:\.exe)?"),
        re.compile(r"-[0-9acfglnpsStTuUwWX]*i"),
        True,
    ),
)
# A command that only names or searches for these words does not run them.
READ_ONLY = frozenset(
    {"grep", "egrep", "fgrep", "rg", "ag", "ack", "echo", "printf", "man"}
    | {"which", "type", "whereis", "git", "gh", "ssh", "docker"}
)
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "eval"})
SUBSTITUTIONS = ("$(", "<(", "`")
ASSIGNMENT = re.compile(r"\w{1,64}=")
MAX_SHLEX = 100_000  # shlex is quadratic in one long word


def _writes(text: str) -> bool:
    return any(pattern.search(text) for pattern in WRITES)


def _inline_write(segment: str) -> bool:
    """An interpreter followed by an inline-program flag, with a write in the text."""
    words = segment.split()
    start = next(
        (i for i, word in enumerate(words) if INTERPRETER.search(f" {word}")), None
    )
    return (
        start is not None
        and any(word in INLINE_FLAGS for word in words[start + 1 :])
        and _writes(segment)
    )


def _words(segment: str) -> list[str]:
    if len(segment) <= MAX_SHLEX:
        try:
            return shlex.split(segment)
        except ValueError:
            pass
    return segment.split()


def _tool(word: str):
    name = Path(word.lstrip("($`{'\"")).name.lower()
    return next((tool for tool in TOOLS if tool[0].fullmatch(name)), None)


def _has_in_place_flag(words: list[str]) -> bool:
    """One pass: the flags of the last sed or perl word apply until a command
    substitution starts, and for perl until its script or file argument."""
    flags, perl, takes_argument = None, False, False
    for word in words:
        if (tool := _tool(word)) is not None:
            _, flags, perl = tool
        elif word.startswith(SUBSTITUTIONS):
            flags = None
        elif flags is not None:
            if flags.match(word):
                return True
            if perl and not word.startswith("-") and not takes_argument:
                flags = None  # the rest belongs to the script
        takes_argument = word.startswith("-") and word.endswith(tuple("eEIMm"))
    return False


def _in_place(segment: str, nested: bool = False) -> bool:
    """`sed -i` or `perl -i` in a shell segment, also behind `xargs`, `find -exec`
    or `sudo`, and in the quoted script of a shell (`sh -c '...'`, `eval`), one
    level deep; a quoted script that holds ` -i ` as text stays one word and passes."""
    lowered = segment.lower()
    if "sed" not in lowered and "perl" not in lowered:
        return False
    words = _words(segment)
    command = next((word for word in words if not ASSIGNMENT.match(word)), "")
    if Path(command).name.lower() in READ_ONLY:
        # Only a command substitution can still run sed or perl.
        words = list(dropwhile(lambda word: not word.startswith(SUBSTITUTIONS), words))
    if _has_in_place_flag(words):
        return True
    shell = False
    for word in words:
        if (
            shell
            and not nested
            and " " in word
            and any(_in_place(part, True) for part in _segments(word))
        ):
            return True
        shell = shell or Path(word).name in SHELLS
    return False


def _feeds_interpreter(line: str) -> bool:
    """The command that opens the heredoc, or the one it is piped into
    (`cat <<EOF | python -`), runs an interpreter; other commands on the same
    line, before it or after `&&` or `;`, do not count."""
    opener = next(_unquoted_heredocs(line), None)  # a quoted `<<` is no heredoc
    if opener is None:
        return False
    before, after = line[: opener.start()], line[opener.start() :]
    head, *rest = _segments(after)
    # What follows the opening command is its pipe target only after a `|`.
    piped = rest[0] if rest and after[len(head) : len(head) + 1] == "|" else ""
    return any(INTERPRETER.search(text) for text in (_segments(before)[-1], piped))


def blocked(command: str) -> bool:
    heredocs, shell = split_heredocs(command)
    if any(
        _feeds_interpreter(line)
        and (_writes(body) or any(_in_place(s) for s in _segments(body)))
        for line, body in heredocs
    ):
        return True
    # A backslash before a newline continues the command line.
    return any(
        _inline_write(segment) or _in_place(segment)
        for segment in _segments(shell.replace("\\\n", " "))
    )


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
            "Blocked: this heredoc, inline script or in-place edit writes a file (#2723, #4568, #4699): "
            "the shell tool can change its encoding, line endings and backslashes. "
            "Write the file with the Write or Edit tool, or put the logic in a "
            "script written with Write and run it by path; commit and PR text "
            "goes in a file for -F or --body-file.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
