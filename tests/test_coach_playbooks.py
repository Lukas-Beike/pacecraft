"""The nutrition playbook behind core rule 6i (#4866)."""

from __future__ import annotations

import unittest

from backend.coach.playbooks import nutrition_playbook
from backend.coach.prompt import COACH_PROMPT


class NutritionPlaybookTests(unittest.TestCase):
    def test_the_playbook_is_empty_without_nutrition(self) -> None:
        self.assertEqual("", nutrition_playbook(False))

    def test_the_playbook_is_bounded_and_carries_the_write_rules(self) -> None:
        text = nutrition_playbook(True)
        self.assertTrue(text.strip().startswith("<nutrition_playbook>"))
        self.assertLess(len(text), 6000)
        for marker in (
            "log_nutrition_template with the exact ID",
            "Never save hypothetical or negated consumption.",
            "Never split one meal into multiple diary writes",
            "nutrition_product:<id>",
            "The energy notes inform and never block.",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)

    def test_the_playbook_names_the_shopping_list_flow_without_a_write(self) -> None:
        text = nutrition_playbook(True)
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
