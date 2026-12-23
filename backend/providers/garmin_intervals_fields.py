"""Garmin values for the Intervals.icu mirror (#5132): the fields and their reads.

``FIELDS`` names each Intervals.icu field ``Garmin <term> (<unit>)``, codes it
``Garmin...``, describes its source and says which Garmin answer (family) and key
path it mirrors, converted to the field's unit. Texts are Garmin's own words
from fixed lists (or a formatted time); anything else is left out.

``read_personal_values`` reads the Personal API families (one day's summary
and sleep, HRV and cycling VO2max over the window) from the Personal client
only, never through the SDK; ``read_sdk_values`` the read-only SDK core
(readiness and training status per day; race predictions, lactate threshold and
cycling FTP, Garmin's latest values, on today only) from an open session, paced
like the Personal key. A rate limit or a rejected login stops either at once. Key names follow
Garmin's Personal API spec and the pinned ``garminconnect`` 0.3.22.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, Final

from backend.providers.garmin_capability import RATE_LIMITED, capability_failure_class
from backend.providers.garmin_personal import PERSONAL_PACER

_PERSONAL: Final = "Personal API"
_SDK: Final = "unofficial SDK"
_SDK_AUTH_ERROR: Final = "GarminConnectAuthenticationError"

# Fixed text lists: anything else is left out (Garmin's own words, never codes).
HRV_STATUSES: Final = frozenset({"POOR", "LOW", "UNBALANCED", "BALANCED"})
READINESS_LEVELS: Final = frozenset({"POOR", "LOW", "MODERATE", "HIGH", "PRIME"})
TRAINING_STATUSES: Final = frozenset(
    {
        "PEAKING",
        "PRODUCTIVE",
        "MAINTAINING",
        "RECOVERY",
        "UNPRODUCTIVE",
        "DETRAINING",
        "OVERREACHING",
        "STRAINED",
    }
)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _whole(value: Any) -> int | None:
    number = _number(value)
    return None if number is None else round(number)


def _tenth(value: Any) -> float | None:
    number = _number(value)
    return None if number is None else round(number, 1)


def _minutes(seconds: Any) -> int | None:
    number = _number(seconds)
    return None if number is None else round(number / 60)


def _hours(minutes: Any) -> float | None:
    number = _number(minutes)
    return None if number is None else round(number / 60, 1)


def _word(allowed: frozenset[str]) -> Callable[[Any], str | None]:
    def word(value: Any) -> str | None:
        return value if isinstance(value, str) and value in allowed else None

    return word


def _status(phrase: Any) -> str | None:
    """``PRODUCTIVE_3`` -> ``PRODUCTIVE``: Garmin numbers its feedback phrases."""
    if not isinstance(phrase, str):
        return None
    head, _, tail = phrase.rpartition("_")
    word = head if tail.isdigit() else phrase
    return word if word in TRAINING_STATUSES else None


def _clock(seconds: float) -> str:
    whole = round(seconds)
    return f"{whole // 3600}:{whole % 3600 // 60:02d}:{whole % 60:02d}"


def _race(seconds: Any) -> str | None:
    number = _number(seconds)
    return _clock(number) if number and number < 100 * 3600 else None


def _pace(speed: Any) -> str | None:
    """Lactate-threshold pace per km; Garmin scales a speed below 1 by a tenth."""
    number = _number(speed)
    if not number:
        return None
    pace = round(1000 / (number * 10 if number < 1 else number))
    return f"{pace // 60}:{pace % 60:02d}" if 120 <= pace <= 900 else None


@dataclass(frozen=True, slots=True)
class MirrorField:
    """One Intervals.icu field and the Garmin value it mirrors."""

    code: str
    name: str
    family: str
    path: tuple[str, ...]
    convert: Callable[[Any], Any]
    value_type: str = "numeric"

    @property
    def description(self) -> str:
        source = _SDK if self.family in SDK_FAMILIES else _PERSONAL
        field = ".".join((self.family, *self.path))
        return (
            f"Source: Garmin Connect ({source}, field `{field}`). Mirrored "
            "automatically by Pacecraft, not computed by Intervals.icu. "
            "Do not edit by hand."
        )


SDK_FAMILIES: Final = frozenset({"readiness", "trainingStatus", "race", "lt", "ftp"})
_F = MirrorField
FIELDS: Final = (
    _F("GarminBodyBatteryWake", "Garmin Body Battery Wake", "usersummary", ("bodyBatteryAtWakeTime",), _whole),
    _F("GarminBodyBatteryHigh", "Garmin Body Battery High", "usersummary", ("bodyBatteryHighestValue",), _whole),
    _F("GarminBodyBatteryLow", "Garmin Body Battery Low", "usersummary", ("bodyBatteryLowestValue",), _whole),
    _F("GarminBodyBatterySleep", "Garmin Body Battery Sleep Gain", "usersummary", ("bodyBatteryDuringSleep",), _whole),
    _F("GarminHrvStatus", "Garmin HRV Status", "hrvSummary", ("status",), _word(HRV_STATUSES), "text"),
    _F("GarminHrvWeeklyAvg", "Garmin HRV 7d Avg (ms)", "hrvSummary", ("weeklyAvg",), _whole),
    _F("GarminHrvBaselineLow", "Garmin HRV Baseline Low (ms)", "hrvSummary", ("baseline", "balancedLow"), _whole),
    _F("GarminHrvBaselineHigh", "Garmin HRV Baseline High (ms)", "hrvSummary", ("baseline", "balancedUpper"), _whole),
    _F("GarminStressAvg", "Garmin Stress Avg", "usersummary", ("averageStressLevel",), _whole),
    _F("GarminStressHighMin", "Garmin Stress High (min)", "usersummary", ("highStressDuration",), _minutes),
    _F("GarminSleepStress", "Garmin Sleep Stress Avg", "dailySleep", ("avgSleepStress",), _whole),
    _F("GarminSleepDeepMin", "Garmin Deep Sleep (min)", "dailySleep", ("deepSleepSeconds",), _minutes),
    _F("GarminSleepRemMin", "Garmin REM Sleep (min)", "dailySleep", ("remSleepSeconds",), _minutes),
    _F("GarminSleepAwakeMin", "Garmin Awake (min)", "dailySleep", ("awakeSleepSeconds",), _minutes),
    _F("GarminSleepNeedMin", "Garmin Sleep Need (min)", "dailySleep", ("sleepNeed", "actual"), _whole),
    _F("GarminSleepHR", "Garmin Sleeping HR (bpm)", "dailySleep", ("avgHeartRate",), _whole),
    _F("GarminSleepSpO2Low", "Garmin Lowest SpO2 Sleep (%)", "dailySleep", ("lowestSpO2Value",), _whole),
    _F("GarminSleepRespLow", "Garmin Lowest Respiration Sleep (brpm)", "dailySleep", ("lowestRespirationValue",), _tenth),
    _F("GarminIntensityModerate", "Garmin Intensity Min Moderate", "usersummary", ("moderateIntensityMinutes",), _whole),
    _F("GarminIntensityVigorous", "Garmin Intensity Min Vigorous", "usersummary", ("vigorousIntensityMinutes",), _whole),
    _F("GarminVo2maxCycling", "Garmin VO2max Cycling", "maxmet", ("cycling", "vo2MaxPreciseValue"), _tenth),
    _F("GarminTrainingReadiness", "Garmin Training Readiness", "readiness", ("score",), _whole),
    _F("GarminReadinessLevel", "Garmin Readiness Level", "readiness", ("level",), _word(READINESS_LEVELS), "text"),
    _F("GarminRecoveryHours", "Garmin Recovery Time (h)", "readiness", ("recoveryTime",), _hours),
    _F("GarminTrainingStatus", "Garmin Training Status", "trainingStatus", ("trainingStatusFeedbackPhrase",), _status, "text"),
    _F("GarminRace5k", "Garmin Race 5K", "race", ("time5K",), _race, "text"),
    _F("GarminRace10k", "Garmin Race 10K", "race", ("time10K",), _race, "text"),
    _F("GarminRaceHalf", "Garmin Race Half", "race", ("timeHalfMarathon",), _race, "text"),
    _F("GarminRaceMarathon", "Garmin Race Marathon", "race", ("timeMarathon",), _race, "text"),
    _F("GarminLthr", "Garmin LTHR (bpm)", "lt", ("speed_and_heart_rate", "heartRate"), _whole),
    _F("GarminLtPace", "Garmin LT Pace (/km)", "lt", ("speed_and_heart_rate", "speed"), _pace, "text"),
    _F("GarminFtpCycling", "Garmin FTP Cycling (W)", "ftp", ("functionalThresholdPower",), _whole),
)  # fmt: skip


def _record(payload: Any) -> Any:
    """A single record: a list's first item, else the payload."""
    if isinstance(payload, list):
        return next((item for item in payload if isinstance(item, dict)), None)
    return payload


