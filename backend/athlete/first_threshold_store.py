"""The athlete's first threshold heart rate (LT1) per sport, dated (#4522).

An LT1 is an athlete-entered observation (``first_threshold_hr`` in bpm, no
provider, label "Lokal") of one sport (run, ride); ``observed_on`` is the day it
is valid from and the details hold its origin (``measured`` or ``estimated``).
An edit is valid from today, so a past session keeps the LT1 of its own day
(athlete decision C4); a same-day edit replaces that day's row. A clear is a row
with the state ``none`` and the value 0, so it reads as no LT1 from its day on.

The LT1 of a sport on a day is the latest active row of that sport on or before
that day. ``BEGINNING`` dates the one-time copy of the profile's run LT1
(``backend.sync.first_threshold_seed``); until it ran, a run without a row reads
the profile's legacy value. A ride without a row has no own LT1: its readers keep
deriving it from the run's share of the threshold HR. Zone configurations are
never touched. The profile's LT1 fields are legacy and read only (#4522).
"""

from __future__ import annotations

import bisect
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from typing import Any, Final

from backend import change_history
from backend.athlete.skinfolds import local_provenance
from backend.canonical.first_threshold import (
    FIRST_THRESHOLD_BOUNDS,
    ORIGIN_ESTIMATED,
    ORIGIN_MEASURED,
)
from backend.canonical.records import MetricValue, Observation
from backend.canonical.vocabulary import MetricKind, SourceKind, Sport
from backend.db import canonical_store
from backend.errors import AppError

ENTITY_TYPE: Final = "first_threshold"
MAPPER_VERSION: Final = 1
SPORTS: Final = (Sport.RUN, Sport.RIDE)
ORIGINS: Final = (ORIGIN_MEASURED, ORIGIN_ESTIMATED)
# The day of the profile's run LT1 copied once: valid from the beginning.
BEGINNING: Final = date(1, 1, 1)
# The details state of a clear (value 0).
STATE_NONE: Final = "none"
# The share of the threshold HR an LT1 usually lies in; outside it is a hint.
HINT_SHARE: Final = (0.75, 0.95)
_ROWS_SQL: Final = (
    "SELECT sport, observed_on, value, details FROM observations WHERE metric = ? "
    "AND provider IS NULL AND source_kind = ? AND state = 'active' "
    "ORDER BY observed_on, id"
)


@dataclass(frozen=True, slots=True)
class FirstThreshold:
    """One LT1 in effect: bpm (None after a clear), origin and first valid day.

    ``valid_from`` is ``BEGINNING`` for the copied profile value and None for the
    profile's legacy value read before that copy.
    """

    bpm: float | None
    origin: str
    valid_from: date | None
    # An adopted estimate's method and window as sorted pairs (#4524), else None.
    estimate: tuple[tuple[str, str], ...] | None = None


class DatedFirstThresholds:
    """The LT1 of a sport on a day, from the stored rows and the legacy run value."""

    def __init__(
        self,
        rows: Iterable[tuple[Sport, FirstThreshold]] = (),
        legacy_run: FirstThreshold | None = None,
    ) -> None:
        self._by_sport: dict[Sport, list[FirstThreshold]] = {}
        for sport, value in rows:
            self._by_sport.setdefault(sport, []).append(value)
        for values in self._by_sport.values():
            values.sort(key=lambda value: value.valid_from or BEGINNING)
        self._legacy_run = legacy_run

    def on(self, sport: Sport, day: date) -> FirstThreshold | None:
        """The latest row of ``sport`` on or before ``day``; for a run without one
        the legacy profile value; else None."""
        values = self._by_sport.get(sport, [])
        index = bisect.bisect_right(
            [value.valid_from or BEGINNING for value in values], day
        )
        if index:
            return values[index - 1]
        return self._legacy_run if sport is Sport.RUN else None

    def in_span(
        self, sport: Sport, start: date, end: date | None
    ) -> list[FirstThreshold]:
        """Every LT1 of ``sport`` in effect on a day from ``start`` to before
        ``end`` (None: open-ended)."""
        first = self.on(sport, start)
        return [
            *([] if first is None else [first]),
            *(
                value
                for value in self._by_sport.get(sport, [])
                if value.valid_from
                and start < value.valid_from
                and (end is None or value.valid_from < end)
            ),
        ]

    def bpm_on(self, sport: Sport, day: date) -> float | None:
        found = self.on(sport, day)
        return None if found is None else found.bpm

    def cap_basis(self, day: date) -> tuple[float | None, bool]:
        """The run LT1 of ``day`` as a heart-rate cap reads it (#4523): bpm and
        whether it is an adopted estimate."""
        found = self.on(Sport.RUN, day)
        if found is None:
            return None, False
        return found.bpm, found.origin == ORIGIN_ESTIMATED


