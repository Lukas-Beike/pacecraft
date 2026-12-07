"""Regenerate tests/fixtures/write_gate_golden.json, the write gate's golden table.

    python scripts/regenerate_write_gate_golden.py [--baseline REF]

The checked-in table was recorded from the current gate after the quantity caps
went (#4836); ``--baseline`` names the commit that was current, for an intended
change reviewed in its diff. The cases are enumerated in
tests/test_write_gate_differential.py, with no random seed: the table lists
distinct outcomes and the outcome of each case in order, one character per case.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import test_write_gate_differential as cases


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", default="current")
    args = parser.parse_args(argv)
    table = {"baseline": args.baseline, **cases.golden(cases.decide_full)}
    cases.FIXTURE.write_text(
        json.dumps(table, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    print(f"{len(table['outcomes'])} outcomes, {len(table['sequence'])} cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
