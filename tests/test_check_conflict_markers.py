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
                # In code: a bare separator is a heading underline only in a prose file.
                self.commit("marker.py", f"x = 1\n\n{marker}\ny = 2\n")
                self.assertEqual(check.find_markers("base", self.root), ["marker.py:3"])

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

    def run_main(self, base, *extra, stdin=None):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = check.main(["--base", base, *extra], self.root, stdin)
        return code, err.getvalue()

    def sha(self, rev="HEAD"):
        return self.git("rev-parse", rev).strip()

    def test_a_pushed_tip_is_checked_not_the_checked_out_head(self):
        # The push of another branch is covered whatever is checked out (Gitar P2).
        self.git("checkout", "-q", "-b", "other")
        self.commit("docs.md", "# Title\n\n<<<<<<< ours\n")
        tip = self.sha()
        self.git("checkout", "-q", "main")
        refs = f"refs/heads/other {tip} refs/heads/other {'0' * 40}\n"
        self.assertEqual(self.run_main("base"), (0, ""))
        code, text = self.run_main("base", "--pushed", stdin=refs)
        self.assertEqual(code, 1)
        self.assertIn("docs.md:3: leftover conflict marker", text)
        # A deletion sends no commits; a bad line is refused.
        gone = f"(delete) {'0' * 40} refs/heads/other {tip}\n"
        self.assertEqual(self.run_main("base", "--pushed", stdin=gone), (0, ""))
        self.assertEqual(self.run_main("base", "--pushed", stdin="junk\n")[0], 2)
        # A push with nothing to send gives an empty or blank stdin: nothing to check.
        for blank in ("", "\n", "  \n"):
            self.assertEqual(self.run_main("base", "--pushed", stdin=blank), (0, ""))

    def test_a_bare_underline_of_a_prose_heading_passes_a_real_block_does_not(self):
        self.commit("docs.md", "# Title\n\nHeading\n=======\n\nText.\n")
        self.assertEqual(self.run_main("base"), (0, ""))
        # With another marker in the file, the separator is part of a conflict block.
        self.commit(
            "docs.md", "Heading\n=======\n<<<<<<< ours\nA\n=======\nB\n>>>>>>> t\n"
        )
        code, text = self.run_main("base")
        self.assertEqual(code, 1)
        self.assertEqual(text.count("leftover conflict marker"), 4)
        # In code a bare separator stays a marker.
        self.git("reset", "-q", "--hard", "base")
        self.commit("script.py", "a = 1\n=======\n")
        self.assertEqual(self.run_main("base")[0], 1)

    def test_a_revision_may_not_look_like_an_option(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = check.main(["--base=--output=x"], self.root)
        self.assertEqual(code, 2)
        self.assertIn("may not start with", err.getvalue())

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
