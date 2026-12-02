"""Write one app-style mockup page: the app's CSS inlined, the body yours (#4472).

    python scripts/mockup_page.py --body <html fragment file, or - for stdin>
        --out <html in the temp directory> [--theme dark|light] [--width 412]
        [--viewport-height 800] [--font]

`public/styles.css` is inlined with its viewport-height units (`vh`, `dvh`,
`svh`, `lvh`) replaced by pixels of `--viewport-height`, because `html_preview`
refuses a page that holds them. The page sets the theme tokens through
`<html data-theme>` (dark is the app's default) and puts the fragment in
`<main id="mockup">`, centred at `--width` pixels. `--font` embeds the app's
Inter font (about 470 KB more); without it the system font shows. The file
is overwritten. Exit 0 written, 2 bad input or a failed write.
"""

from __future__ import annotations

import argparse
import base64
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VIEWPORT_UNIT = re.compile(r"(?<![\w.])(\d{0,4}\.?\d{1,4})[dsl]?vh\b")
FONT_URL = 'url("/InterVariable.woff2")'
PAGE = """<!doctype html>
<html lang="de" data-theme="{theme}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mockup</title>
<style>
{css}
</style>
</head>
<body>
<main id="mockup" style="max-width: {width}px; margin: 0 auto;">
{body}
</main>
</body>
</html>
"""


def viewport_free(css: str, height: int) -> str:
    """``css`` with every viewport-height length replaced by pixels."""
    return VIEWPORT_UNIT.sub(
        lambda found: f"{round(float(found.group(1)) * height / 100)}px", css
    )


def page(
    body: str,
    *,
    theme: str = "dark",
    width: int = 412,
    height: int = 800,
    font: bool = False,
) -> str:
    """The mockup page for an HTML fragment."""
    css = viewport_free((ROOT / "public" / "styles.css").read_text("utf-8"), height)
    if font:
        if FONT_URL not in css:
            raise ValueError("styles.css no longer names /InterVariable.woff2")
        data = (ROOT / "public" / "InterVariable.woff2").read_bytes()
        encoded = base64.b64encode(data).decode("ascii")
        css = css.replace(FONT_URL, f'url("data:font/woff2;base64,{encoded}")')
    return PAGE.format(theme=theme, css=css, width=width, body=body)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--body", required=True, help="HTML fragment file, - for stdin")
    parser.add_argument("--out", required=True, help="the .html file to write")
    parser.add_argument("--theme", choices=("dark", "light"), default="dark")
    parser.add_argument("--width", type=int, default=412)
    parser.add_argument("--viewport-height", type=int, default=800)
    parser.add_argument("--font", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exit_request:  # --help is 0, bad usage 2
        return int(exit_request.code or 0)
    out = Path(args.out)
    temp = Path(tempfile.gettempdir()).resolve()
    if out.suffix.lower() != ".html" or not 280 <= args.width <= 1920:
        print("--out names an .html file; --width is 280 to 1920", file=sys.stderr)
        return 2
    if not 300 <= args.viewport_height <= 4000:
        print("--viewport-height is 300 to 4000 pixels", file=sys.stderr)
        return 2
    if temp not in out.resolve().parents:
        print("--out belongs in the temp directory", file=sys.stderr)
        return 2
    try:
        body = (
            sys.stdin.read()
            if args.body == "-"
            else Path(args.body).read_text(encoding="utf-8")
        )
    except OSError as exc:
        print(f"cannot read the body: {exc}", file=sys.stderr)
        return 2
    try:
        text = page(
            body,
            theme=args.theme,
            width=args.width,
            height=args.viewport_height,
            font=args.font,
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"cannot write the page: {exc}", file=sys.stderr)
        return 2
    print(f"mockup written: {out} ({len(text)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
