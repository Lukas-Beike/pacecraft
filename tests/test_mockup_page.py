"""scripts/mockup_page.py: the app CSS inlined without viewport units (#4472)."""

import io
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mockup_page

VIEWPORT = re.compile(r"\d[dsl]?vh\b")


class MockupPageTests(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = mockup_page.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_viewport_heights_become_pixels_of_the_chosen_height(self):
        css = "a{min-height:100dvh}b{height:calc(40vh - 8px)}c{top:12.5svh}d{x:1lvh}g{y:.5vh}"
        self.assertEqual(
            "a{min-height:800px}b{height:calc(320px - 8px)}c{top:100px}d{x:8px}g{y:4px}",
            mockup_page.viewport_free(css, 800),
        )
        # A longer unit name or an unrelated word is left alone.
        self.assertEqual(
            "e{--vh:1}f{x:2vhx}h{x:a100vh}",
            mockup_page.viewport_free("e{--vh:1}f{x:2vhx}h{x:a100vh}", 800),
        )

    def test_the_page_holds_the_app_css_the_theme_and_the_body_slot(self):
        text = mockup_page.page("<p>Slot</p>", theme="light", width=360, height=900)
        self.assertIn('<html lang="de" data-theme="light">', text)
        self.assertIn('<main id="mockup" style="max-width: 360px;', text)
        self.assertIn("<p>Slot</p>", text)
        self.assertIn(':root[data-theme="light"]', text)
        # The real stylesheet no longer holds a viewport unit (html_preview refuses it).
        self.assertIsNone(VIEWPORT.search(text))
        self.assertNotIn("data:font/woff2", text)
        self.assertIn("data:font/woff2;base64,", mockup_page.page("", font=True))

    def test_the_command_writes_the_file_and_refuses_bad_input(self):
        with tempfile.TemporaryDirectory() as folder:
            body = Path(folder, "body.html")
            body.write_text("<p>Hallo</p>", encoding="utf-8")
            out = Path(folder, "page.html")
            code, stdout, _ = self.run_main("--body", str(body), "--out", str(out))
            self.assertEqual(0, code)
            self.assertIn("mockup written", stdout)
            self.assertIn("<p>Hallo</p>", out.read_text(encoding="utf-8"))
            with mock.patch("sys.stdin", io.StringIO("<i>stdin</i>")):
                self.assertEqual(
                    0,
                    self.run_main("--body", "-", "--out", str(out), "--theme", "light")[
                        0
                    ],
                )
            self.assertIn("<i>stdin</i>", out.read_text(encoding="utf-8"))
            for argv in (
                ("--body", str(body), "--out", str(Path(folder, "page.txt"))),
                ("--body", str(body), "--out", str(out), "--width", "100"),
                ("--body", str(body), "--out", str(out), "--viewport-height", "10"),
                ("--body", str(Path(folder, "missing.html")), "--out", str(out)),
                ("--body", str(body), "--out", str(out), "--theme", "blue"),
                ("--out", str(out)),
            ):
                with self.subTest(argv=argv):
                    self.assertEqual(2, self.run_main(*argv)[0])
        # --help is no failure; a missing output folder is created; --font
        # fails loudly when the stylesheet no longer names the font file.
        self.assertEqual(0, self.run_main("--help")[0])
        with tempfile.TemporaryDirectory() as folder:
            body = Path(folder, "body.html")
            body.write_text("<p>x</p>", encoding="utf-8")
            nested = Path(folder, "new", "page.html")
            self.assertEqual(
                0, self.run_main("--body", str(body), "--out", str(nested))[0]
            )
            self.assertTrue(nested.exists())
            with mock.patch.object(mockup_page, "FONT_URL", "url(missing)"):
                code, _, err = self.run_main(
                    "--body", str(body), "--out", str(nested), "--font"
                )
            self.assertEqual(2, code)
            self.assertIn("no longer names", err)
        # Never a file outside the temp directory (the repository's own files).
        root_file = Path(mockup_page.ROOT, "README.html")
        self.assertEqual(2, self.run_main("--body", "-", "--out", str(root_file))[0])
        self.assertFalse(root_file.exists())


if __name__ == "__main__":
    unittest.main()
