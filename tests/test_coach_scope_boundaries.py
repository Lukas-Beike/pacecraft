import unittest

from backend.coach.authorization import require_coach_scope
from backend.errors import AppError


class CoachScopeBoundaryTests(unittest.TestCase):
    def test_require_coach_scope_allows_matching_scope(self):
        require_coach_scope(
            {"authorization_scope": ["local_plan", "plan:42"]}, "plan:41", "plan:42"
        )

    def test_require_coach_scope_denies_missing_scope(self):
        with self.assertRaises(AppError) as raised:
            require_coach_scope(
                {"authorization_scope": ["local_plan"]}, "intervals_sync"
            )

        self.assertEqual(raised.exception.status, 403)
        self.assertEqual(raised.exception.reason, "intent_scope_denied")
        self.assertEqual(
            raised.exception.message,
            "Die strukturierte Coach-Autorisierung umfasst dieses Objekt nicht.",
        )
        # The model learns which token its _request lacked; the text stays.
        self.assertEqual(
            getattr(raised.exception, "required_scope", None), ["intervals_sync"]
        )


if __name__ == "__main__":
    unittest.main()
