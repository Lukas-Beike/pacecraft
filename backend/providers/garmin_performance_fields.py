"""Garmin wire field names that performance code reads from stored payloads.

The performance package must not know Garmin payload keys.  It imports these
names so a change in the Garmin wire format stays inside the provider adapter.
"""

from typing import Final

from backend.providers.garmin_fields import (
    GARMIN_HRV_WEEKLY_ALIASES,
)

CALENDAR_DATE: Final = "calendarDate"
SUMMARY_DATE: Final = "summaryDate"
ACTIVITY_START_LOCAL: Final = "startTimeLocal"
WEEKLY_HRV_AVERAGE, WEEKLY_AVERAGE = GARMIN_HRV_WEEKLY_ALIASES

OBSERVATION_DATE_FIELDS: Final = (
    CALENDAR_DATE,
    SUMMARY_DATE,
    "date",
    "measurementDate",
    "timestampGMT",
    "timestamp",
    ACTIVITY_START_LOCAL,
    "startTimeGMT",
)
