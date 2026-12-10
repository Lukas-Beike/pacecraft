"""The MCP paragraphs of docs/setup.md keep one sentence per source line (#4729).

Git merges by line: a paragraph on one line conflicts whenever two branches change
any word of it, and the conflict gives no usable hunk. Markdown joins the lines
when it renders the paragraph, so the text reads the same.
"""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

SETUP = Path(__file__).resolve().parents[1] / "docs" / "setup.md"
PARAGRAPHS = (
    "**Credential.**",
    "**What is offered.**",
    "**Context pack.**",
    "**Deletes, snapshots and visibility.**",
)
# A sentence ends at ". ", "! " or "? " and a capital letter, outside parentheses,
# quotes and code spans (the rule the paragraphs were split with).
STARTS = re.compile(r"[A-ZÄÖÜ*\"„“`(]")


def sentences(text: str) -> int:
    count, depth, code, quote = 1, 0, False, False
    for index, char in enumerate(text):
        if char == "`":
            code = not code
        elif code:
            continue
        elif char == "(":
            depth += 1
        elif char == ")":
            depth = max(0, depth - 1)
        elif char == '"':
            quote = not quote
        elif (
            char in ".!?"
            and depth == 0
            and not quote
            and text[index + 1 : index + 2] == " "
            and STARTS.match(text[index + 2 : index + 3] or "")
            and not re.search(
                r"(?:\b[a-z]|\bz\. B|\bbzw|\bca|\bNr|\bvs)$", text[:index]
            )
        ):
            count += 1
    return count


def paragraph_lines(lines: list[str], start: str) -> list[str]:
    begin = next(i for i, line in enumerate(lines) if line.startswith(start))
    end = begin
    while end < len(lines) and lines[end].strip():
        end += 1
    return lines[begin:end]


class SetupDocLinesTests(unittest.TestCase):
    def setUp(self):
        self.lines = SETUP.read_text(encoding="utf-8").split("\n")

    def test_every_source_line_of_the_mcp_paragraphs_holds_one_sentence(self):
        for start in PARAGRAPHS:
            for line in paragraph_lines(self.lines, start):
                with self.subTest(paragraph=start, line=line[:60]):
                    self.assertEqual(sentences(line), 1, line[:200])

    def test_two_branches_changing_different_sentences_merge_without_a_conflict(self):
        paragraph = paragraph_lines(self.lines, PARAGRAPHS[1])
        self.assertGreater(len(paragraph), 5)
        base = "\n".join(paragraph) + "\n"
        first = base.replace(paragraph[1], paragraph[1] + " (edit one)", 1)
        second = base.replace(paragraph[3], paragraph[3] + " (edit two)", 1)
        with tempfile.TemporaryDirectory() as directory:
            files = {}
            for name, text in (("base", base), ("ours", first), ("theirs", second)):
                files[name] = Path(directory, name)
                files[name].write_text(text, encoding="utf-8")
            merged = subprocess.run(
                [
                    "git",
                    "merge-file",
                    "-p",
                    *(str(files[n]) for n in ("ours", "base", "theirs")),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(merged.returncode, 0, merged.stderr)
        self.assertIn("(edit one)", merged.stdout)
        self.assertIn("(edit two)", merged.stdout)


if __name__ == "__main__":
    unittest.main()
