"""The weekly review of a training block over MCP (#4914)."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any

from backend.coach.context import coach_context_json_size
from backend.coach.mcp_packs import PACK_CHARS, McpContextPacks
from backend.errors import AppError
from backend.nutrition.diary_audit import ANOMALY_LIMIT
from backend.nutrition.weekly_review import read_weekly_review, weekly_review

_MACROS = ("carbs_g", "protein_g", "fat_g")


def _days(first: date, count: int) -> list[dict[str, Any]]:
    return [
        {
            "date": (first + timedelta(days=n)).isoformat(),
            "intake_kcal": None,
            "expenditure_kcal": None,
            "balance_kcal": None,
            **dict.fromkeys(_MACROS),
        }
        for n in range(count)
    ]


def _summary(days: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "start_date": days[0]["date"],
        "end_date": days[-1]["date"],
        "days": days,
        "balance_kcal": None,
        "balance_days": 0,
        "expenditure_source": "own",
    }


def _series(points: dict[str, float], edges: Any = None) -> list[dict[str, Any]]:
    return [
        {
            "points": [{"date": d, "value": v} for d, v in points.items()],
            "edge_means": edges,
        }
    ]


def _body(
    weights: dict[str, float] | None = None, fats: dict[str, float] | None = None
) -> dict[str, Any]:
    return {
        "start": "2026-01-01",
        "end": "2026-04-01",
        "metrics": {
            "weight_kg": _series(weights or {}, {"change": -1.2, "span_days": 14}),
            "body_fat_pct": _series(fats or {}),
        },
    }


class WeeklyReviewTests(unittest.TestCase):
    def test_weeks_match_the_verlauf_chart(self) -> None:
        # The fixture and values of the Verlauf chart's own test
        # (tests/nutrition-history.test.cjs, #3930): 91 days from Thursday
        # 1 January are 14 calendar weeks, the first and the last partial.
        days = _days(date(2026, 1, 1), 91)
        days[0]["intake_kcal"] = 0
        days[1].update(intake_kcal=2000, expenditure_kcal=2400, balance_kcal=-400)
        days[90]["expenditure_kcal"] = 2100
        # The model counts the 2nd and the 3rd, not the 1st (#4922).
        days[0]["day_status"] = {"counted": False, "reason": "few_entries"}
        for day in days[1:3]:
            day["day_status"] = {"counted": True, "reason": "complete"}
        weeks = weekly_review(_summary(days), None, _body(), {})["weeks"]
        self.assertEqual(2, weeks[0]["counted_days"])
        self.assertEqual(14, len(weeks))
        first, second, last = weeks[0], weeks[1], weeks[13]
        self.assertEqual(
            ("2025-12-29", "2026-01-01", "2026-01-04", 4),
            (first["week_start"], first["first_day"], first["last_day"], first["days"]),
        )
        self.assertEqual("2026-01-05", second["week_start"])
        self.assertEqual(
            (1000, 2, 2400, 1, -400, 1),
            (
                first["intake_kcal"],
                first["intake_days"],
                first["expenditure_kcal"],
                first["expenditure_days"],
                first["balance_kcal"],
                first["balance_days"],
            ),
        )
        self.assertEqual(
            (None, 0, None),
            (second["intake_kcal"], second["intake_days"], second["balance_kcal"]),
        )
        self.assertEqual(
            (2100, "2026-04-01"), (last["expenditure_kcal"], last["last_day"])
        )

    def test_body_means_edge_means_deficit_and_low_ea_streaks(self) -> None:
        days = _days(date(2026, 3, 2), 28)  # four Monday weeks
        days[0].update(carbs_g=300.0, protein_g=150.0, fat_g=80.0)
        days[1].update(carbs_g=200.0, protein_g=130.0, fat_g=70.0)
        weights = {"2026-03-02": 80.0, "2026-03-04": 79.5, "2026-03-31": 70.0}
        low = {"kcal_per_kg_ffm": 25, "days": 7, "below": True, "lean_mass_kg": 68.0}
        fine = {**low, "kcal_per_kg_ffm": 35, "below": False}
        availability = {
            "2026-03-02": low,
            "2026-03-09": fine,
            "2026-03-16": low,
            "2026-03-23": low,
        }
        scale = {
            "own_kcal": 2700,
            "own_band_kcal": 120,
            "deficit": {"deficit_kcal": 410},
        }
        review = weekly_review(
            _summary(days), scale, _body(weights, {"2026-03-03": 15.2}), availability
        )
        first = review["weeks"][0]
        # 31 March lies after the 28 days and counts in no week.
        self.assertEqual((79.8, 2), (first["weight_kg"], first["weight_kg_count"]))
        self.assertEqual(
            (15.2, 1), (first["body_fat_pct"], first["body_fat_pct_count"])
        )
        self.assertEqual((250.0, 140.0, 75.0), tuple(first[k] for k in _MACROS))
        self.assertEqual(
            {"kcal_per_kg_ffm": 25, "days": 7, "below_30": True},
            first["energy_availability"],
        )
        self.assertEqual(
            [
                {"first_week": "2026-03-02", "last_week": "2026-03-02", "weeks": 1},
                {"first_week": "2026-03-16", "last_week": "2026-03-23", "weeks": 2},
            ],
            review["low_ea_streaks"],
        )
        self.assertEqual({"deficit_kcal": 410}, review["deficit"])
        self.assertEqual((2700, 120), (review["own_kcal"], review["own_band_kcal"]))
        self.assertEqual(
            {"change": -1.2, "span_days": 14}, review["body_edge_means"]["weight_kg"]
        )
        self.assertIsNone(review["body_edge_means"]["body_fat_pct"])

    def test_a_year_fits_the_pack_and_names_its_reads(self) -> None:
        asked: list[Any] = []
        days = _days(date(2025, 12, 12) - timedelta(days=365), 365)
        for day in days:
            day.update(
                intake_kcal=2456.7, expenditure_kcal=2789.3, balance_kcal=-332.6,
                carbs_g=301.4, protein_g=141.2, fat_g=77.9,
            )  # fmt: skip
        weights = {day["date"]: 78.35 for day in days}
        note = {"kcal_per_kg_ffm": 31, "days": 7, "below": False}

        def body_history(period: int | None) -> dict[str, Any]:
            asked.append(("body", period))
            return {"windows": {"365d": _body(weights, weights)}}

        def energy_view(day: str | None, period: str | None) -> dict[str, Any]:
            asked.append(("energy", day, period))
            return {"fit_scale": {"365d": {"own_kcal": 2750, "deficit": None}}}

        # A full anomaly list (#4922) still fits the pack.
        anomalies = [
            {"date": day["date"], "kind": "amount_high", "entry_id": "e" * 36,
             "name": "x" * 120, "amount": 600.0, "unit": "g", "usual_amount": 80.0}
            for day in days[:ANOMALY_LIMIT]
        ]  # fmt: skip

        def week_summary(period: int) -> dict[str, Any]:
            asked.append(("summary", period))
            return {**_summary(days), "anomalies": anomalies}

        def review(days_asked: Any) -> dict[str, Any]:
            return read_weekly_review(
                days_asked,
                week_summary=week_summary,
                energy_view=energy_view,
                body_history=body_history,
                availability=lambda n: dict.fromkeys(
                    (
                        d["date"]
                        for d in days
                        if date.fromisoformat(d["date"]).weekday() == 0
                    ),
                    note,
                ),
            )

        reads: Any = SimpleNamespace(
            context_sections=lambda sections: (sections, {k: {} for k in sections})
        )
        pack = McpContextPacks(lambda: reads, lambda: date(2025, 12, 12), review).build(
            {"task": "weeks"}
        )
        self.assertEqual(
            [("summary", 365), ("energy", None, "365d"), ("body", 365)], asked
        )
        self.assertTrue(pack["projection"]["complete"])
        self.assertLessEqual(coach_context_json_size(pack), PACK_CHARS)
        weekly = pack["facts"]["weekly"]
        self.assertEqual(53, len(weekly["weeks"]))
        self.assertEqual(anomalies, weekly["anomalies"])
        self.assertEqual(2750, weekly["own_kcal"])
        self.assertEqual(["body", "durable_profile"], sorted(pack["facts"]["context"]))
        for wrong in (30, "365", True):
            with self.subTest(days=wrong), self.assertRaises(AppError):
                review(wrong)

    def test_the_weeks_task_needs_its_reads(self) -> None:
        reads: Any = SimpleNamespace()
        packs = McpContextPacks(lambda: reads, lambda: date(2025, 12, 12))
        with self.assertRaises(AppError) as raised:
            packs.build({"task": "weeks"})
        self.assertEqual("unknown_pack", raised.exception.reason)


if __name__ == "__main__":
    unittest.main()
