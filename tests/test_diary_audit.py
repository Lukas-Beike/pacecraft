"""The diary audit's anomaly list finds seeded mistakes (#4922)."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from typing import Any

from backend.nutrition.diary_audit import ANOMALY_LIMIT, diary_anomalies


def entry(
    day: str, slot: str, minute: int = 0, kcal: int = 500, **extra: Any
) -> dict[str, Any]:
    hour = {"breakfast": 7, "lunch": 12, "dinner": 19}.get(slot, 16)
    return {
        "id": f"{day}-{slot}-{minute}",
        "meal_type": slot,
        "logged_at": f"{day}T{hour:02d}:{minute:02d}:00",
        "logged_time_known": True,
        "description": f"{slot} meal",
        "kcal": kcal,
        "carbs_g": 50.0,
        "protein_g": 30.0,
        "fat_g": 15.0,
        "nutrition_basis": {"kind": "manual"},
        **extra,
    }


def oats(day: str, grams: float) -> dict[str, Any]:
    return entry(
        day,
        "breakfast",
        description="Haferflocken",
        nutrition_basis={
            "kind": "local_product",
            "product": {"id": "oats"},
            "amount": grams,
            "unit": "g",
        },
    )


def clean_days(count: int = 14) -> list[dict[str, Any]]:
    """Days with oats for breakfast, lunch and dinner: nothing to list."""
    start = date(2026, 11, 1)
    days = []
    for n in range(count):
        day = (start + timedelta(days=n)).isoformat()
        days.append(
            {
                "date": day,
                "entries": [oats(day, 80), entry(day, "lunch"), entry(day, "dinner")],
            }
        )
    return days


class DiaryAnomalyTests(unittest.TestCase):
    def test_a_clean_period_lists_nothing(self) -> None:
        self.assertEqual(diary_anomalies(clean_days()), [])

    def test_seeded_mistakes_are_found(self) -> None:
        days = clean_days()
        missing, large, twice, bare, estimated = (d["date"] for d in days[2:7])
        days[2]["entries"] = days[2]["entries"][:2]  # no dinner
        days[3]["entries"][0] = oats(large, 600)
        days[4]["entries"].append(entry(twice, "lunch", minute=4))
        days[5]["entries"].append(
            entry(bare, "snack", kcal=300, carbs_g=None, protein_g=None, fat_g=None)
        )
        days[6]["entries"][1]["estimate_uncertain"] = True
        days[6]["entries"][2]["source"] = "photo"
        found = {(item["date"], item["kind"]): item for item in diary_anomalies(days)}
        self.assertEqual(
            set(found),
            {
                (missing, "missing_slot"),
                (large, "amount_high"),
                (twice, "duplicate"),
                (bare, "no_macros"),
                (estimated, "estimated_share"),
            },
        )
        self.assertEqual(found[missing, "missing_slot"]["meal_type"], "dinner")
        self.assertEqual(found[missing, "missing_slot"]["usual_days"], 13)
        self.assertEqual(
            (
                found[large, "amount_high"]["amount"],
                found[large, "amount_high"]["usual_amount"],
            ),
            (600.0, 80.0),
        )
        self.assertEqual(found[twice, "duplicate"]["times"], ["12:00", "12:04"])
        self.assertEqual(found[estimated, "estimated_share"]["share_pct"], 67)
        # Newest day first.
        dates = [item["date"] for item in diary_anomalies(days)]
        self.assertEqual(dates, sorted(dates, reverse=True))

    def test_edges_stay_quiet(self) -> None:
        days = clean_days()
        # Two meals apart by more than the window, or an entry without a known
        # time, are no duplicate; a short period has no usual slot.
        days[0]["entries"].append(entry(days[0]["date"], "lunch", minute=30))
        days[1]["entries"].append(
            {**entry(days[1]["date"], "lunch"), "id": "x", "logged_time_known": False}
        )
        self.assertEqual(diary_anomalies(days), [])
        short = clean_days(5)
        short[0]["entries"] = short[0]["entries"][:1]
        self.assertEqual(diary_anomalies(short), [])

    def test_the_list_is_capped(self) -> None:
        days = clean_days(40)
        for day in days:
            day["entries"][1]["carbs_g"] = None
            day["entries"][1]["protein_g"] = None
            day["entries"][1]["fat_g"] = None
        found = diary_anomalies(days)
        self.assertEqual(len(found), ANOMALY_LIMIT)
        self.assertEqual(found[0]["date"], days[-1]["date"])


if __name__ == "__main__":
    unittest.main()
