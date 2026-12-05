"""The agent shell hook blocks heredocs and inline scripts that write files (#4568)."""

import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "scripts/hooks/guard_inline_writes.py"
SHELLS = ("Bash", "PowerShell")
BLOCKED = (
    # The case of the issue: a heredoc script that opens a file for writing.
    "python - <<'EOF'\nopen('a.txt', 'w').write('x')\nEOF",
    "python - <<'EOF'\np.write_text(s, encoding='utf-8')\nEOF",
    "python3.12 - <<EOF\nwith open(p, mode='wb') as f:\n    f.write(b'x')\nEOF",
    'python - <<"PY"\nopen(p, "a").close()\nPY',
    "python - <<'EOF'\nopen(p, 'r+').write(t)\nEOF",
    "cat <<'EOF' | python -\npath.write_bytes(b'')\nEOF",
    "node - <<'EOF'\nrequire('fs').writeFileSync('a', 'b')\nEOF",
    "node - <<'EOF'\nfs.appendFile('a', 'b', cb)\nEOF",
    "pwsh - <<'EOF'\nSet-Content -Path a.txt -Value x\nEOF",
    # Inline programs.
    "python -c \"open('a', 'w').write('x')\"",
    'python -c \'from pathlib import Path; Path("a").write_text("x")\'',
    "cd repo && python3 -c \"f = open('a', 'x'); f.close()\"",
    "node -e \"require('fs').writeFileSync('a', 'b')\"",
    "node --eval 'fs.createWriteStream(p)'",
    'pwsh -Command "Set-Content a.txt x"',
    "powershell -c \"'x' | Out-File a.txt\"",
    'pwsh -Command "Add-Content a.txt x"',
    "pwsh -Command \"[System.IO.File]::WriteAllText('a', 'b')\"",
    'ruby -e \'File.write("a", "b")\'',
    # Separators in the quoted program do not hide it.
    "python -c \"import re; x = 1; open('a', 'w').write('y')\" | tail -1",
    # One pattern each, so a pattern cannot hide behind another one.
    "python -c \"open(p, mode='wb')\"",
    "python -c \"open(p, 'rb+')\"",
    "python -c \"open(mode='w', file=f)\"",
    "python -c \"json.dump(d, open(os.path.join(a, 'a-longer-name.json'), 'w'))\"",
    "python -c \"with p.open('w') as f: json.dump(d, f)\"",
    "python -c \"Path(a).open(mode='x')\"",
    'python -c "f.writelines(rows)"',
    "node -p \"require('fs').writeFileSync('a', 'b')\"",
    "pwsh -Command \"[IO.File]::AppendAllText('a', 'b')\"",
    'pwsh -Command "set-content a.txt x"',
    # A quoted `<<` before the real heredoc does not hide its interpreter.
    "echo \"<<\" && python - <<'EOF'\np.write_text(x)\nEOF",
    # The write is on a later line of the body.
    "python - <<'EOF'\nimport os\nx = 1\nopen(os.path.join(a, 'b'), 'w').close()\nEOF",
    # Accepted: message text with these words goes in -F or --body-file.
    "git commit -m \"docs: python -c with open(p, 'w') is blocked\"",
    # In-place edits (#4699), in every spelling of the flag.
    "sed -i 's/a/b/' scripts/x.py",
    "sed -i.bak -e 's/a/b/' x.py",
    "sed -i'' 's/a/b/' x.py",
    "sed -Ei 's/a+/b/' x.py",
    "sed -ni '1d' x.py",
    "sed --in-place 's/a/b/' x.py",
    "sed --in-place=.bak 's/a/b/' x.py",
    "perl -pi -e 's/a/b/' x.py",
    "perl -i.orig -pe 's/a/b/' x.py",
    "perl -0777pi -e 's/a/b/g' x.py",
    "perl -pie 's/a/b/' x.py",
    "gsed -i 's/a/b/' x.py",
    "/usr/bin/sed -i 's/a/b/' x.py",
    # Behind another command, on a later line or in an interpreter heredoc.
    "grep -l a *.py | xargs sed -i 's/a/b/'",
    "find . -name '*.py' -exec sed -i 's/a/b/' {} +",
    "sudo sed -i 's/a/b/' x.py",
    "git status\ncd repo && sed -i 's/a/b/' x.py",
    "bash - <<'EOF'\nsed -i 's/a/b/' x.py\nEOF",
)
PASSING = (
    # The case of the issue: a read-only -c print.
    'python -c "from tests.changed_tests import select; print(select([]))"',
    "python - <<'EOF'\nprint(open('a.txt').read())\nEOF",
    "python - <<'EOF'\nprint(open('a.txt', 'r', encoding='utf-8').read())\nEOF",
    "python -c \"import sys; sys.stdout.write('x'); sys.stderr.write('y')\"",
    "python -c \"print(open('a', 'rb').read())\"",
    "node -e \"console.log(require('fs').readFileSync('a', 'utf8'))\"",
    'pwsh -Command "Get-Content a.txt"',
    "python scripts/x.py --write-text 'open(a, w)'",
    "python -m unittest tests.test_x 2>&1 | tail -3",
    "git commit -q -F - <<'EOF'\nfix(x): subject\n\nUses path.write_text( in a note.\nEOF",
    "cat <<'EOF'\nSet-Content is only shown here\nEOF",
    "echo 'python -c' && printf x > notes.md",
    "git status",
    # A write pattern next to a script run by path, a grep or a later echo.
    'python scripts/x.py "p.write_text(x)"',
    'grep -c "write_text(" scripts/x.py',
    "rg -e 'Set-Content|Out-File' -t py scripts",
    'python -c "print(1)" && echo "p.write_text(x)"',
    # Another command on the line of a heredoc is not the interpreter's, before
    # or after it.
    "python scripts/x.py && gh pr comment 1 --body-file - <<'EOF'\nuses p.write_text( here\nEOF",
    "git commit -F - <<'EOF' && python scripts/x.py\nuses p.write_text( here\nEOF",
    # Streams of the process and of a buffer in memory are not files.
    "python -c \"import sys; sys.stdout.buffer.write(b'x')\"",
    "python -c \"import io; io.StringIO().write('x')\"",
    "python -c \"print(open('a', 'r', encoding='ascii').read())\"",
    "python -c \"import tarfile; tarfile.open(p, 'r:gz')\"",
    # Reading with sed or perl, and the flag as text, is not an in-place edit.
    "sed -n '1,5p' x.py",
    "sed -e 's/a/b/' x.py > y.py",
    "sed -E 's/a+/b/' x.py | head",
    "sed -n '/ -i /p' x.py",
    "perl -ne 'print if /a/' x.py",
    "perl -Mwarnings -e 'print 1'",
    "perl -I lib -e 'print 1'",
    "perl -pe 's/a/b/' x.py",
    "grep -n 'sed -i' docs/development.md",
    "git commit -m 'docs: sed -i is blocked'",
    "gh pr comment 1 --body-file - <<'EOF'\nsed -i is blocked\nEOF",
)


