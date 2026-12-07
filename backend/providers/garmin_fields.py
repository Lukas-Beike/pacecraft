"""Shared Garmin field aliases and value lookup, without runtime dependencies."""

import re
from collections.abc import Mapping
from datetime import UTC, date, datetime, time, tzinfo
from itertools import islice
from typing import Any

GARMIN_CALENDAR_DATE_KEY = "calendarDate"
GARMIN_DATE_ALIASES = (GARMIN_CALENDAR_DATE_KEY, "summaryDate", "date")
GARMIN_MEASUREMENT_DATE_ALIASES = (
    "date",
    *GARMIN_DATE_ALIASES[:2],
    "measurementTime",
    "timestamp",
)
GARMIN_EXTENDED_DATE_ALIASES = (*GARMIN_DATE_ALIASES, "measurementTime", "timestamp")
GARMIN_HRV_SUMMARIES_KEY = "hrvSummaries"
GARMIN_SLEEP_DATE_KEYS = ("calendarDate", "summaryDate")
GARMIN_SLEEP_DURATION_ALIASES = ("sleepTimeSeconds", "sleepDuration")
GARMIN_SLEEP_SCORE_ALIASES = ("sleepScore", "overallSleepScore")
GARMIN_HRV_LAST_NIGHT_ALIASES = ("hrvLastNight", "lastNightAvg")
GARMIN_HRV_WEEKLY_ALIASES = ("hrvWeeklyAvg", "weeklyAvg")
GARMIN_RESTING_HR_ALIASES = ("restingHeartRate", "restingHR", "resting_heart_rate")
# One order for every reader. Garmin's training-readiness endpoint sends ``score``
# (garth's typed model, python-garminconnect-based MCP fixtures); the longer
# spellings are tolerated aliases of derived or relayed payloads.
GARMIN_READINESS_ALIASES = (
    "score",
    "trainingReadinessScore",
    "overallReadinessScore",
    "readinessScore",
    "trainingReadiness",
)
# Public Garmin gear clients type ``maximumMeters``; ``maximumMeter`` is tolerated.
GARMIN_GEAR_MAX_DISTANCE_ALIASES = ("maximumMeters", "maximumMeter")
GARMIN_GROUP_MAP_KEY = "groupMap"
GARMIN_GROUP_MAP_DATE_ALIASES = ("date", "calendarDate", "summaryDate")
GARMIN_GROUP_MAP_LIMIT = 1000
_DAY_TEXT_LENGTH = 10
GARMIN_VO2MAX_ALIASES = ("vo2MaxPreciseValue", "vo2MaxValue")
GARMIN_FTP_ALIASES = ("functionalThresholdPower", "ftp")
# A biometric range record (FTP history) gives its day in ``from`` and its FTP in
# ``value``; a bare ``value`` elsewhere is not FTP.
GARMIN_FTP_RANGE_DAY = "from"
GARMIN_FTP_RANGE_VALUE = "value"
GARMIN_BODY_FAT_ALIASES = (
    "bodyFat",
    "body_fat",
    "bodyFatPercent",
    "bodyFatPercentage",
    "fatPercent",
)
GARMIN_WEIGHT_UNIT_ALIASES = ("unitKey", "unit", "weightUnit")
GARMIN_STEPS_ALIASES = ("totalSteps", "total_steps", "steps", "stepCount", "step_count")
GARMIN_FLOORS_ALIASES = (
    "floorsAscended",
    "floors_ascended",
    "floors",
    "floorsUp",
    "floors_up",
)
GARMIN_TOTAL_KCAL_ALIASES = (
    "totalKilocalories",
    "total_kilocalories",
    "totalCalories",
    "total_calories",
    "calories",
)
GARMIN_ACTIVE_KCAL_ALIASES = (
    "activeKilocalories",
    "active_kilocalories",
    "activeCalories",
    "active_calories",
    "activeCaloriesBurned",
    "active_calories_burned",
)
GARMIN_RESTING_KCAL_ALIASES = (
    "bmrKilocalories",
    "bmr_kilocalories",
    "bmrCalories",
    "bmr_calories",
    "restingKilocalories",
    "resting_kilocalories",
    "restingCalories",
    "resting_calories",
    "basalMetabolicRateKilocalories",
)
GARMIN_ENDURANCE_SCORE_ALIASES = ("overallScore",)
GARMIN_ENDURANCE_WRAPPER_KEYS = ("enduranceScoreDTO", "enduranceScoreDTOList")
GARMIN_RACE_TIME_ALIASES = (
    "raceTime",
    "racePredictionTime",
    "predictedTime",
    "time",
    "seconds",
    "value",
)
GARMIN_RACE_DISTANCE_ALIASES = ("raceDistance", "distanceName", "raceType", "distance")
_COLON_TIME_PART = re.compile(r"\d{1,6}", re.ASCII)


