"""The agent shell hook blocks heredocs and inline scripts that write files (#4568)."""

import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "scripts" / "hooks" / "guard_inline_writes.py"


def run_hook(command: str, tool: str = "Bash") -> subprocess.CompletedProcess:
    body = json.dumps({"tool_name": tool, "tool_input": {"command": command}})
    return subprocess.run(
        [sys.executable, str(HOOK)],
        input=body.encode("utf-8"),
        capture_output=True,
        check=False,
    )


class GuardInlineWritesTests(unittest.TestCase):
    def test_scripts_that_write_files_are_blocked_with_the_hint(self) -> None:
        for command in (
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
            # The write is on a later line of the body.
            "python - <<'EOF'\nimport os\nx = 1\nopen(os.path.join(a, 'b'), 'w').close()\nEOF",
            # Accepted: message text with these words goes in -F or --body-file.
            "git commit -m \"docs: python -c with open(p, 'w') is blocked\"",
        ):
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    result = run_hook(command, tool)
                    self.assertEqual(result.returncode, 2)
                    self.assertIn(b"Write or Edit tool", result.stderr)

    def test_read_only_and_path_scripts_pass(self) -> None:
        for command in (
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
            # Another command on the line of a heredoc is not the interpreter's.
            "python scripts/x.py && gh pr comment 1 --body-file - <<'EOF'\nuses p.write_text( in a note\nEOF",
            # Streams of the process and of a buffer in memory are not files.
            "python -c \"import sys; sys.stdout.buffer.write(b'x')\"",
            "python -c \"import io; io.StringIO().write('x')\"",
            "python -c \"print(open('a', 'r', encoding='ascii').read())\"",
            "python -c \"import tarfile; tarfile.open(p, 'r:gz')\"",
        ):
            for tool in ("Bash", "PowerShell"):
                with self.subTest(command=command, tool=tool):
                    self.assertEqual(run_hook(command, tool).returncode, 0)

    def test_other_tools_are_not_checked(self) -> None:
        command = "python -c \"open('a', 'w')\""
        self.assertEqual(run_hook(command, tool="Read").returncode, 0)

    def test_long_commands_are_decided_well_within_the_hook_budget(self) -> None:
        # The scan of an `open(` without a closing bracket is bounded, not quadratic.
        for command, code in (
            ('python -c "' + "open(" * 100_000 + '"', 0),
            ('python -c "' + "open(" * 100_000 + "'a', 'w')\"", 2),
            ("echo" + ";" * 100_000, 0),
        ):
            with self.subTest(code=code):
                started = time.monotonic()
                self.assertEqual(run_hook(command).returncode, code)
                self.assertLess(time.monotonic() - started, 5)

    def test_unreadable_input_is_blocked(self) -> None:
        for body in (b"not json", b"[]", b'{"tool_input": "x"}'):
            with self.subTest(body=body):
                result = subprocess.run(
                    [sys.executable, str(HOOK)],
                    input=body,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