def exit_code(command: str, tool: str = "Bash") -> tuple[int, bytes]:
    payload = {"tool_name": tool, "tool_input": {"command": command}}
    result = subprocess.run(
        [sys.executable, str(HOOK)],
        input=json.dumps(payload).encode(),
        capture_output=True,
        check=False,
    )
    return result.returncode, result.stderr


class GuardInlineWritesTests(unittest.TestCase):
    def test_scripts_that_write_files_are_blocked_with_the_hint(self) -> None:
        for command in BLOCKED:
            for tool in SHELLS:
                with self.subTest(command=command, tool=tool):
                    code, stderr = exit_code(command, tool)
                    self.assertEqual(code, 2)
                    self.assertIn(b"Write or Edit tool", stderr)

    def test_read_only_and_path_scripts_pass(self) -> None:
        for command in PASSING:
            for tool in SHELLS:
                with self.subTest(command=command, tool=tool):
                    self.assertEqual(exit_code(command, tool)[0], 0)

    def test_other_tools_are_not_checked(self) -> None:
        self.assertEqual(exit_code("python -c \"open('a', 'w')\"", "Read")[0], 0)

    def test_long_commands_are_decided_well_within_the_hook_budget(self) -> None:
        # The scan of an `open(` without a closing bracket is bounded, not quadratic.
        opens = "open(" * 100_000
        for command, code in (
            (f'python -c "{opens}"', 0),
            (f"python -c \"{opens}'a', 'w')\"", 2),
            ("echo" + ";" * 100_000, 0),
            ("sed -n 1p x;" * 20_000, 0),
            ("sed -n 1p x " * 20_000, 0),  # one segment of many words
            ("sed -n 1p x;" * 20_000 + "sed -i s/a/b/ x", 2),
        ):
            started = time.monotonic()
            self.assertEqual(exit_code(command)[0], code)
            self.assertLess(time.monotonic() - started, 5)

    def test_unreadable_input_is_blocked(self) -> None:
        bodies = (b"not json", b"[]", b'{"tool_input": "x"}')
        codes = {
            subprocess.run(
                [sys.executable, str(HOOK)],
                input=body,
                capture_output=True,
                check=False,
            ).returncode
            for body in bodies
        }
        self.assertEqual(codes, {2})


if __name__ == "__main__":
    unittest.main()
