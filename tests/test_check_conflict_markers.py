"""The conflict-marker check names a leftover marker and nothing else (#4730)."""

import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts import check_conflict_markers as check

MARKERS = ("<<<<<<< ours", "=======", ">>>>>>> theirs", "||||||| base")


class ConflictMarkerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for args in (
            ["init", "-q", "-b", "main"],
            ["config", "user.name", "Synthetic"],
            ["config", "user.email", "synthetic@example.invalid"],
        ):
            self.git(*args)
        self.commit("docs.md", "# Title\n\nOne sentence.\n")
        self.git("branch", "base")

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.root, capture_output=True, text=True, check=True
        ).stdout

    def commit(self, name, content):
        (self.root / name).write_text(content, encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "synthetic")

    def test_each_marker_kind_is_named_with_its_line(self):
        for marker in MARKERS:
            with self.subTest(marker=marker):
                self.git("reset", "-q", "--hard", "base")
                self.commit("docs.md", f"# Title\n\n{marker}\nOne sentence.\n")
                self.assertEqual(check.find_markers("base", self.root), ["docs.md:3"])

    def test_a_clean_branch_and_whitespace_findings_pass(self):
        self.commit("docs.md", "# Title\n\nOne sentence.  \nTwo\t\n")
        self.assertEqual(check.find_markers("base", self.root), [])

    def test_a_marker_that_was_there_before_the_branch_is_not_named(self):
        self.git("reset", "-q", "--hard", "base")
        self.commit("old.md", "=======\n")
        self.git("branch", "-f", "base")
        self.commit("docs.md", "# Title\n\nOther.\n")
        self.assertEqual(check.find_markers("base", self.root), [])

    def test_a_marker_resolved_in_a_later_commit_passes(self):
        self.commit("docs.md", "# Title\n\n|||||||\nOne sentence.\n")
        self.commit("docs.md", "# Title\n\nOne sentence.\n")
        self.assertEqual(check.find_markers("base", self.root), [])

    def run_main(self, base):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = check.main(["--base", base], self.root)
        return code, err.getvalue()

    def test_the_command_exits_1_naming_the_line_and_2_on_a_bad_base(self):
        self.assertEqual(self.run_main("base"), (0, ""))
        self.commit("docs.md", "# Title\n\n<<<<<<< ours\n")
        code, text = self.run_main("base")
        self.assertEqual(code, 1)
        self.assertIn("docs.md:3: leftover conflict marker", text)
        self.assertIn("Push blocked", text)
        code, text = self.run_main("no-such-ref")
        self.assertEqual(code, 2)
        self.assertIn("could not run", text)


if __name__ == "__main__":
    unittest.main()
