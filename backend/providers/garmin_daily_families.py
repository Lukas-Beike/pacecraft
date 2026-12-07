"""The raw Garmin reads of the once-a-day set and their call saving (#4800, #4801).

Eight Personal API families are read as they come, with no mapping yet: each
answer is one snapshot section named after its family. The families belong to the
daily metrics (``GARMIN_DAILY_METRIC_SOURCES``) and exist only through the
Personal API; an SDK-only setup reads none of them.

Five more reads of the unofficial SDK (``sdk=True``, #4801) follow the same rules:
Personal API first, the SDK only for what it lacks. They run in the day's SDK read,
so a run without an SDK login skips them silently (no login just for them), and
each SDK call is counted in ``garmin_calls`` as an SDK read. Four are stored raw
(``health_status``, ``stamina_curve``, ``body_battery_message``, ``exercise_stats``);
``manual_stress`` is mapped by the health mapper. A later probe may find that the
Personal API serves some of them; the entry then loses its ``sdk`` flag.

A family that answered nothing (404 or empty) on 7 days in a row is skipped from
then on and read once more 7 days after its last read. A family is read once a
local day. Its state, per family ``{"empty": consecutive empty days, "on": the day
of the last read, failed or not, "failed": consecutive failed reads (only while it
fails)}``, is
kept in the Garmin ``provider_sync`` as ``daily_families``.

Only a rate limit lands in the payload ``errors``; any other failure of a raw family
is logged and counted in ``failed``, so it never makes a run partial.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from functools import partial
from typing import Any, Final

from backend.providers.garmin_capability import (
    NOT_FOUND,
    RATE_LIMITED,
    capability_failure_class,
)
from backend.providers.garmin_fields import GARMIN_DATE_ALIASES
from backend.providers.garmin_personal import GarminPersonalClient

EMPTY_DAYS_BEFORE_SKIP: Final = 7
REPROBE_AFTER_DAYS: Final = 7
# The wellness activity summaries cover the last week, ending today.
WELLNESS_ACTIVITY_DAYS: Final = 7
# The hand-logged stress levels cover the last week; the strength exercise totals
# and the stamina curve change the last 28 days, each ending today.
MANUAL_STRESS_DAYS: Final = 7
EXERCISE_STATS_DAYS: Final = 28

ExternalCall = Callable[[str, str, Callable[[], Any], dict[str, Any] | None], Any]


@dataclass(frozen=True)
class Family:
    section: str
    method: str
    arguments: Callable[[date], tuple[str, ...]]
    # Read through the unofficial SDK, not the Personal API (#4801).
    sdk: bool = False


def _window(day: date, days: int) -> tuple[str, str]:
    """The ISO first and last day of the ``days`` days ending ``day``."""
    return (day - timedelta(days=days - 1)).isoformat(), day.isoformat()


FAMILIES: Final = (
    Family("hrv_readings", "get_hrv_night", lambda day: (day.isoformat(),)),
    Family("spo2_acclimation", "get_spo2_acclimation", lambda day: (day.isoformat(),)),
    Family("user_settings", "get_profile_settings", lambda day: ()),
    Family("fitness_age", "get_fitness_age", lambda day: (day.isoformat(),)),
    Family(
        "weight_goal", "get_weight_goal", lambda day: (day.isoformat(), day.isoformat())
    ),
    Family(
        "wellness_activities",
        "get_wellness_activities",
        lambda day: (
            (day - timedelta(days=WELLNESS_ACTIVITY_DAYS - 1)).isoformat(),
            day.isoformat(),
        ),
    ),
    # Yesterday's log: the day's first run is in the morning, when today's is empty.
    Family(
        "food_logs",
        "get_food_logs",
        lambda day: ((day - timedelta(days=1)).isoformat(),),
    ),
    Family("menstrual_cycle", "get_menstrual_cycle", lambda day: (day.isoformat(),)),
    # The SDK families come after the Personal ones (#4801).
    Family("health_status", "get_health_status", lambda day: (day.isoformat(),), True),
    Family(
        "stamina_curve",
        "get_stamina_curve_change",
        lambda day: _window(day, EXERCISE_STATS_DAYS),
        True,
    ),
    Family("body_battery_message", "get_body_battery_message", lambda day: (), True),
    # Mapped (MANUAL_STRESS), so it is no raw section.
    Family(
        "manual_stress",
        "get_manual_stress_levels",
        lambda day: _window(day, MANUAL_STRESS_DAYS),
        True,
    ),
    Family(
        "exercise_stats",
        "get_exercise_stats",
        lambda day: (*_window(day, EXERCISE_STATS_DAYS), "daily", "strength_training"),
        True,
    ),
)
FAMILY_SECTIONS: Final = tuple(family.section for family in FAMILIES)


def family_due(entry: Mapping[str, Any], today: date) -> bool:
    """Whether a family is read today: not twice a day, and until it answered nothing
    on 7 days in a row, then 7 days after its last read (a failed weekly probe
    waits another week, which saves the calls of a skipped family)."""
    if entry.get("on") == today.isoformat():
        return False
    try:
        if int(entry.get("empty") or 0) < EMPTY_DAYS_BEFORE_SKIP:
            return True
        return (today - date.fromisoformat(str(entry.get("on")))).days >= (
            REPROBE_AFTER_DAYS
        )
    except TypeError, ValueError:
        return True


def _answer(section: str, value: Any) -> dict[str, Any] | list[Any] | None:
    """The non-empty answer, or None when Garmin answered nothing."""
    if value is None:
        return None
    if not isinstance(value, dict | list):
        raise TypeError(f"Invalid Garmin {section} response")
    return None if _hollow(value) else value


def _hollow(value: Any) -> bool:
    """Whether an answer holds nothing but its day: empty values, date keys and
    parts that are themselves hollow (Gitar on #4817), so a date shell neither
    replaces the stored answer nor resets the empty-day count."""
    if isinstance(value, dict):
        return all(
            key in GARMIN_DATE_ALIASES or _hollow(item) for key, item in value.items()
        )
    if isinstance(value, list):
        return all(_hollow(item) for item in value)
    return value in (None, "")


def _note_failure(
    state: dict[str, dict[str, Any]],
    section: str,
    exc: Exception,
    on_rate_limit: Callable[[str, Exception], None],
    warn: Callable[[str, str, BaseException], None] | None,
    today: date,
) -> None:
    """A rate limit is an error of the run; any other failure is logged with a fixed
    text (Garmin's answer is never logged), counted and stamped with the day, so a
    failing family is asked again tomorrow, not on every run of today (Gitar, #4817)."""
    if capability_failure_class(exc) == RATE_LIMITED:
        on_rate_limit(section, exc)
        return
    if warn:
        warn(section, "Garmin raw read failed", exc)
    entry = state.get(section, {})
    state[section] = {
        **entry,
        "on": today.isoformat(),
        "failed": int(entry.get("failed") or 0) + 1,
    }


def collect_daily_families(
    client: Any,
    today: date,
    payload: dict[str, Any],
    previous: Mapping[str, Any],
    external_call: ExternalCall,
    on_rate_limit: Callable[[str, Exception], None],
    warn: Callable[[str, str, BaseException], None] | None,
    *,
    daily: bool,
    current: bool,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Read the families that are due into ``payload``; return the ``provider_sync``
    part ``{"daily_families": state}``, or nothing when nothing was read.

    Only a daily run (``daily``) of a current read (``current``) reads: a Personal
    family needs a Personal API client, an SDK family a logged-in SDK (the transport
    lacks its method otherwise, and it is skipped silently). A rate limit goes to
    ``on_rate_limit`` (the run's errors), any other failure to ``warn`` (a log) and
    the family's ``failed`` count; the family is stamped with today, so it is read
    again on its next due day, and never stops the others.
    """
    served = _served(client) if daily and current else []
    if not served:
        return {}
    state: dict[str, dict[str, Any]] = {
        family.section: dict(previous[family.section])
        for family in FAMILIES
        if isinstance(previous.get(family.section), Mapping)
    }
    for family in served:
        entry = state.get(family.section, {})
        if not family_due(entry, today):
            continue
        fetch = partial(getattr(client, family.method), *family.arguments(today))
        try:
            answer = _answer_or_none(family.section, external_call, fetch)
        except Exception as exc:  # noqa: BLE001 - one family never stops the others.
            _note_failure(state, family.section, exc, on_rate_limit, warn, today)
            continue
        if answer is not None:
            payload[family.section] = answer
        state[family.section] = {
            "empty": 0 if answer is not None else int(entry.get("empty") or 0) + 1,
            "on": today.isoformat(),
        }
    return {"daily_families": state}


def _answer_or_none(
    section: str, external_call: ExternalCall, fetch: Callable[[], Any]
) -> dict[str, Any] | list[Any] | None:
    """The family's answer; an SDK 404 is "no answer", as the Personal transport
    reads its own."""
    try:
        return _answer(section, external_call("garmin", section, fetch, None))
    except Exception as exc:
        if capability_failure_class(exc) == NOT_FOUND:
            return None
        raise


def _served(client: Any) -> list[Family]:
    """The families this transport serves: a Personal family needs the Personal API,
    an SDK family a logged-in SDK (the transport lacks its method otherwise)."""
    personal = isinstance(getattr(client, "personal", None), GarminPersonalClient)
    return [
        family
        for family in FAMILIES
        if (callable(getattr(client, family.method, None)) if family.sdk else personal)
    ]
