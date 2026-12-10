"""Read the canonical body inputs of a synthetic Garmin payload through the real mapper."""

from datetime import UTC, date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from backend.canonical.records import Observation
from backend.performance.canonical_body import read_body_inputs
from backend.providers.garmin_health_mapping import map_garmin_health

SYNCED_AT = datetime(2026, 10, 12, 8, tzinfo=UTC)


class StubReader:
    """Serves observations by kind, inclusive observed_on window and sport."""

    def __init__(self, observations: tuple[Observation, ...]) -> None:
        self._observations = observations

    def observations(self, _db, kind, *, start=None, end=None, sport=None):
        return tuple(
            item
            for item in self._observations
            if item.kind is kind
            and (start is None or item.observed_on >= start)
            and (end is None or item.observed_on <= end)
            and (sport is None or item.sport is sport)
        )


def garmin_body_from_payload(
    payload: dict[str, Any], today: date, *, retrieved_at: datetime = SYNCED_AT
):
    """Map a synthetic Garmin payload and read its canonical weight and body fat."""
    observations = map_garmin_health(
        dict(payload), zone=ZoneInfo("UTC"), retrieved_at=retrieved_at
    ).records
    return read_body_inputs(StubReader(tuple(observations)), None, today)
