import unittest

from backend.nutrition.macro_ranges import macro_ranges


def session(minutes, hard=False, day="2026-11-02"):
    """One entry of ``training_calendar.training_day``."""
    return {"date": day, "duration_s": minutes * 60, "hard": hard}


class MacroRangeTests(unittest.TestCase):
    def test_weight_duration_and_intensity_boundaries(self):
        # Thomas et al. 2016, Table 1, at 90 kg (#3920): 3-5 g/kg below an
        # hour, 5-7 from 60 min, 6-10 from 90 min or 60 hard, 8-12 from 4 h.
        for minutes, hard, expected in [
            (59, False, (270, 450)),
            (60, False, (450, 630)),
            (90, False, (540, 900)),
            (120, False, (540, 900)),
            (30, True, (450, 630)),
            (60, True, (540, 900)),
            (239, False, (540, 900)),
            (240, False, (720, 1080)),
        ]:
            with self.subTest(minutes=minutes, hard=hard):
                ranges = macro_ranges(90, [session(minutes, hard)], "2026-11-02", 2700)
                self.assertEqual(expected, ranges["carbs_g"])
                self.assertEqual((153, 207), ranges["protein_g"])
                self.assertEqual((60, 90), ranges["fat_g"])

    def test_protein_widens_to_1_6_2_4_g_per_kg_only_in_a_deficit(self):
        # #3917: 90 kg x 1.6 and 2.4 g/kg; every other goal keeps 1.7 to 2.3.
        for goal, expected in [
            ("lose", (144, 216)),
            ("hold", (153, 207)),
            ("build", (153, 207)),
            ("", (153, 207)),
            (None, (153, 207)),
        ]:
            with self.subTest(goal=goal):
                ranges = macro_ranges(90, [], "2026-11-02", 2700, goal)
                self.assertEqual(expected, ranges["protein_g"])
        self.assertNotIn(
            "protein_g", macro_ranges(None, [], "2026-11-02", 2700, "lose")
        )

    def test_missing_inputs_do_not_invent_ranges(self):
        self.assertEqual({}, macro_ranges(None, None, "2026-11-02", 0))
        self.assertEqual((270, 450), macro_ranges(90, None, "2026-11-02", 0)["carbs_g"])
        # A session without a duration leaves the light default.
        unknown = {"date": "2026-11-02", "duration_s": None, "hard": True}
        self.assertEqual(
            (270, 450), macro_ranges(90, [unknown], "2026-11-02", 2700)["carbs_g"]
        )

    def test_sessions_add_up_and_one_hard_session_makes_the_day_hard(self):
        ranges = macro_ranges(90, [session(30), session(30)], "2026-11-02", 2700)
        self.assertEqual((450, 630), ranges["carbs_g"])
        ranges = macro_ranges(90, [session(30, True), session(30)], "2026-11-02", 2700)
        self.assertEqual((540, 900), ranges["carbs_g"])

    def test_only_the_days_own_sessions_count(self):
        other = session(120, True, day="2026-11-01")
        self.assertEqual(
            (270, 450), macro_ranges(90, [other], "2026-11-02", 2700)["carbs_g"]
        )
        self.assertEqual(
            (540, 900), macro_ranges(90, [other], "2026-11-01", 2700)["carbs_g"]
        )


if __name__ == "__main__":
    unittest.main()
