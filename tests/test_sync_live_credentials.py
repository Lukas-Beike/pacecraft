"""Credentials saved in the app apply to the next sync job without a restart.

The worker keeps its executor for its lifetime, so the job owners are resolved
per job and read the live configuration. No network, no provider account.
"""

from __future__ import annotations

import unittest
from unittest import mock

from backend import errors
from backend.sync.executor import PerJobOwner


class PerJobOwnerTests(unittest.TestCase):
    def test_builds_a_fresh_owner_for_every_job(self) -> None:
        owners = [mock.Mock(), mock.Mock()]
        owners[0].execute.return_value = {"n": 1}
        owners[1].execute.return_value = {"n": 2}
        build = mock.Mock(side_effect=owners)
        owner = PerJobOwner(build)
        build.assert_not_called()

        first = owner.execute({"id": "a"}, {}, "manual", job_type="refresh")
        second = owner.execute({"id": "b"}, {}, "manual", job_type="refresh")

        self.assertEqual((first, second), ({"n": 1}, {"n": 2}))
        self.assertEqual(build.call_count, 2)


class NotConfiguredMessageTests(unittest.TestCase):
    def test_messages_name_no_environment_variable(self) -> None:
        message = errors.INTERVALS_API_KEY_ERROR
        self.assertNotIn("INTERVALS_API_KEY", message)
        self.assertIn("Mehr → Anbindungen", message)

    def test_messages_name_the_provider(self) -> None:
        self.assertTrue(errors.INTERVALS_API_KEY_ERROR.startswith("Intervals.icu"))


if __name__ == "__main__":
    unittest.main()
