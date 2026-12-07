"""Regenerate tests/fixtures/write_gate_golden.json, the write gate's golden table.

    python scripts/regenerate_write_gate_golden.py [--old-gate FILE --baseline REF]

The checked-in table was recorded from the gate of commit 44dcb05a9, before the
classifier and the MCP authorities went (#4404 slice 5):

    git show 44dcb05a9:backend/coach/write_gate.py > /tmp/old_write_gate.py
    python scripts/regenerate_write_gate_golden.py \\
        --old-gate /tmp/old_write_gate.py --baseline 44dcb05a9

Without ``--old-gate`` the current gate is recorded (``--baseline`` then names
the commit that is current), for an intended change reviewed in its diff. The
cases are enumerated in tests/test_write_gate_differential.py, with no random
seed: the table lists distinct outcomes and the outcome of each case in order,
one character per case.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import test_write_gate_differential as cases


def old_decider(path: Path):
    spec = importlib.util.spec_from_file_location("old_write_gate", path)
    assert spec and spec.loader
    old = importlib.util.module_from_spec(spec)
    sys.modules["old_write_gate"] = old
    spec.loader.exec_module(old)

    def decide(tool, arguments, state_arguments):
        state = old.TurnGateState(**state_arguments)
        decision = old.check_write(
            tool, old.MCP_FULL_AUTHORITY, state=state, arguments=arguments
        )
        return cases.outcome(decision, state)

    return decide


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--old-gate", type=Path)
    parser.add_argument("--baseline", default="current")
    args = parser.parse_args(argv)
    decide = old_decider(args.old_gate) if args.old_gate else cases.decide_full
    table = {"baseline": args.baseline, **cases.golden(decide)}
    cases.FIXTURE.write_text(
        json.dumps(table, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    print(f"{len(table['outcomes'])} outcomes, {len(table['sequence'])} cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
