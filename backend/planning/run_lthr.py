"""The run threshold HR in effect on a date, for heart-rate caps.

Local zones first, then the dated Garmin watch zone set, then the other resolved
thresholds, as the resolved ``LoadThresholds`` of the run sport give it. Never
estimated: ``None`` when no threshold HR is known. Dependencies are explicit; the
owner reads the thresholds, this class only looks one date up; ``zones_resolver``
gives the whole run ``ZoneSettings`` of that date, for the Garmin run push, and
``resync`` names the pushed run units that resolve differently since (#2546).
With the dated LT1 (``first_thresholds``) it also gives a unit's effective
heart-rate cap on its date and the origin of a cap (#4523).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, timedelta
from typing import Any

from backend.activities.hr_cap import (
    ORIGIN_KEY,
    ORIGIN_LT1,
    ORIGIN_MANUAL,
    effective_cap,
    rule_cap,
    stored_cap,
    with_origin,
)
from backend.activities.zone_settings import ZoneSettings
from backend.athlete.first_threshold_store import DatedFirstThresholds
from backend.canonical.vocabulary import Sport
from backend.db import planning_store
from backend.errors import AppError
from backend.planning.load_checks import LoadThresholds
from backend.planning.push_state import (
    garmin_baselines,
    run_document,
    run_document_digest,
    run_sent_key,
)
from backend.planning.repository import parse_payload
from backend.planning.run_hr_cap import capped_focus
from backend.planning.running_week import unit_date as _unit_day
from backend.planning.sport import planned_sport_environment

# A unit's effective cap and the run threshold HR of its date.
ResolvedCap = tuple[dict[str, Any] | None, float | None]


def _created_day(row: Mapping[str, Any], today: date) -> date:
    """The day a stored unit was created, never after ``today``."""
    try:
        return min(date.fromisoformat(str(row["created_at"])[:10]), today)
    except ValueError:
        return today


class RunLthr:
    """Look the run threshold HR up for a unit's date or for a plain date."""

    def __init__(
        self,
        thresholds: Callable[[], LoadThresholds | None],
        today: Callable[[], date],
        key_values: Any,
        first_thresholds: Callable[[], DatedFirstThresholds | None] = lambda: None,
    ) -> None:
        self._thresholds = thresholds
        self._today = today
        self._key_values = key_values
        self._first_thresholds = first_thresholds

    def zones_resolver(self) -> Callable[[Mapping[str, Any]], ZoneSettings | None]:
        """One snapshot of the resolved thresholds as a zones lookup for a unit's date."""
        today = self._today()
        thresholds = self._thresholds()

        def zones_for(unit: Mapping[str, Any]) -> ZoneSettings | None:
            if thresholds is None or thresholds.unavailable:
                return None
            day = _unit_day(unit) or today
            environment = planned_sport_environment(unit)[1]
            return thresholds.for_sport(Sport.RUN, environment, day)

        return zones_for

    def resolver(self) -> Callable[[Mapping[str, Any]], float | None]:
        """One snapshot of the resolved thresholds as a lookup for a unit's date."""
        zones_for = self.zones_resolver()

        def lthr_for(unit: Mapping[str, Any]) -> float | None:
            zones = zones_for(unit)
            return None if zones is None else zones.lthr

        return lthr_for

    def day_resolver(self) -> Callable[[date | None], float | None]:
        """One snapshot of the resolved thresholds as a lookup for a plain date."""
        lthr_for = self.resolver()
        today = self._today()
        return lambda day: lthr_for({"date": (day or today).isoformat()})

    def on(self, day: date | None) -> float | None:
        """The run threshold HR on ``day`` (today when None)."""
        return self.day_resolver()(day)

    def zones_on(self, sport: Sport, day: date) -> ZoneSettings | None:
        """The thresholds of ``sport`` on ``day`` (the LT1 check, #4522)."""
        thresholds = self._thresholds()
        if thresholds is None or thresholds.unavailable:
            return None
        return thresholds.for_sport(sport, day=day)

    def run_resolver(
        self,
    ) -> Callable[[Mapping[str, Any]], tuple[ZoneSettings | None, dict | None]]:
        """One snapshot: a unit's run thresholds and its ``effective_cap`` on its date."""
        zones_for = self.zones_resolver()
        lt1_for = self._lt1_resolver()

        def resolve(unit: Mapping[str, Any]) -> tuple[ZoneSettings | None, dict | None]:
            zones = zones_for(unit)
            lthr = None if zones is None else zones.lthr
            return zones, effective_cap(unit, lthr, *lt1_for(unit))

        return resolve

    def cap_resolver(self) -> Callable[[Mapping[str, Any]], ResolvedCap]:
        """One snapshot: a unit's effective cap and the run threshold HR of its date."""
        resolve = self.run_resolver()

        def cap_for(unit: Mapping[str, Any]) -> ResolvedCap:
            zones, cap = resolve(unit)
            return cap, None if zones is None else zones.lthr

        return cap_for

    def origin_resolver(self) -> Callable[[Mapping[str, Any]], dict | None]:
        """One snapshot: a unit's stored cap with an origin (``with_origin``)."""
        lthr_for = self.resolver()
        lt1_for = self._lt1_resolver()
        return lambda unit: with_origin(unit, lthr_for(unit), *lt1_for(unit))

    def _lt1_resolver(
        self,
    ) -> Callable[[Mapping[str, Any]], tuple[float | None, bool]]:
        """The run LT1 (bpm, estimated) on a unit's date, from one snapshot."""
        found = self._first_thresholds()
        today = self._today()

        def lt1_for(unit: Mapping[str, Any]) -> tuple[float | None, bool]:
            if found is None:
                return None, False
            return found.cap_basis(_unit_day(unit) or today)

        return lt1_for

    def cap_origins(self, db: Any) -> list[tuple[str, dict[str, Any]]]:
        """The origin each active capped run unit dated from today gets once (#4523).

        ``lt1`` when its stored cap equals exactly the LT1 rule of its focus for
        the run LTHR and LT1 in effect on any day from the unit's creation to
        today, else ``manual``. A cap that has an origin keeps it.
        """
        today = self._today()
        lthr_for = self.resolver()
        lt1_for = self._lt1_resolver()
        rules: dict[tuple[Any, str, date], dict[str, Any]] = {}

        def rule_on(unit: Mapping[str, Any], focus: str, day: date) -> dict[str, Any]:
            key = (planned_sport_environment(unit)[1], focus, day)
            if key not in rules:
                on_day = {**unit, "date": day.isoformat()}
                rules[key] = rule_cap(focus, lthr_for(on_day), *lt1_for(on_day))
            return rules[key]

        marked = []
        for row in planning_store.active_units_from(db, today):
            unit = parse_payload(row["payload"]) or {}
            focus = capped_focus(unit)
            cap = None if focus is None else stored_cap(unit)
            if focus is None or cap is None or ORIGIN_KEY in cap:
                continue
            days = (today - _created_day(row, today)).days
            follows = any(
                cap == rule_on(unit, focus, today - timedelta(days=back))
                for back in range(days + 1)
            )
            origin = ORIGIN_LT1 if follows else ORIGIN_MANUAL
            marked.append((str(row["local_id"]), {**cap, ORIGIN_KEY: origin}))
        return marked

    def stale_runs(self, db: Any) -> set[str]:
        """``resync`` of the active units from today (the receipt of a threshold
        change counts the ones it makes stale, #4524)."""
        payloads = [
            {**(parse_payload(row["payload"]) or {}), "local_id": str(row["local_id"])}
            for row in planning_store.active_units_from(db, self._today())
        ]
        return self.resync(db, payloads)

    def resync(self, db: Any, payloads: list[dict[str, Any]]) -> set[str]:
        """Run units linked at Garmin whose steps resolve differently than when pushed.

        A unit pushed before the digest was recorded, or whose document cannot be
        built now (the push reports that), is never flagged.
        """
        linked = garmin_baselines(db)
        resolve = self.run_resolver()
        moved: set[str] = set()
        for payload in payloads:
            local_id = str(payload.get("local_id") or "")
            if (
                local_id not in linked
                or planned_sport_environment(payload)[0] is not Sport.RUN
            ):
                continue
            sent = self._key_values.get(db, run_sent_key(local_id))
            if not sent:
                continue
            try:
                document = run_document(payload, *resolve(payload))
            except AppError, ValueError:
                continue
            if run_document_digest(document) != sent:
                moved.add(local_id)
        return moved