# Garmin's range endpoint nests the daily values the per-day summary keeps flat.
_NESTED_DAILY_FIELDS = (
    (("calories", "burnedTotal"), "totalKilocalories"),
    (("calories", "burnedActive"), "activeKilocalories"),
    (("calories", "burnedResting"), "bmrKilocalories"),
    (("movement", "steps", "value"), "totalSteps"),
    (("movement", "floorsAscended", "value"), "floorsAscended"),
    (("stress", "avgLevel"), "averageStressLevel"),
    # The hydration, intensity-minute and pulse-ox blocks (#4798). No recorded
    # answer shows them, so each alias tries the likely nested names in order, the
    # first present one wins; the flat names are the SDK per-day summary's and
    # the hydration endpoint's.
    (("hydration", "valueInML"), "valueInML"),
    (("hydration", "intakeInML"), "valueInML"),
    (("hydration", "goalInML"), "goalInML"),
    (("hydration", "sweatLossInML"), "sweatLossInML"),
    (("hydration", "activityIntakeInML"), "activityIntakeInML"),
    (("intensityMinutes", "moderate"), "moderateIntensityMinutes"),
    (("intensityMinutes", "moderateMinutes"), "moderateIntensityMinutes"),
    (("intensityMinutes", "vigorous"), "vigorousIntensityMinutes"),
    (("intensityMinutes", "vigorousMinutes"), "vigorousIntensityMinutes"),
    (("intensityMinutes", "goal"), "intensityMinutesGoal"),
    (("intensityMinutes", "goalMinutes"), "intensityMinutesGoal"),
    (("pulseOx", "avgValue"), "averageSpo2"),
    (("pulseOx", "average"), "averageSpo2"),
    (("pulseOx", "lowestValue"), "lowestSpo2"),
    (("pulseOx", "lowest"), "lowestSpo2"),
)
# Flat names of the new daily blocks, one tuple per canonical kind.
GARMIN_HYDRATION_INTAKE_ALIASES = ("valueInML", "hydrationIntakeInML")
GARMIN_HYDRATION_GOAL_ALIASES = ("goalInML", "hydrationGoalInML")
GARMIN_SWEAT_LOSS_ALIASES = ("sweatLossInML",)
GARMIN_HYDRATION_ACTIVITY_ALIASES = ("activityIntakeInML",)
GARMIN_MODERATE_MINUTES_ALIASES = ("moderateIntensityMinutes",)
GARMIN_VIGOROUS_MINUTES_ALIASES = ("vigorousIntensityMinutes",)
GARMIN_INTENSITY_GOAL_ALIASES = ("intensityMinutesGoal",)
GARMIN_DAYTIME_SPO2_ALIASES = ("averageSpo2",)
GARMIN_DAYTIME_SPO2_LOWEST_ALIASES = ("lowestSpo2",)


def _nested_value(record: Mapping[str, Any], path: tuple[str, ...]) -> Any:
    value: Any = record
    for key in path:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value


# The day summary's wellness end time (#3530): the range endpoint nests it,
# the per-day summary keeps it flat; local clock time, so no timezone is needed.
# Each path with whether it is local clock time; the nested key is primary
# (Fable on #3530), local before GMT, then the flat names as aliases only.
_WELLNESS_END_PATHS: tuple[tuple[tuple[str, ...], bool], ...] = (
    (("wellnessChronology", "endTimestampLocal"), True),
    (("wellnessChronology", "endTimestampGmt"), False),
    (("endTimestampLocal",), True),
    (("endTimestampGmt",), False),
    (("wellnessEndTimeLocal",), True),
    (("wellnessEndTimeGmt",), False),
)
# The mapper's derived field: minutes after the day's local midnight.
GARMIN_WELLNESS_END_MINUTE = "wellnessEndMinuteLocal"
_MINUTES_PER_DAY = 1440


