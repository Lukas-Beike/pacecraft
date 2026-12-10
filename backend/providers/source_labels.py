"""Exact source labels of the providers, one table for all views.

The PWA compares source labels as exact strings. This module records, for each
view that shows a provider's label, the string that the view shows.
``provider_label`` is the label a view shows for a provider; the body history and
the daily health show the provider's base label.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Final

from backend.canonical.vocabulary import ProviderId
from backend.providers.garmin_health_mapping import GARMIN_LABEL

INTERVALS_LABEL: Final = "Intervals.icu"
WAHOO_LABEL: Final = "Wahoo"


class SourceView(StrEnum):
    """An output that shows source labels, named by the reader that emits it."""

    BODY_HISTORY = "body_history"  # performance/body.py
    DAILY_HEALTH = "daily_health"  # performance/daily_health.py


_PROVIDER_LABELS: Final[Mapping[ProviderId, str]] = {
    ProviderId.INTERVALS: INTERVALS_LABEL,
    ProviderId.GARMIN: GARMIN_LABEL,
    ProviderId.WAHOO: WAHOO_LABEL,
}


def provider_label(provider: ProviderId, view: SourceView) -> str:
    """Return the label that ``view`` shows for ``provider``."""
    del view  # every view shows the base label
    return _PROVIDER_LABELS[provider]
