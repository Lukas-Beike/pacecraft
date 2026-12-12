"""The sessions behind a day's Sport value (#4946)."""

from __future__ import annotations

import unittest
from datetime import date

from backend.nutrition.day_sports import day_sports
from backend.nutrition.energy_inputs import SessionCost, read_energy_inputs
from tests.test_energy_inputs import DAY1, DAY3, sources

GYM = {
    "id": "gym",
    "sport": "strength",
    "started_at_local": "2026-10-01T07:10:00",
    "moving_duration_s": 1163,
    "elapsed_duration_s": 2700,
}
RUN = {
    "id": "run",
    "sport": "run",
    "started_at_local": "2026-10-01T18:00:00",
    "moving_duration_s": 3000,
    "distance_m": 10_000,
    "avg_cadence": 85,
}
DAY = date(2026, 10, 1)


class DaySportsTests(unittest.TestCase):
    def test_a_strength_session_and_a_run_are_two_rows_that_add_up_to_the_sport_value(
        self,
    ) -> None:
        inputs, costs = read_energy_inputs(
            None, sources(sessions=[RUN, GYM]), DAY1, DAY3
        )
        rows = day_sports(costs, DAY1)
        self.assertEqual(
            [
                ("strength", "Krafttraining", "07:10", 45, "met"),
                ("run", "Laufen", "18:00", 50, "minetti"),
            ],
            [
                (r["sport"], r["label"], r["start"], r["duration_min"], r["method"])
                for r in rows
            ],
        )
        sport = inputs.days[DAY1].sport_kcal
        assert sport is not None
        self.assertEqual(round(sport), sum(r["kcal"] for r in rows))
        # (3.5 - 1) x 1,680 kcal/day x 2,700 s / 86,400 s = 131.25 kcal.
        self.assertEqual(131, rows[0]["kcal"])

    def test_a_day_without_a_session_has_no_rows_and_another_day_is_left_out(
        self,
    ) -> None:
        _, costs = read_energy_inputs(None, sources(sessions=[GYM]), DAY1, DAY3)
        self.assertEqual([], day_sports(costs, date(2026, 10, 2)))
        self.assertEqual(1, len(day_sports(costs, DAY1)))

    def test_rounded_rows_are_made_to_add_up_to_the_rounded_day_sum(self) -> None:
        costs = [
            SessionCost(DAY, 100.4, "met", 0.0, sport="strength", span=(60.0, 90.0)),
            SessionCost(DAY, 100.4, "minetti", 0.0, sport="run", span=(120.0, 150.0)),
        ]
        rows = day_sports(costs, DAY)
        # 200.8 rounds to 201; 100 + 100 is one short.
        self.assertEqual(201, sum(r["kcal"] for r in rows))

    def test_an_unpriced_session_stays_unknown_and_an_unknown_sport_keeps_its_name(
        self,
    ) -> None:
        costs = [
            SessionCost(DAY, None, "unknown", 0.0, sport="swim", duration_s=1800.0),
            SessionCost(DAY, 80.0, "hr", 0.0, sport="padel", duration_s=None),
        ]
        rows = day_sports(costs, DAY)
        self.assertEqual(
            [("Schwimmen", None, 30), ("padel", 80, None)],
            [(r["label"], r["kcal"], r["duration_min"]) for r in rows],
        )
        # Sessions without a start time come last.
        self.assertEqual([None, None], [r["start"] for r in rows])


if __name__ == "__main__":
    unittest.main()
