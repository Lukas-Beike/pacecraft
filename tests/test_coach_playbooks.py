"""The nutrition playbook behind core rule 6i (#4866)."""

from __future__ import annotations

import unittest

from backend.coach.playbooks import (
    PLAYBOOK_CHARS,
    meal_planning_checks_playbook,
    meal_planning_playbook,
    nutrition_playbook,
)
from backend.coach.prompt import COACH_PROMPT


class NutritionPlaybookTests(unittest.TestCase):
    def test_the_playbook_is_empty_without_nutrition(self) -> None:
        self.assertEqual("", nutrition_playbook(False))

    def test_the_playbook_is_bounded_and_carries_the_write_rules(self) -> None:
        text = nutrition_playbook(True)
        self.assertTrue(text.strip().startswith("<nutrition_playbook>"))
        self.assertLess(len(text), PLAYBOOK_CHARS)
        for marker in (
            "log_nutrition_template with the exact ID",
            "Never save hypothetical or negated consumption.",
            "Never split one meal into multiple diary writes",
            "nutrition_product:<id>",
            "The energy notes inform and never block.",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)

    def test_meal_planning_is_its_own_bounded_part(self) -> None:
        # #5022: rules 6i.4 and 6i.5 moved out; the nutrition part points to them.
        planning = meal_planning_playbook()
        self.assertTrue(planning.strip().startswith("<meal_planning_playbook>"))
        self.assertLess(len(planning), PLAYBOOK_CHARS)
        for marker in (
            "6i.4 Meal plans (#4932)",
            "check_meal_plan",
            "planned true",
            "target_changed",
            "meal_count",
            "proven_before_long",
            # #4993: the balance by food groups, habits and variety.
            "groups.week floors",
            "never reached",
            "fat_sources",
            "recent",
            "variety.repeated",
            # #4993: favourites, exclusions, referenced foods and new dishes.
            "favorites",
            "Never propose anything in not_suggested",
            "lookup_food with its food_id",
            "values own",
            '"geschätzt"',
            "new_foods",
            "1 to 2 new dishes per plan week",
            "dinner on easy days only",
            "not in race week",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, planning)
        # The checks are their own part; 6i.4 points to it (#4997).
        self.assertIn("kind meal_planning_checks", planning)
        self.assertNotIn("6i.4c", planning)
        nutrition = nutrition_playbook(True)
        self.assertIn("get_coaching_playbook with kind meal_planning", nutrition)
        self.assertNotIn("6i.5", nutrition)

    def test_the_checks_are_their_own_bounded_part(self) -> None:
        checks = meal_planning_checks_playbook()
        self.assertTrue(checks.strip().startswith("<meal_planning_checks_playbook>"))
        self.assertLess(len(checks), PLAYBOOK_CHARS)
        for marker in (
            # #4998: fibre.
            "6i.4c Fibre",
            "never call a day low in fibre from unknown entries",
            # #4999: the evening before.
            "evening_carbs",
            "below is a note, not a verdict",
            # #5005: the carriers, counts without blood values or mg.
            "reach dairy 14, oily_fish 1 portion a week",
            "no blood values or mg",
            # #5006: planned but not eaten, never a score.
            "propose less of what was planned but not eaten",
            "never a score to the athlete",
            # #4997: energy availability of a planned day.
            "6i.4g energy_availability: below_30 on a planned day: say so",
            "raise intake or move the deficit",
            "training energy is an estimate",
            "protected days take no deficit",
            "below_45 is information",
            # #5045: saturated fat from labels, unknown never 0, information only.
            "6i.4h Saturated fat from labels and databases",
            "groups.*.saturated",
            "entries_without",
            "never count unknown as 0",
            "below 10 % of energy",
            "no verdict",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, checks)

    def test_the_playbook_names_the_shopping_list_flow_without_a_write(self) -> None:
        text = meal_planning_playbook()
        for marker in (
            "Shopping list to Home Assistant (#4996)",
            "read_context_pack task shopping",
            "Only with a Home Assistant connector attached",
            "skip checked rows",
            "Writes nothing to Fuelcraft",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)

    def test_the_base_prompt_points_to_the_playbook(self) -> None:
        self.assertIn("Load the nutrition playbook for the full rules.", COACH_PROMPT)


if __name__ == "__main__":
    unittest.main()