def _status_record(payload: Any) -> Any:
    """The primary device's training status, else the only device's."""
    devices: Any = payload
    for key in ("mostRecentTrainingStatus", "latestTrainingStatusData"):
        devices = devices.get(key) if isinstance(devices, dict) else None
    if not isinstance(devices, dict):
        return None
    records = [record for record in devices.values() if isinstance(record, dict)]
    primary = [r for r in records if r.get("primaryTrainingDevice") is True]
    chosen = primary or records
    return chosen[0] if len(chosen) == 1 else None


def values_of(family: str, payload: Any) -> dict[str, Any]:
    """The mirrored values one Garmin answer of ``family`` holds."""
    values: dict[str, Any] = {}
    for field in FIELDS:
        if field.family != family:
            continue
        current = payload
        for key in field.path:
            current = current.get(key) if isinstance(current, dict) else None
        value = field.convert(current)
        if value is not None:
            values[field.code] = value
    return values


def _same(payload: Any) -> Any:
    return payload


def _sleep(payload: Any) -> Any:
    """The daily sleep record; an SDK-shaped answer wraps it in ``dailySleepDTO``."""
    if isinstance(payload, dict) and isinstance(payload.get("dailySleepDTO"), dict):
        return payload["dailySleepDTO"]
    return payload


