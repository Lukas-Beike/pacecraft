"""Which provider the body displays prefer.

Intervals.icu is output-only and never a source (athlete decision 2026-11-07);
the current weight and body fat are decided by the body records
(``backend.athlete.body_records``: an entry, a skinfold, then Garmin's copy), so
this table only names the provider a chart labels as its preferred one: Garmin,
then Wahoo where it has the kind (the profile weight).

This module is stdlib-only except for ``backend.canonical`` and must not import
``server.py``, providers or other domain packages.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from backend.canonical.vocabulary import MetricKind, ProviderId

PREFERRED_PROVIDERS: Final[Mapping[MetricKind, ProviderId]] = MappingProxyType(
    {
        MetricKind.WEIGHT: ProviderId.GARMIN,
        MetricKind.BODY_FAT: ProviderId.GARMIN,
    }
)


def preferred_provider(kind: MetricKind) -> ProviderId | None:
    """Return the provider displays prefer for ``kind``, or None."""
    return PREFERRED_PROVIDERS.get(kind)