def _local_end(raw: object, local: bool, zone: tzinfo) -> datetime | None:
    """The end as naive local clock time: local ISO text as is; GMT ISO text
    and epoch milliseconds (always UTC) in ``zone``; else None."""
    if isinstance(raw, int | float) and not isinstance(raw, bool):
        try:
            return (
                datetime.fromtimestamp(raw / 1000, UTC)
                .astimezone(zone)
                .replace(tzinfo=None)
            )
        except OverflowError, OSError, ValueError:
            return None
    if not isinstance(raw, str):
        return None
    try:
        end = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    if local and end.tzinfo is None:
        return end
    aware = end if end.tzinfo is not None else end.replace(tzinfo=UTC)
    return aware.astimezone(zone).replace(tzinfo=None)


def wellness_end_minute(
    record: Mapping[str, Any], day: date, zone: tzinfo
) -> float | None:
    """Minutes after ``day``'s local midnight in ``zone`` where the record's
    wellness data ends, capped at the next midnight (1440); None when
    unreadable or not after the day's midnight (#3530)."""
    for path, local in _WELLNESS_END_PATHS:
        end = _local_end(_nested_value(record, path), local, zone)
        if end is None:
            continue
        minutes = (end - datetime.combine(day, time())).total_seconds() / 60
        return min(minutes, _MINUTES_PER_DAY) if minutes > 0 else None
    return None


def flatten_daily_summary(record: Mapping[str, Any]) -> Mapping[str, Any]:
    """Add the flat per-day aliases for a nested range-endpoint daily record.

    Existing flat keys win, so a per-day summary is returned unchanged. Only a
    number or text counts at a nested path: an object or list there (an unknown
    shape, #4798) leaves the next path or the stored flat value standing.
    """
    extra: dict[str, Any] = {}
    for path, alias in _NESTED_DAILY_FIELDS:
        value = _nested_value(record, path)
        if (
            alias not in extra
            and isinstance(value, int | float | str)
            and not isinstance(value, bool)
            and value != ""
        ):
            extra[alias] = value
    if not extra:
        return record
    flat = {
        key: value
        for key, value in record.items()
        if value not in (None, "")
        and not (key == "calories" and isinstance(value, Mapping))
    }
    return {**extra, **flat}


def colon_time_parts(text: str) -> list[int] | None:
    """Return the numbers of ``mm:ss`` or ``h:mm:ss`` text, or None for other text.

    Each part is one to six ASCII digits once its surrounding whitespace is
    stripped, so ``int`` neither fails on other digit characters nor converts
    unbounded text.
    """
    parts = [part.strip() for part in text.split(":")]
    if len(parts) not in (2, 3) or not all(
        _COLON_TIME_PART.fullmatch(part) for part in parts
    ):
        return None
    return [int(part) for part in parts]


def group_map_entries(groups: Any) -> list[tuple[Any, Mapping[str, Any]]]:
    """Return the (day, entry) pairs of an endurance ``groupMap``.

    Accepts a mapping keyed by day and a list of entries that carry their own
    day (its first ten characters); other shapes give none. In a list the first
    entry of a day wins. At most ``GARMIN_GROUP_MAP_LIMIT`` entries are read.
    """
    if isinstance(groups, Mapping):
        return [
            (day, item)
            for day, item in islice(groups.items(), GARMIN_GROUP_MAP_LIMIT)
            if isinstance(item, Mapping)
        ]
    if not isinstance(groups, list):
        return []
    entries: dict[Any, Mapping[str, Any]] = {}
    for item in groups[:GARMIN_GROUP_MAP_LIMIT]:
        day = first_present(item, GARMIN_GROUP_MAP_DATE_ALIASES)
        if day is not None:
            entries.setdefault(str(day)[:_DAY_TEXT_LENGTH], item)
    return list(entries.items())


def first_present(item: Any, keys: tuple[str, ...]) -> Any:
    """Return the first non-empty field value, preserving zero and False."""
    if not isinstance(item, Mapping):
        return None
    return next((item[key] for key in keys if item.get(key) not in (None, "")), None)
