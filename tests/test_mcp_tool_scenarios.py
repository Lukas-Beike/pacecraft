"""Profile scenarios of the MCP write tools (#4404).

The scripted calls run through the MCP surface of a writing credential, the
path every client uses since the in-app dialogue is gone: the profile patch keeps its
guards. The coverage matrix of every offered tool is in
``test_coach_tool_coverage``; the MCP authority's denials are in
``test_mcp_writes``.
"""

import unittest

from dialogue_harness import McpDialogueHarness, server


class McpProfileScenarioTests(McpDialogueHarness, unittest.TestCase):
    def test_a_profile_patch_conflict_is_atomic_and_can_be_repaired(self):
        server.ATHLETE_DATA.profile().save(
            {"name": "Synthetic", "goals": "Current facts"}
        )
        original = server.ATHLETE_DATA.profile().get()
        changes = [
            {"field": "name", "expected_value": "Synthetic", "value": "Updated"},
            {
                "field": "goals",
                "expected_value": "Old facts",
                "value": "New facts",
            },
        ]

        def repair(_):
            self.assertEqual(server.ATHLETE_DATA.profile().get(), original)
            return self.call(
                "update_profile",
                {
                    "changes": [
                        changes[0],
                        {
                            "field": "goals",
                            "expected_value": "Current facts",
                            "value": "Current facts. Daily walking.",
                        },
                    ]
                },
                ["local_profile"],
            )

        result, _ = self.turn(
            "Bitte dauerhaft im Profil merken",
            [
                lambda _: self.call(
                    "update_profile", {"changes": changes}, ["local_profile"]
                ),
                lambda _: self.call("read_profile"),
                repair,
                {"output_text": "Gespeichert."},
            ],
        )
        self.assertEqual(
            [step["result"]["ok"] for step in result["command_receipts"]],
            [False, True, True],
        )
        profile = server.ATHLETE_DATA.profile().get()
        self.assertEqual(profile["name"], "Updated")
        self.assertEqual(profile["goals"], "Current facts. Daily walking.")

    def test_a_conflict_in_one_field_does_not_hide_an_independent_save(self):
        server.ATHLETE_DATA.profile().save(
            {"name": "Synthetic", "goals": "Current facts"}
        )
        result, _ = self.turn(
            "Bitte speichere beide Profilangaben",
            [
                lambda _: self.call(
                    "update_profile",
                    {
                        "changes": [
                            {
                                "field": "goals",
                                "expected_value": "Old facts",
                                "value": "New facts",
                            },
                        ]
                    },
                    ["local_profile"],
                ),
                lambda _: self.call(
                    "update_profile",
                    {
                        "changes": [
                            {
                                "field": "name",
                                "expected_value": "Synthetic",
                                "value": "Updated",
                            },
                        ]
                    },
                    ["local_profile"],
                ),
                {"output_text": "Teilweise gespeichert."},
            ],
        )
        self.assertEqual(result["status"], "partial")
        self.assertEqual(server.ATHLETE_DATA.profile().get()["name"], "Updated")
        self.assertEqual(server.ATHLETE_DATA.profile().get()["goals"], "Current facts")

    def test_the_profile_rejects_unknown_duplicate_invalid_and_unscoped_changes(self):
        good = {"field": "name", "expected_value": "", "value": "Synthetic"}
        cases = [
            ([good], ["local_checkin"]),
            ([good, good], ["local_profile"]),
            ([{**good, "field": "api_key"}], ["local_profile"]),
            ([{**good, "value": None}], ["local_profile"]),
            ([{**good, "value": "x" * 4001}], ["local_profile"]),
            (
                [
                    good,
                    {
                        "field": "timezone",
                        "expected_value": server.ATHLETE_DATA.profile().get()[
                            "timezone"
                        ],
                        "value": "Mars/Test",
                    },
                ],
                ["local_profile"],
            ),
        ]
        before = server.ATHLETE_DATA.profile().get()
        for changes, scope in cases:
            result, _ = self.turn(
                "Bitte im Profil speichern",
                [
                    lambda _, c=changes, s=scope: self.call(
                        "update_profile", {"changes": c}, s
                    ),
                    {"output_text": "Nicht gespeichert."},
                ],
            )
            self.assertEqual(result["status"], "failed")
            self.assertEqual(server.ATHLETE_DATA.profile().get(), before)


if __name__ == "__main__":
    unittest.main()
