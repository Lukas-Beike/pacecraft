"""Exact source labels of the providers."""

from __future__ import annotations

import unittest

from backend.canonical.vocabulary import ProviderId
from backend.providers.source_labels import (
    INTERVALS_LABEL,
    WAHOO_LABEL,
    SourceView,
    provider_label,
)


class ProviderLabelTests(unittest.TestCase):
    def test_every_view_shows_the_providers_base_label(self) -> None:
        expected = {
            ProviderId.INTERVALS: INTERVALS_LABEL,
            ProviderId.GARMIN: "Garmin Connect",
            ProviderId.WAHOO: WAHOO_LABEL,
        }
        for provider in ProviderId:
            for view in SourceView:
                with self.subTest(provider=provider, view=view):
                    self.assertEqual(provider_label(provider, view), expected[provider])


if __name__ == "__main__":
    unittest.main()