def _day_of(record: Any) -> str | None:
    day = record.get("calendarDate") if isinstance(record, dict) else None
    return day[:10] if isinstance(day, str) else None


def _hrv_rows(payload: Any) -> list[tuple[str, Any]]:
    """Each HRV summary by its own ``calendarDate``."""
    rows = payload.get("hrvSummaries") if isinstance(payload, dict) else None
    return [
        (day, row)
        for row in (rows if isinstance(rows, list) else [])
        if (day := _day_of(row)) is not None
    ]


def _maxmet_rows(payload: Any) -> list[tuple[str, Any]]:
    """Each VO2max record by its cycling value's ``calendarDate``."""
    return [
        (day, row)
        for row in (payload if isinstance(payload, list) else [])
        if isinstance(row, dict) and (day := _day_of(row.get("cycling"))) is not None
    ]


# How a single answer becomes the one record its fields are read from.
_ONE: Final[dict[str, Callable[[Any], Any]]] = {
    "dailySleep": _sleep,
    "readiness": _record,
    "trainingStatus": _status_record,
    "race": _record,
    "ftp": _record,
}


class GarminReadHalted(Exception):
    """Garmin limited the account or rejected the login: the reads stop."""


def _halts(error: BaseException) -> bool:
    """A rate limit or a rejected login: every further call would fail too."""
    if capability_failure_class(error) == RATE_LIMITED:
        return True
    status = getattr(error, "status", None) or getattr(error, "upstream_status", None)
    return status in {401, 403} or type(error).__name__ == _SDK_AUTH_ERROR


def _taker(
    values: dict[str, dict[str, Any]],
    fail: Callable[[str, BaseException], None],
    pace: Callable[[], None] | None = None,
) -> Callable[..., None]:
    def take(family: str, read: Callable[[], Any], day: str | None = None) -> None:
        """One Garmin answer: a single day's record, or dated rows. A failed
        family stays empty; a rate limit or rejected login stops the reads."""
        try:
            if pace is not None:
                pace()
            rows = read() if day is None else [(day, _ONE.get(family, _same)(read()))]
            for dated, payload in rows:
                if dated in values:
                    values[dated].update(values_of(family, payload))
        except Exception as error:  # only this family stays empty
            fail(f"read_{family}", error)
            if _halts(error):
                raise GarminReadHalted from error

    return take


def read_personal_values(
    personal: Any,
    values: dict[str, dict[str, Any]],
    fail: Callable[[str, BaseException], None],
) -> None:
    """Fill each day of ``values`` (ISO day -> code -> value, ascending) from the
    Personal API families, from ``personal`` only. A failed family is told to
    ``fail`` (its step and the error); ``GarminReadHalted`` ends the reads."""
    take = _taker(values, fail)
    days = list(values)
    for day in days:
        take("usersummary", partial(personal.get_user_summary, day), day)
        take("dailySleep", partial(personal.get_daily_sleep, day), day)
    first, last = days[0], days[-1]
    take("hrvSummary", lambda: _hrv_rows(personal.get_hrv_range(first, last)))
    take("maxmet", lambda: _maxmet_rows(personal.get_max_metrics_range(first, last)))


def read_sdk_values(
    sdk: Any,
    values: dict[str, dict[str, Any]],
    today: str,
    fail: Callable[[str, BaseException], None],
) -> None:
    """Fill ``values`` from the read-only SDK core of an open session, each call
    behind the Personal key's pacer; Garmin's latest values go to ``today``,
    asked only when ``today`` is one of the days (#5142)."""
    take = _taker(values, fail, PERSONAL_PACER.wait)
    for day in values:
        take("readiness", partial(sdk.get_morning_training_readiness, day), day)
        take("trainingStatus", partial(sdk.get_training_status, day), day)
    if today not in values:
        return
    take("race", sdk.get_race_predictions, today)
    take("lt", sdk.get_lactate_threshold, today)
    take("ftp", sdk.get_cycling_ftp, today)
