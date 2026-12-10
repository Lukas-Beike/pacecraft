"""An explicit current-data request refreshes Garmin and waits for it.

Garmin is the only sync provider since #4866: Intervals.icu is a read-only
connection and Wahoo the profile-weight target, so no refresh is queued for them.
"""

import unittest

from backend.canonical.vocabulary import GARMIN_ID, INTERVALS_ID, WAHOO_ID
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY


class CurrentDataRefreshTests(unittest.TestCase):
    def test_garmin_is_the_only_waiting_coach_target(self) -> None:
        registry = DEFAULT_PROVIDER_REGISTRY
        targets = registry.coach_refresh_targets()

        self.assertEqual((GARMIN_ID,), tuple(targets))
        self.assertNotIn(WAHOO_ID, targets)
        self.assertNotIn(INTERVALS_ID, targets)
        self.assertTrue(registry.get(GARMIN_ID).coach_waits_for_completion)


if __name__ == "__main__":
    unittest.main()
