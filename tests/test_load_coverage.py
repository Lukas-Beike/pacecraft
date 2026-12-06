"""Strength load coverage and the unloaded duration share (issue #4588)."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from typing import Any

from backend.performance.load_coverage import (
    UNLOADED_DURATION_SHARE_THRESHOLD,
    load_coverage,
    strength_load_coverage,
)

TODAY = date(2026, 9, 30)


def _row(
    name: str, days_ago: int, sport: str, minutes: float, **values: Any
) -> dict[str, Any]:
    day = (TODAY - timedelta(days=days_ago)).isoformat()
    return {
        "id": name,
        "sport": sport,
        "started_at_local": f"{day}T18:00:00",
        "elapsed_duration_s": minutes * 60,
        "moving_duration_s": minutes * 60,
        **values,
    }


def _coverage(rows: list[dict[str, Any]], days: int = 7) -> dict[str, Any]:
    return load_coverage(
        rows, start=TODAY - timedelta(days=days - 1), end=TODAY, timezone="UTC"
    )


class StrengthLoadCoverageTests(unittest.TestCase):
    def test_each_reason_is_named_with_its_pairs(self) -> None:
        rows = [
            _row("loaded", 0, "strength", 45, training_load=40.0),
            _row("unrated", 1, "strength", 45, load_gap={"reason": "no_rating"}),
            _row(
                "young",
                2,
                "strength",
                45,
                load_gap={
                    "reason": "not_calibrated",
                    "pairs": 12,
                    "required_pairs": 20,
                    "rpe": 6.0,
                },
            ),
            _row(
                "band",
                3,
                "strength",
                45,
                load_gap={
                    "reason": "no_comparable_rpe_band",
                    "pairs": 3,
                    "required_pairs": 20,
                    "rpe": 9.0,
                },
            ),
            _row("unknown", 4, "strength", 45),
            _row("ride", 0, "ride", 60, training_load=80.0),
        ]
        coverage = strength_load_coverage(rows, "UTC")
        self.assertEqual((coverage["sessions"], coverage["with_load"]), (5, 1))
        self.assertEqual(
            coverage["reason_counts"],
            {
                "no_comparable_rpe_band": 1,
                "no_rating": 1,
                "no_stored_load": 1,
                "not_calibrated": 1,
            },
        )
        # Newest first, each with the machine reason and the calibration shortfall.
        self.assertEqual(
            [(item["session_id"], item["reason"]) for item in coverage["missing"]],
            [
                ("unrated", "no_rating"),
                ("young", "not_calibrated"),
                ("band", "no_comparable_rpe_band"),
                ("unknown", "no_stored_load"),
            ],
        )
        self.assertEqual(
            coverage["missing"][1],
            {
                "session_id": "young",
                "date": (TODAY - timedelta(days=2)).isoformat(),
                "reason": "not_calibrated",
                "pairs": 12,
                "required_pairs": 20,
                "rpe": 6.0,
            },
        )

    def test_counts_only_leave_out_the_missing_list(self) -> None:
        rows = [_row("unrated", 1, "strength", 45, load_gap={"reason": "no_rating"})]
        counts = load_coverage(
            rows,
            start=TODAY - timedelta(days=6),
            end=TODAY,
            timezone="UTC",
            list_missing=False,
        )
        self.assertEqual(
            counts["strength_load_coverage"],
            {"sessions": 1, "with_load": 0, "reason_counts": {"no_rating": 1}},
        )
        self.assertIn("missing", _coverage(rows)["strength_load_coverage"])

    def test_no_strength_sessions_give_an_empty_coverage(self) -> None:
        self.assertEqual(
            strength_load_coverage([_row("ride", 0, "ride", 60)], "UTC"),
            {"sessions": 0, "with_load": 0, "missing": [], "reason_counts": {}},
        )

    def test_the_window_bounds_the_sessions(self) -> None:
        rows = [
            _row("old", 7, "strength", 45, load_gap={"reason": "no_rating"}),
            _row("new", 6, "strength", 45, load_gap={"reason": "no_rating"}),
        ]
        coverage = _coverage(rows)["strength_load_coverage"]
        self.assertEqual([item["session_id"] for item in coverage["missing"]], ["new"])


class UnloadedDurationShareTests(unittest.TestCase):
    def test_share_is_unloaded_over_loadable_duration(self) -> None:
        rows = [
            _row("ride", 1, "ride", 60, training_load=80.0),
            _row("gym", 2, "strength", 45),
            # Yoga has no load by design and counts for neither side.
            _row("yoga", 3, "yoga", 90),
        ]
        share = _coverage(rows)["unloaded_duration_share"]
        # 2700 s of 6300 s: 0.4286.
        # A window of one week is its own last week.
        self.assertEqual(share, {"last_7d": 0.429, "above_threshold": True})
        self.assertEqual(UNLOADED_DURATION_SHARE_THRESHOLD, 0.2)

    def test_the_last_seven_days_differ_from_a_longer_window(self) -> None:
        rows = [
            _row("ride", 1, "ride", 60, training_load=80.0),
            _row("gym", 2, "strength", 45),
            _row("old_gym", 10, "strength", 60),
        ]
        share = _coverage(rows, days=14)["unloaded_duration_share"]
        # Last 7 days: 2700 of 6300 s; window: 6300 of 9900 s.
        self.assertEqual((share["last_7d"], share["window"]), (0.429, 0.636))

    def test_a_small_share_does_not_raise_the_flag(self) -> None:
        rows = [
            _row("ride", 1, "ride", 240, training_load=300.0),
            _row("gym", 2, "strength", 30),
        ]
        share = _coverage(rows)["unloaded_duration_share"]
        # 1800 of 16200 s: 0.111.
        self.assertEqual(share["last_7d"], 0.111)
        self.assertFalse(share["above_threshold"])

    def test_nothing_unloaded_adds_no_key(self) -> None:
        self.assertEqual(_coverage([]), {})
        rows = [_row("ride", 1, "ride", 60, training_load=80.0)]
        self.assertEqual(_coverage(rows), {})


if __name__ == "__main__":
    unittest.main()