def share_hint(bpm: float, lthr: float | None) -> str:
    """Why an LT1 outside the usual share of the threshold HR is unusual, or empty."""
    low, high = HINT_SHARE
    if lthr and not low <= bpm / lthr <= high:
        return (
            f"Die erste Schwelle liegt bei {bpm / lthr * 100:.0f} % der LSHF; "
            f"üblich sind {low * 100:.0f} bis {high * 100:.0f} %."
        )
    return ""


def legacy_value(bpm: float | None, origin: str) -> FirstThreshold | None:
    """The profile's legacy run LT1, None when it holds none."""
    return None if not bpm else FirstThreshold(bpm, origin, None)


def _details(text: object) -> Mapping[str, Any]:
    try:
        details = json.loads(str(text or "{}")).get("derivation") or {}
    except TypeError, ValueError, AttributeError:
        return {}
    return details if isinstance(details, Mapping) else {}


def read_rows(db: Any) -> list[tuple[Sport, FirstThreshold]]:
    """Every active LT1 row of a known sport, oldest first."""
    found = []
    cursor = db.execute(
        _ROWS_SQL,
        (MetricKind.FIRST_THRESHOLD_HR.value, SourceKind.ATHLETE_ENTERED.value),
    )
    names = [column[0] for column in cursor.description]
    for raw in cursor.fetchall():
        row = raw if isinstance(raw, Mapping) else dict(zip(names, raw, strict=True))
        try:
            sport = Sport(str(row["sport"]))
            day = date.fromisoformat(str(row["observed_on"]))
        except ValueError:
            continue
        details = _details(row["details"])
        origin = str(details.get("origin") or "")
        if origin not in ORIGINS:
            origin = ORIGIN_MEASURED
        if details.get("state") == STATE_NONE:
            found.append((sport, FirstThreshold(None, "", day)))
        else:
            estimate = details.get("estimate")
            found.append(
                (
                    sport,
                    FirstThreshold(
                        float(row["value"]),
                        origin,
                        day,
                        estimate_pairs(estimate),
                    ),
                )
            )
    return found


def estimate_pairs(value: object) -> tuple[tuple[str, str], ...] | None:
    """An estimate's method and window as stored pairs; None without one."""
    if not isinstance(value, Mapping) or not value:
        return None
    return tuple(sorted((str(key), str(item)) for key, item in value.items()))


def shown_run(db: Any, today: date) -> dict[str, str] | None:
    """The profile's LT1 fields from the run row in effect ``today``, or None.

    A row dated after ``today`` (only after a time-zone move west) is not yet
    in effect; the next save retires it.
    """
    latest = DatedFirstThresholds(read_rows(db)).on(Sport.RUN, today)
    if latest is None:
        return None
    return {
        "first_threshold_hr": "" if latest.bpm is None else f"{round(latest.bpm)}",
        "first_threshold_origin": latest.origin,
    }


def _audit(sport: Sport, value: FirstThreshold) -> dict[str, Any]:
    day = value.valid_from or BEGINNING
    # Only an adopted estimate carries its method and window, so every other
    # value keeps its recorded hash (#4524).
    estimate = {} if value.estimate is None else {"estimate": dict(value.estimate)}
    return {
        "date": day.isoformat(),
        "sport": sport.value,
        "value": value.bpm,
        "origin": value.origin,
        **estimate,
    }


def entity_id(sport: Sport, day: date) -> str:
    return f"{sport.value}:{day.isoformat()}"


def _stored_on(db: Any, sport: Sport, day: date) -> dict[str, Any] | None:
    """The row of ``sport`` dated exactly ``day`` as change history records it."""
    for found_sport, value in read_rows(db):
        if found_sport is sport and value.valid_from == day:
            return _audit(sport, value)
    return None


def _store(db: Any, sport: Sport, value: FirstThreshold, now: str) -> None:
    day = value.valid_from or BEGINNING
    derivation: dict[str, Any] = (
        {"state": STATE_NONE} if value.bpm is None else {"origin": value.origin}
    )
    if value.bpm is not None and value.estimate is not None:
        derivation["estimate"] = dict(value.estimate)
    canonical_store.upsert_observation(
        db,
        Observation(
            kind=MetricKind.FIRST_THRESHOLD_HR,
            value=MetricValue(0.0 if value.bpm is None else value.bpm, "bpm"),
            observed_on=day,
            observed_at=None,
            provenance=local_provenance(),
            sport=sport,
        ),
        mapper_version=MAPPER_VERSION,
        now=now,
        derivation=derivation,
    )


