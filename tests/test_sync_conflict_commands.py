"""Focused tests for the competition conflict command."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from backend.sync.conflict_commands import SyncConflictCommandService


class SyncConflictCommandServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.competitions = Mock()
        self.service = SyncConflictCommandService(self.competitions)

    def test_resolves_competition_with_normalized_strategy(self) -> None:
        self.competitions.resolve_conflict.return_value = {
            "status": "resolved",
            "competition": {"id": "competition-1"},
        }

        result = self.service.resolve_local(" competition-1 ", " ADOPT_REMOTE ")

        self.competitions.resolve_conflict.assert_called_once_with(
            "competition-1", "adopt_remote"
        )
        self.assertEqual(
            result,
            {"ok": True, "status": "resolved", "competition": {"id": "competition-1"}},
        )

    def test_missing_strategy_keeps_local(self) -> None:
        self.competitions.resolve_conflict.return_value = {"status": "resolved"}

        self.service.resolve_local("missing-local-id")

        self.competitions.resolve_conflict.assert_called_once_with(
            "missing-local-id", "keep_local"
        )


if __name__ == "__main__":
    unittest.main()
