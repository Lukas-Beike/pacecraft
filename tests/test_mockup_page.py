"""scripts/mockup_page.py: the app CSS inlined without viewport units (#4472)."""

import io
import re
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mockup_page

VIEWPORT = re.compile(r"\d[dsl]?vh\b")


class MockupPageTests(unittest.TestCase):
    def run_main(self, body, *argv):
        sink, err = io.BytesIO(), io.StringIO()
        with redirect_stderr(err):
            code = mockup_page.main(list(argv), io.BytesIO(body), sink)
        return code, sink.getvalue().decode("utf-8"), err.getvalue()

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

    def test_the_command_reads_the_fragment_and_writes_the_page(self):
        code, page, _ = self.run_main("<p>Hallo ä</p>".encode(), "--theme", "light")
        self.assertEqual(0, code)
        self.assertIn("<p>Hallo ä</p>", page)
        self.assertIn('data-theme="light"', page)
        # A viewport height and a width are used as given.
        _, page, _ = self.run_main(b"", "--width", "360", "--viewport-height", "1000")
        self.assertIn("max-width: 360px", page)
        self.assertIsNone(VIEWPORT.search(page))

    def test_bad_input_is_refused_with_exit_2(self):
        for argv in (("--width", "100"), ("--viewport-height", "10")):
            with self.subTest(argv=argv):
                self.assertEqual(2, self.run_main(b"", *argv)[0])
        code, page, err = self.run_main(b"\xff\xfe", "--theme", "dark")
        self.assertEqual((2, ""), (code, page))
        self.assertIn("cannot build the page", err)
        with mock.patch.object(mockup_page, "FONT_URL", "url(missing)"):
            code, _, err = self.run_main(b"", "--font")
        self.assertEqual(2, code)
        self.assertIn("no longer names", err)
        # argparse's own refusals exit 2, and --help is no failure.
        for argv, expected in ((("--theme", "blue"), 2), (("--help",), 0)):
            with (
                self.subTest(argv=argv),
                redirect_stderr(io.StringIO()),
                mock.patch("sys.stdout", io.StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                mockup_page.main(list(argv), io.BytesIO(b""), io.BytesIO())
            self.assertEqual(expected, raised.exception.code)


if __name__ == "__main__":
    unittest.main()