def _retire(db: Any, sport: Sport, day: date, now: str) -> None:
    db.execute(
        "UPDATE observations SET state = 'retired', updated_at = ? WHERE metric = ? "
        "AND provider IS NULL AND source_kind = ? AND sport = ? AND observed_on = ? "
        "AND state = 'active'",
        (
            now,
            MetricKind.FIRST_THRESHOLD_HR.value,
            SourceKind.ATHLETE_ENTERED.value,
            sport.value,
            day.isoformat(),
        ),
    )


def sport_of(value: object) -> Sport:
    try:
        sport = Sport(str(value))
    except ValueError:
        sport = None
    if sport not in SPORTS:
        raise AppError(400, "Die erste Schwelle gibt es nur für Laufen und Rad.")
    return sport


class FirstThresholdStore:
    """Save the LT1 of a sport from today, read it per day, and undo an edit.

    ``legacy(db)`` reads the profile's own run LT1 (bpm, origin) without this
    store; ``zones_on(sport, day)`` gives that day's thresholds (``lthr`` and
    ``max_hr``) for the check of a write; ``on_change`` runs after a write, so
    the session bands of the days from it on follow.
    """

    def __init__(
        self,
        database_manager: Any,
        now: Callable[[], str],
        today: Callable[[], date],
        *,
        legacy: Callable[[Any], tuple[float | None, str]],
        zones_on: Callable[[Sport, date], Any] = lambda _sport, _day: None,
        on_change: Callable[[], None] = lambda: None,
    ) -> None:
        self._database_manager = database_manager
        self._now = now
        self._today = today
        self._legacy = legacy
        self._zones_on = zones_on
        self._on_change = on_change

    def dated(self, db: Any | None = None) -> DatedFirstThresholds:
        """Every sport's LT1 by day, read in ``db`` or a reader of its own."""
        if db is None:
            with self._database_manager.reader() as reader:
                return self.dated(reader)
        rows = read_rows(db)
        legacy = None
        # Before the copy, days before the first run row read the profile's value.
        if not any(
            sport is Sport.RUN and value.valid_from == BEGINNING
            for sport, value in rows
        ):
            legacy = legacy_value(*self._legacy(db))
        return DatedFirstThresholds(rows, legacy)

    def in_effect(self, db: Any | None = None) -> dict[str, dict[str, Any] | None]:
        """Today's LT1 per sport: ``bpm``, ``origin``, ``valid_from`` or None."""
        today = self._today()
        found = self.dated(db)
        return {sport.value: public_value(found.on(sport, today)) for sport in SPORTS}

    def save(self, sport: object, bpm: float | None, origin: str) -> dict[str, Any]:
        with self._database_manager.unit_of_work() as db:
            return self.save_in_transaction(db, sport, bpm, origin)

    def save_in_transaction(
        self,
        db: Any,
        sport: object,
        bpm: float | None,
        origin: str,
        *,
        checked: bool = True,
        estimate: tuple[tuple[str, str], ...] | None = None,
        notify: bool = True,
    ) -> dict[str, Any]:
        """Store ``bpm`` (None clears) with ``origin`` from today; returns the
        ``hint`` (empty, or why the value is unusual) and the ``change``.

        ``checked`` False skips the threshold check: an undo puts back a value
        that was valid once. Rows dated after today (only after a move west)
        are retired in the same change, so they never override this one.
        ``estimate`` names an adopted estimate's method and window; ``notify``
        False leaves ``on_change`` to a caller that runs it after its commit.
        """
        chosen = sport_of(sport)
        today = self._today()
        if bpm is not None:
            low, high = FIRST_THRESHOLD_BOUNDS
            if not low <= bpm <= high:
                raise AppError(
                    400,
                    f"Die erste Schwelle muss zwischen {low} und {high} bpm liegen.",
                )
            if origin not in ORIGINS:
                raise AppError(
                    400,
                    "Die Herkunft der ersten Schwelle muss gemessen oder geschätzt sein.",
                )
        hint = self._checked(chosen, bpm, today) if checked else ""
        for found_sport, later in read_rows(db):
            if found_sport is chosen and later.valid_from and later.valid_from > today:
                _retire(db, chosen, later.valid_from, self._now())
                change_history.record_change(
                    db,
                    ENTITY_TYPE,
                    entity_id(chosen, later.valid_from),
                    "delete",
                    _audit(chosen, later),
                    None,
                )
        value = FirstThreshold(
            bpm,
            origin if bpm is not None else "",
            today,
            None if bpm is None else estimate,
        )
        before = _stored_on(db, chosen, today)
        _store(db, chosen, value, self._now())
        change = change_history.record_change(
            db,
            ENTITY_TYPE,
            entity_id(chosen, today),
            "update" if before else "create",
            before,
            _audit(chosen, value),
        )
        if notify:
            self._on_change()
        return {"hint": hint, "change": change}

    def seed_in_transaction(self, db: Any, bpm: float, origin: str) -> None:
        """Store the profile's run LT1 as valid from the beginning, unchecked."""
        value = FirstThreshold(
            bpm, origin if origin in ORIGINS else ORIGIN_MEASURED, BEGINNING
        )
        before = _stored_on(db, Sport.RUN, BEGINNING)
        _store(db, Sport.RUN, value, self._now())
        change_history.record_change(
            db,
            ENTITY_TYPE,
            entity_id(Sport.RUN, BEGINNING),
            "update" if before else "create",
            before,
            _audit(Sport.RUN, value),
        )

    def _checked(self, sport: Sport, bpm: float | None, day: date) -> str:
        """Refuse an LT1 at or above the threshold or the maximum HR in effect;
        name an LT1 outside the usual share of the threshold HR."""
        if bpm is None:
            return ""
        zones = self._zones_on(sport, day)
        lthr = getattr(zones, "lthr", None)
        maximum = getattr(zones, "max_hr", None)
        if lthr and bpm >= lthr:
            raise AppError(
                400,
                f"Die erste Schwelle muss unter der LSHF ({lthr:.0f} bpm) liegen.",
            )
        if maximum and bpm >= maximum:
            raise AppError(
                400,
                "Die erste Schwelle muss unter der maximalen Herzfrequenz "
                f"({maximum:.0f} bpm) liegen.",
            )
        return share_hint(bpm, lthr)

    def check_threshold(
        self,
        db: Any,
        sport: Sport,
        lthr: float,
        start: date | None,
        end: date | None,
    ) -> None:
        """Refuse a threshold HR in effect from ``start`` (None: the beginning)
        to before ``end`` (None: open-ended) at or below any own LT1 of that
        sport in effect in that span."""
        if sport not in SPORTS:
            return
        values = self.dated(db).in_span(sport, start or BEGINNING, end)
        highest = max((value.bpm for value in values if value.bpm), default=None)
        if highest is not None and lthr <= highest:
            raise AppError(
                400,
                f"Die LSHF muss über der ersten Schwelle ({highest:.0f} bpm) liegen.",
            )

    # Change history's reader and restorer (``record_services``); the record
    # is "<sport>:<ISO day>".
    def current(
        self, db: Any, record: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        sport, day = _parse(record)
        value = _stored_on(db, sport, day)
        return value, change_history.audit_projection(ENTITY_TYPE, value)

    def restore_in_transaction(
        self,
        db: Any,
        record: str,
        current: dict[str, Any] | None,
        target: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Put the day back: the recorded LT1 or clear, or no row.

        ``target`` holds the changed fields only; the others keep their
        ``current`` value.
        """
        sport, day = _parse(record)
        _retire(db, sport, day, self._now())
        restored = None
        if target is not None:
            target = {**(current or {}), **target}
            bpm = target.get("value")
            value = FirstThreshold(
                None if bpm is None else float(bpm),
                str(target.get("origin") or ""),
                day,
                None if bpm is None else estimate_pairs(target.get("estimate")),
            )
            _store(db, sport, value, self._now())
            restored = _audit(sport, value)
        self._on_change()
        return restored


def public_value(value: FirstThreshold | None) -> dict[str, Any] | None:
    """An LT1 as the API and the Coach show it; ``valid_from`` null from the beginning."""
    if value is None:
        return None
    since = value.valid_from
    return {
        "bpm": None if value.bpm is None else round(value.bpm),
        "origin": value.origin,
        "valid_from": None if since in (None, BEGINNING) else since.isoformat(),
    }


def _parse(record: str) -> tuple[Sport, date]:
    name, _, day = str(record).partition(":")
    try:
        sport = Sport(name)
        if sport not in SPORTS:
            raise ValueError(name)
        return sport, date.fromisoformat(day)
    except ValueError as exc:
        raise AppError(400, "Unbekannte lokale Änderung.") from exc
