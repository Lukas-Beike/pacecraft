"""Fuelling of the long sessions of the last weeks (#4912).

Pure rules over the Garmin activity list's thin feed (``garmin_activities``)
and the diary: which entries belong to a session, and per long session its
carbohydrates and drink per hour, the sodium from logged salt and the
carbohydrates before it per kg body weight. Reads only; nothing is stored.

Carbohydrate steps by duration follow Thomas, Erdman and Burke (2016), the
joint ACSM, Academy and Dietitians of Canada position stand (Med Sci Sports
Exerc 48(3):543-568); above 2.5 h the athlete chose up to 120 g/h (Hearris et
al. 2022; Podlogar et al. 2022), flagged above 90 g/h, where a benefit is not
yet shown (Wallis and Podlogar 2022). Entries count by their time as the
athlete decided for the earlier session report (SF3, #4477): before from four
hours ahead of the start, during from 15 minutes before the start to the end
(athlete, 2026-12-12); a link the athlete or an MCP client set, or cleared,
wins over the time (#4912). Long means any sport of at least 90 minutes, or a
shorter session with a linked entry.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import Any, Final

from backend.athlete.body_records import RESTING_LOOKBACK_DAYS
from backend.nutrition.energy_inputs import EnergySources
from backend.nutrition.intake_totals import salt_totals

POSITION_STAND: Final = "Thomas, Erdman und Burke 2016"
# A long session: a run or ride of at least an hour (athlete, #2804, #4912).
LONG_SESSION_S: Final = 90 * 60
# Intake from this long before the start counts as during it (athlete, F3).
START_TOLERANCE: Final = timedelta(minutes=15)
# The list covers this many weeks up to today.
WEEKS: Final = 8
# A pre-session entry counts from this long before the start (SF3).
PRE_SESSION_WINDOW: Final = timedelta(hours=4)
# Above this rate the athlete's chosen ceiling exceeds the position stand.
ESTABLISHED_MAX_G_PER_H: Final = 90
# Sodium is 39.3 % of the mass of table salt (NaCl).
SODIUM_SHARE_OF_SALT: Final = 0.393
# Salt counts only when the logged items mostly report it (#4047).
MIN_SALT_KNOWN_SHARE: Final = 0.5

Window = tuple[datetime, datetime]
# An entry's product: ``{"key", "name"}`` (#4925).
type ProductOf = Callable[[Mapping[str, Any]], list[dict[str, str]]]


def carbohydrate_per_hour(duration_s: float | None) -> dict[str, Any] | None:
    """The advised grams per hour during an effort of ``duration_s``, or None."""
    if not duration_s or duration_s <= 0:
        return None
    minutes = duration_s / 60
    if minutes < 45:
        return {"step": "none", "low_g": 0, "high_g": 0}
    if minutes <= 75:
        # Small amounts including a mouth rinse; the stand gives no gram rate.
        return {"step": "mouth_rinse", "low_g": None, "high_g": None}
    if minutes <= 150:
        # Above 90 g/h is flagged at every step with a gram rate (athlete, #4912).
        return {
            "step": "moderate",
            "low_g": 30,
            "high_g": 60,
            "established_max_g": ESTABLISHED_MAX_G_PER_H,
        }
    return {
        "step": "high",
        "low_g": 60,
        "high_g": 120,
        "established_max_g": ESTABLISHED_MAX_G_PER_H,
    }


def wall_clock(text: Any) -> datetime:
    """A local time as a naive wall-clock value, dropping any UTC offset."""
    return datetime.fromisoformat(str(text)).replace(tzinfo=None)


def session_window(session: Mapping[str, Any]) -> Window | None:
    """``(start, end)`` of a session on the local wall clock, else None."""
    try:
        start = wall_clock(session["started_at_local"])
    except KeyError, TypeError, ValueError:
        return None
    seconds = session.get("elapsed_duration_s") or session.get("moving_duration_s")
    return start, start + timedelta(seconds=float(seconds or 0))


def _side(moment: datetime, window: Window, elsewhere: Sequence[Window]) -> str | None:
    """``during``, ``before`` or None: where a time lies around one session.

    During runs from ``START_TOLERANCE`` before the start to the end. A time
    inside another session belongs to that one; without a known duration
    nothing is known to lie during a session.
    """
    start, end = window
    early = start - START_TOLERANCE
    timed = [o for o in elsewhere if o[1] > o[0]]
    if end > start and start <= moment <= end:
        return "during"
    # The tolerance before the start yields to another session's own time and
    # to one that starts sooner after the moment.
    claimed = any(o[0] <= moment <= o[1] or moment < o[0] < start for o in timed)
    if end > start and early <= moment < start and not claimed:
        return "during"
    if any(o[0] - START_TOLERANCE <= moment <= o[1] for o in timed):
        return None
    if start - PRE_SESSION_WINDOW <= moment < early:
        return "before"
    return None


def assign(
    sessions: Sequence[Mapping[str, Any]], entries: Iterable[Mapping[str, Any]]
) -> dict[str, dict[str, list[Mapping[str, Any]]]]:
    """The entries before and during each session, by session id.

    A chosen link (``session_chosen``) wins: a linked slot entry belongs to its
    session, before or during by its type, and a cleared one to none. Every
    other entry with a known time counts by that time, whatever its meal type.
    """
    windows = {str(s["id"]): session_window(s) for s in sessions}
    found: dict[str, dict[str, list[Mapping[str, Any]]]] = {
        sid: {"before": [], "during": []} for sid in windows
    }
    for entry in entries:
        for sid, side in _places(entry, windows):
            if sid in found:
                found[sid][side].append(entry)
    return found


def entry_sessions(
    sessions: Sequence[Mapping[str, Any]], entries: Iterable[Mapping[str, Any]]
) -> dict[str, tuple[Mapping[str, Any], bool]]:
    """Each entry's session by entry id, with whether its time chose it.

    The same rule as ``assign``: a chosen link wins, else the earliest session
    the entry's time falls around. An entry without a session is left out.
    """
    by_id = {str(s["id"]): s for s in sessions}
    found: dict[str, tuple[Mapping[str, Any], bool]] = {}
    for sid, parts in assign(sessions, entries).items():
        for entry in (e for side in parts.values() for e in side):
            found.setdefault(
                str(entry["id"]), (by_id[sid], not entry.get("session_chosen"))
            )
    return found


def _places(
    entry: Mapping[str, Any], windows: Mapping[str, Window | None]
) -> list[tuple[str, str]]:
    """``(session id, side)`` of every session one entry belongs to."""
    linked = str(entry.get("session_id") or "")
    # A chosen link wins; one whose activity left the list counts by time again.
    if entry.get("session_chosen") and (not linked or linked in windows):
        chosen = "during" if entry.get("meal_type") == "during_session" else "before"
        return [(linked, chosen)] if linked else []
    moment = _known_time(entry)
    return [] if moment is None else _timed_places(moment, windows)


def _timed_places(
    moment: datetime, windows: Mapping[str, Window | None]
) -> list[tuple[str, str]]:
    """``(session id, side)`` of a known time; during one session only: with
    equal starts the first by start and id keeps it (Gitar on #4936)."""
    places = []
    for sid, window in windows.items():
        others = [w for other, w in windows.items() if other != sid and w]
        side = None if window is None else _side(moment, window, others)
        if side:
            places.append((sid, side))
    during = sorted(
        (windows[sid] or (moment, moment), sid)
        for sid, side in places
        if side == "during"
    )
    return [p for p in places if p[1] != "during" or p[0] == during[0][1]]


def _known_time(entry: Mapping[str, Any]) -> datetime | None:
    if not entry.get("logged_time_known", True):
        return None
    try:
        return wall_clock(entry["logged_at"])
    except KeyError, TypeError, ValueError:
        return None


def _sum_known(values: Iterable[Any]) -> float | None:
    """The sum, or None when there is no value or one is unknown."""
    numbers = list(values)
    if not numbers or any(value is None for value in numbers):
        return None
    return float(sum(numbers))


def _per_hour(value: float | None, hours: float | None) -> float | None:
    return None if value is None or not hours else round(value / hours, 1)


def _sodium_mg(entries: Sequence[Mapping[str, Any]]) -> float | None:
    salt_g, known_share = salt_totals(entries)
    if salt_g is None or known_share < MIN_SALT_KNOWN_SHARE:
        return None
    return salt_g * SODIUM_SHARE_OF_SALT * 1000


def session_fuelling(
    session: Mapping[str, Any],
    before: Sequence[Mapping[str, Any]],
    during: Sequence[Mapping[str, Any]],
    weight_kg: float | None,
    product_of: ProductOf | None = None,
) -> dict[str, Any]:
    """The facts of one session; an unknown value stays None, never 0.

    ``product_of`` names an entry's product for the per-product table (#4925)."""
    window = session_window(session)
    seconds = None if window is None else (window[1] - window[0]).total_seconds()
    hours = seconds / 3600 if seconds else None
    carbs = _sum_known(e.get("carbs_g") for e in during)
    # A drink without ml counts as 0 ml, e.g. a gel (athlete, #3234).
    volume = float(sum(e.get("volume_ml") or 0.0 for e in during)) if during else None
    sweat = session.get("water_estimated_ml")
    pre_carbs = _sum_known(e.get("carbs_g") for e in before)
    main = max(before, key=lambda e: e.get("carbs_g") or 0, default=None)
    # Only a known time before the start gives a lead time, never the noon anchor.
    moment = None if main is None else _known_time(main)
    lead = (
        None
        if moment is None or window is None or moment >= window[0]
        else round((window[0] - moment).total_seconds() / 60)
    )
    return {
        "id": session["id"],
        "sport": session.get("sport"),
        "started_at_local": session.get("started_at_local"),
        "duration_s": seconds,
        "advised": carbohydrate_per_hour(seconds),
        "during": {
            "entries": len(during),
            "carbs_g": carbs,
            "carbs_g_per_h": _per_hour(carbs, hours),
            "volume_ml": volume,
            "ml_per_h": _per_hour(volume, hours),
            "entries_without_volume": sum(e.get("volume_ml") is None for e in during),
            "sodium_mg_per_h": _per_hour(_sodium_mg(during) if during else None, hours),
            # Garmin's sweat-loss estimate of the session, for comparison only.
            "sweat_loss_ml_per_h": _per_hour(
                float(sweat) if isinstance(sweat, (int, float)) else None, hours
            ),
        },
        "before": {
            "entries": len(before),
            "carbs_g": pre_carbs,
            "carbs_g_per_kg": None
            if pre_carbs is None or not weight_kg
            else round(pre_carbs / weight_kg, 2),
            # The lead time of the largest pre-session entry.
            "minutes_before": lead,
        },
        "entries": [
            {
                "id": e.get("id"),
                "side": side,
                "description": e.get("description"),
                "carbs_g": e.get("carbs_g"),
                "volume_ml": e.get("volume_ml"),
                "linked": bool(e.get("session_chosen")),
                **({"products": product_of(e)} if product_of else {}),
            }
            for side, found in (("before", before), ("during", during))
            for e in found
        ],
    }


def is_long(session: Mapping[str, Any]) -> bool:
    """A session of any sport of at least 90 minutes (athlete, F1)."""
    window = session_window(session)
    return (
        window is not None and (window[1] - window[0]).total_seconds() >= LONG_SESSION_S
    )


def weight_on(weights: Mapping[date, float], day: date) -> float | None:
    """The last weigh-in up to ``day`` (the profile's dated values included,
    #3557); the profile's own field is no current weight (#3640)."""
    known = [d for d in weights if d <= day]
    return weights[max(known)] if known else None


def long_session_fuelling(
    sessions: Sequence[Mapping[str, Any]],
    entries: Sequence[Mapping[str, Any]],
    weights: Mapping[date, float],
    product_of: ProductOf | None = None,
) -> list[dict[str, Any]]:
    """The fuelling of every long session and of every shorter one with a
    linked entry, newest first."""
    assigned = assign(sessions, entries)
    result = []
    for session in sessions:
        parts = assigned[str(session["id"])]
        linked = any(e.get("session_chosen") for side in parts.values() for e in side)
        if not (is_long(session) or linked):
            continue
        day = wall_clock(session["started_at_local"]).date()
        result.append(
            session_fuelling(
                session,
                sorted(parts["before"], key=lambda e: str(e.get("logged_at"))),
                sorted(parts["during"], key=lambda e: str(e.get("logged_at"))),
                weight_on(weights, day),
                product_of,
            )
        )
    return sorted(result, key=lambda s: str(s["started_at_local"]), reverse=True)


def read_long_session_fuelling(
    db: Any,
    sources: EnergySources,
    today: date,
    product_of: ProductOf | None = None,
) -> dict[str, Any]:
    """The long sessions of the last ``WEEKS`` weeks with their fuelling.

    The day before the list is read too, so an entry inside an earlier
    session that ends after midnight is not counted before a later one.
    """
    first = today - timedelta(weeks=WEEKS) + timedelta(days=1)
    before = first - timedelta(days=1)
    sessions = list(sources.sessions(db, before, today))
    entries = sources.diary(db, before, today)
    weights = sources.weights(db, first - timedelta(days=RESTING_LOOKBACK_DAYS), today)
    found = long_session_fuelling(sessions, entries, weights, product_of)
    return {
        "weeks": WEEKS,
        "source": POSITION_STAND,
        "sessions": [
            s for s in found if wall_clock(s["started_at_local"]).date() >= first
        ],
    }
