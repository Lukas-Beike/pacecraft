"""One threshold change per sport from today, its receipt and its undo (#4524).

Worked values: a run LT2 of 170 bpm moving to 174 bpm scales a bpm limit by
174/170 (145 bpm becomes 148.4, so 148); an own percent set with a 190 bpm
maximum gets the top percent 190/174 = 109.1 %; an LT1 of 151 bpm is 88.8 % of
170 (easy cap 151 bpm) and 86.7 % of 174 (still 151 bpm).
"""

from __future__ import annotations

import json
import threading
import unittest
from datetime import date
from typing import Any
from unittest.mock import Mock

from canonical_domain_support import provenance, zone_configuration
from support import dispatch_route

from backend import change_history
from backend.activities.hr_cap import rule_cap_bpm
from backend.activities.zone_settings import (
    HR_ZONE_LIMITS,
    PACE_ZONE_LIMITS,
    POWER_ZONE_LIMITS,
    ZoneSettings,
    effective_zone_configuration,
)
from backend.athlete.first_threshold_store import (
    DatedFirstThresholds,
    FirstThreshold,
    FirstThresholdStore,
)
from backend.athlete.profile import ProfileService
from backend.athlete.threshold_change import (
    ThresholdChange,
    lt1_hint,
    scaled_limits,
    threshold_span,
)
from backend.athlete.zones import ZoneConfigurationService
from backend.canonical.first_threshold import ORIGIN_ESTIMATED, ORIGIN_MEASURED
from backend.canonical.vocabulary import (
    Environment,
    ProviderId,
    Sport,
    ZoneConfigurationMetric,
    ZonePercentBasis,
)
from backend.db import canonical_domain_store
from backend.db.manager import DatabaseManager
from backend.db.repositories import KeyValueRepository, ProfileRepository
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.http_api.athlete_put import THRESHOLD_ZONES_PATH, AthletePutRoutes
from backend.sync.canonical_table_reader import CanonicalTableReader
from tests.test_first_threshold_estimate import open_database

TODAY = date(2026, 11, 9)
STAMP = "2026-11-09T08:00:00+00:00"
HR = ZoneConfigurationMetric.HEART_RATE
GARMIN_LIMITS = (130.0, 145.0, 155.0, 166.0, 186.0)


def open_change(case: Any) -> None:
    """Give ``case`` a database, the zone owner, the LT1 store and the use case.

    The resolved thresholds are the local or provider zones in effect, else
    ``case.lthr`` and ``case.max_hr``; ``case.stale`` lists the stale runs
    each call returns, ``case.consent`` the consented export fields.
    """
    open_database(case)
    case.kv = KeyValueRepository(lambda: STAMP)
    case.lthr, case.max_hr = {Sport.RUN: 170.0, Sport.RIDE: 160.0}, 186.0
    case.stale, case.consent = [], frozenset()
    case.zone_changes, case.lt1_changes = [], []
    case.zones = ZoneConfigurationService(
        case.manager,
        CanonicalTableReader(),
        lambda: STAMP,
        today=lambda: TODAY,
        effective_zone=effective_zone_configuration,
        on_change=lambda: case.zone_changes.append(1),
        default_limits={
            "power": POWER_ZONE_LIMITS,
            "heart_rate": HR_ZONE_LIMITS,
            "pace": PACE_ZONE_LIMITS,
        },
        first_threshold_check=lambda *args: case.lt1_store.check_threshold(*args),
        export_fields=lambda _db: case.consent,
    )
    case.lt1_store = FirstThresholdStore(
        case.manager,
        lambda: STAMP,
        lambda: TODAY,
        legacy=lambda _db: (None, ""),
        zones_on=lambda sport, day: resolved(case, sport, day),
        on_change=lambda: case.lt1_changes.append(1),
    )

    def stale_runs(_db: Any) -> set[str]:
        return set(case.stale.pop(0)) if case.stale else set()

    case.change = ThresholdChange(
        case.manager,
        case.kv,
        zones=lambda: case.zones,
        first_thresholds=lambda: case.lt1_store,
        thresholds_on=lambda sport, day: resolved(case, sport, day),
        today=lambda: TODAY,
        easy_cap_bpm=lambda lthr, lt1, estimated: rule_cap_bpm(
            "easy", lthr, lt1, estimated
        ),
        stale_runs=stale_runs,
        export_fields=lambda _db: case.consent,
        on_change=lambda: case.zone_changes.append(1),
    )


def resolved(case: Any, sport: Sport, day: date) -> ZoneSettings:
    with case.manager.reader() as db:
        configurations = CanonicalTableReader().zone_configurations(db)
    found = effective_zone_configuration(configurations, HR, sport, day=day)
    pace = effective_zone_configuration(
        configurations, ZoneConfigurationMetric.PACE, sport, day=day
    )
    power = effective_zone_configuration(
        configurations, ZoneConfigurationMetric.POWER, sport, day=day
    )
    return ZoneSettings(
        lthr=found.threshold if found and found.threshold else case.lthr[sport],
        max_hr=case.max_hr,
        # 4 m/s is 250 s per km.
        threshold_pace=pace.threshold if pace and pace.threshold else 4.0,
        ftp=power.threshold if power and power.threshold else 250.0,
    )


def run(case: Any, thresholds: Any, **kwargs: Any) -> dict[str, Any]:
    with case.manager.unit_of_work() as db:
        return case.change.change(db, thresholds, **kwargs)


def adopt(case: Any, payload: Any) -> dict[str, Any]:
    with case.manager.unit_of_work() as db:
        return case.change.adopt_zones(db, payload)


def provider_zones(case: Any, *configurations: Any) -> None:
    with case.manager.unit_of_work() as db:
        canonical_domain_store.replace_zone_configurations(
            db,
            provider=ProviderId.GARMIN,
            source_record_id="zones-1",
            configurations=configurations,
            mapper_version=1,
            now=STAMP,
        )


def garmin_hr(**overrides: Any) -> Any:
    values: dict[str, Any] = {
        "sport": None,
        "threshold": 170.0,
        "maximum": 186.0,
        "resting": None,
        "limits": GARMIN_LIMITS,
        "provenance": provenance("zones-1", provider=ProviderId.GARMIN),
    }
    return zone_configuration(**{**values, **overrides})


def local_hr(case: Any, **payload: Any) -> None:
    case.zones.save(
        {
            "sport": "run",
            "metric": "heart_rate",
            "threshold": 170,
            "from_beginning": True,
            **payload,
        }
    )


def local(case: Any, environment: Environment | None = None) -> Any:
    with case.manager.reader() as db:
        return case.zones.effective_on(
            db, HR, Sport.RUN, indoor=environment is Environment.INDOOR
        )


def history_types(case: Any) -> list[str]:
    with case.manager.reader() as db:
        return [
            row["entity_type"]
            for row in db.execute(
                "SELECT entity_type FROM change_history WHERE action != 'undo' "
                "ORDER BY rowid"
            )
        ]


def undo_service(case: Any) -> HistoryUndoService:
    history = ChangeHistoryService(
        case.manager,
        ProfileRepository(case.kv),
        zone_service=case.zones,
        record_services={"first_threshold": case.lt1_store},
    )
    return HistoryUndoService(
        case.manager,
        history,
        Mock(),
        Mock(),
        Mock(),
        Mock(),
        Mock(),
        Mock(),
        zone_service=case.zones,
        profile_mutation_coordinator=threading.RLock(),
        record_services={"first_threshold": case.lt1_store},
    )


class ThresholdChangeTests(unittest.TestCase):
    manager: DatabaseManager
    kv: KeyValueRepository
    zones: ZoneConfigurationService
    lt1_store: FirstThresholdStore
    change: ThresholdChange
    stale: list[set[str]]
    consent: frozenset[str]
    zone_changes: list[int]
    lt1_changes: list[int]

    def setUp(self) -> None:
        open_change(self)

    def test_own_percent_zones_follow_and_the_receipt_reads_as_approved(self) -> None:
        local_hr(self, maximum=190, percent_limits=[80, 90, 100, 105, 111.7])
        self.lt1_store.save(Sport.RUN, 151.0, ORIGIN_MEASURED)
        self.stale = [{"a"}, {"a", "b", "c", "d"}]
        self.consent = frozenset({"threshold_hr"})
        self.zone_changes.clear()
        receipt = run(self, {"run": {"lt2_hr": 174}})
        self.assertEqual(
            "LT2 174 bpm · HF-Zonen angepasst · Deckel bleibt 151 bpm · "
            "3 übertragene Einheiten veraltet · wird an Intervals.icu übertragen",
            receipt["text"],
        )
        found = local(self)
        self.assertEqual(
            (174.0, 190.0, (80.0, 90.0, 100.0, 105.0, 109.1), TODAY),
            (found.threshold, found.maximum, found.percent_limits, found.valid_from),
        )
        # 151 of 174 bpm is 87 %, inside 75-95 %, but LT2 moved 4 bpm.
        self.assertEqual(
            ["LT1 bleibt 151 bpm, jetzt 87 % der LT2 – prüfen?"], receipt["hints"]
        )
        self.assertEqual([], receipt["previews"])
        self.assertEqual(
            ["zone_configuration"], [c["entity_type"] for c in receipt["changes"]]
        )
        # One follow-up after the commit, never one per write.
        self.assertEqual([1], self.zone_changes)

    def test_each_heart_rate_zone_kind_moves_or_stays_by_its_rule(self) -> None:
        cases: tuple[tuple[str, Any, dict[str, Any], list[str]], ...] = (
            # An own percent set without a maximum keeps its stored top.
            (
                "percent, no maximum",
                lambda: local_hr(self, percent_limits=[80, 90, 100, 105, 999]),
                {"percent_limits": (80.0, 90.0, 100.0, 105.0, 999.0), "maximum": None},
                [],
            ),
            # No zones: the standard percent zones, with the open top zone.
            (
                "none",
                lambda: None,
                {"percent_limits": (*HR_ZONE_LIMITS, 999.0), "limits": None},
                [],
            ),
            # Garmin's bpm limits stay; the preview scales them by 174/170.
            (
                "garmin bpm",
                lambda: provider_zones(self, garmin_hr()),
                {"limits": GARMIN_LIMITS, "garmin_limits": True, "maximum": None},
                [
                    (
                        "HF-Zonen bleiben: Z1 ≤ 130 → 133, Z2 ≤ 145 → 148, "
                        "Z3 ≤ 155 → 159, Z4 ≤ 166 → 170"
                    )
                ],
            ),
            # 184 bpm scaled is 188, above the 186 bpm top: no preview.
            (
                "not ascending",
                lambda: provider_zones(
                    self, garmin_hr(limits=(130.0, 145.0, 155.0, 184.0, 186.0))
                ),
                {"limits": (130.0, 145.0, 155.0, 184.0, 186.0)},
                [],
            ),
            # A provider's percent of its 190 bpm maximum is frozen to bpm
            # through that maximum (66 % is 125.4, so 125), never read as
            # percent of the threshold; the open top ends at the 186 bpm max HR.
            (
                "provider percent of maximum",
                lambda: provider_zones(
                    self,
                    garmin_hr(
                        sport=Sport.RUN,
                        maximum=190.0,
                        limits=None,
                        percent_limits=(66.0, 76.0, 84.0, 90.0, 100.0),
                        percent_basis=ZonePercentBasis.MAXIMUM,
                    ),
                ),
                {"limits": (125.0, 144.0, 160.0, 171.0, 186.0), "garmin_limits": False},
                [
                    (
                        "HF-Zonen bleiben: Z1 ≤ 125 → 128, Z2 ≤ 144 → 147, "
                        "Z3 ≤ 160 → 164, Z4 ≤ 171 → 175"
                    )
                ],
            ),
        )
        for name, arrange, expected, previews in cases:
            with self.subTest(name):
                open_change(self)
                arrange()
                receipt = run(self, {"run": {"lt2_hr": 174}})
                found = local(self)
                self.assertEqual(174.0, found.threshold)
                for field, value in expected.items():
                    self.assertEqual(value, getattr(found, field), field)
                self.assertEqual(previews, [p["text"] for p in receipt["previews"]])
                rescaled = "percent_limits" in expected
                self.assertEqual(rescaled, "HF-Zonen angepasst" in receipt["text"])

    def test_without_a_maximum_the_top_bound_is_not_scaled(self) -> None:
        # 170 to 160 bpm: 130 becomes 122.4, so 122; the 186 bpm top stays.
        self.assertEqual(
            [122.0, 136.0, 146.0, 156.0, 186.0],
            scaled_limits(GARMIN_LIMITS, 170.0, 160.0, None),
        )
        self.assertIsNone(scaled_limits(GARMIN_LIMITS, None, 160.0, None))

    def test_taking_the_preview_over_joins_one_undo_with_the_threshold(self) -> None:
        provider_zones(self, garmin_hr())
        receipt = run(self, {"run": {"lt2_hr": 174}})
        (preview,) = receipt["previews"]
        payload = {
            "sport": "run",
            "environment": None,
            "expected_after_hash": preview["expected_after_hash"],
            "changes": receipt["changes"],
        }
        with self.assertRaises(AppError) as stale:
            adopt(self, {**payload, "expected_after_hash": "0" * 64})
        self.assertEqual(409, stale.exception.status)
        # The client names no limits: the server computes them again.
        taken = adopt(self, {**payload, "limits": [1, 2, 3]})
        self.assertEqual("HF-Zonen angepasst", taken["text"])
        self.assertEqual((133.0, 148.0, 159.0, 170.0, 186.0), local(self).limits)
        self.assertEqual(len(receipt["changes"]) + 1, len(taken["changes"]))
        with self.assertRaises(AppError) as again:
            adopt(self, payload)
        self.assertEqual(409, again.exception.status)
        undone = undo_service(self).apply_batch({"changes": taken["changes"]})
        self.assertEqual(2, undone["count"])
        # Garmin's zones and LT2 are in effect again.
        found = local(self)
        self.assertEqual(
            (ProviderId.GARMIN, 170.0), (found.provenance.provider, found.threshold)
        )

    def test_an_own_indoor_set_moves_along_by_the_same_rule(self) -> None:
        # Percent: 168 bpm indoor keeps its relation, 168 * 174 / 170 = 172.
        local_hr(self, percent_limits=[80, 90, 100, 105, 999])
        local_hr(
            self,
            environment="indoor",
            threshold=168,
            percent_limits=[80, 90, 100, 105, 999],
        )
        receipt = run(self, {"run": {"lt2_hr": 174}})
        self.assertIn("HF-Zonen (auch Indoor) angepasst", receipt["text"])
        self.assertEqual(172.0, local(self, Environment.INDOOR).threshold)

    def test_an_own_indoor_bpm_set_gets_a_preview_and_one_undo(self) -> None:
        local_hr(self, percent_limits=[80, 90, 100, 105, 999])
        local_hr(
            self,
            environment="indoor",
            threshold=168,
            maximum=186,
            limits=[128, 143, 153, 164, 184],
        )
        receipt = run(self, {"run": {"lt2_hr": 174}})
        self.assertIn("HF-Zonen angepasst", receipt["text"])
        (preview,) = receipt["previews"]
        # 172 of 168 bpm; the top bound becomes the own 186 bpm maximum.
        self.assertEqual(
            "Indoor-HF-Zonen bleiben: Z1 ≤ 128 → 131, Z2 ≤ 143 → 146, "
            "Z3 ≤ 153 → 157, Z4 ≤ 164 → 168, Z5 ≤ 184 → 186",
            preview["text"],
        )
        taken = adopt(
            self,
            {
                "sport": "run",
                "environment": "indoor",
                "expected_after_hash": preview["expected_after_hash"],
                "changes": receipt["changes"],
            },
        )
        self.assertEqual("Indoor-HF-Zonen angepasst", taken["text"])
        self.assertEqual(
            (131.0, 146.0, 157.0, 168.0, 186.0), local(self, Environment.INDOOR).limits
        )
        undo_service(self).apply_batch({"changes": taken["changes"]})
        self.assertEqual(
            (170.0, 168.0),
            (local(self).threshold, local(self, Environment.INDOOR).threshold),
        )
        self.assertEqual(
            (128.0, 143.0, 153.0, 164.0, 184.0), local(self, Environment.INDOOR).limits
        )

    def test_the_indoor_threshold_is_checked_against_the_lt1(self) -> None:
        # 163 * 165 / 170 = 158 bpm indoor, at or below the LT1 of 160 bpm.
        local_hr(self, percent_limits=[80, 90, 100, 105, 999])
        local_hr(
            self,
            environment="indoor",
            threshold=163,
            percent_limits=[80, 90, 100, 105, 999],
        )
        self.lt1_store.save(Sport.RUN, 155.0, ORIGIN_MEASURED)
        with self.assertRaises(AppError) as raised:
            run(self, {"run": {"lt1_hr": 160, "lt2_hr": 165}})
        self.assertEqual(
            "Die LSHF muss über der ersten Schwelle (160 bpm) liegen.",
            str(raised.exception),
        )
        # Nothing of the change stayed.
        self.assertEqual(
            (170.0, 163.0),
            (local(self).threshold, local(self, Environment.INDOOR).threshold),
        )
        self.assertEqual(155.0, self.lt1_store.dated().bpm_on(Sport.RUN, TODAY))
        # LT2 first (172 >= 170): the indoor 163 * 176 / 170 = 169 bpm would lie
        # under the new LT1 of 172 bpm, so the final pair is refused up front.
        with self.assertRaises(AppError) as raised:
            run(self, {"run": {"lt1_hr": 172, "lt2_hr": 176}})
        self.assertEqual(
            "Die LSHF muss über der ersten Schwelle (172 bpm) liegen.",
            str(raised.exception),
        )
        self.assertEqual(
            (170.0, 163.0, 155.0),
            (
                local(self).threshold,
                local(self, Environment.INDOOR).threshold,
                self.lt1_store.dated().bpm_on(Sport.RUN, TODAY),
            ),
        )

    def test_a_combined_save_hints_from_the_final_pair(self) -> None:
        # LT1 135 of the old 170 bpm is 79 %, but of the new 140 bpm 96 %.
        receipt = run(self, {"run": {"lt1_hr": 135, "lt2_hr": 140}})
        self.assertEqual(
            ["Die erste Schwelle liegt bei 96 % der LSHF; üblich sind 75 bis 95 %."],
            receipt["hints"],
        )

    def test_lt1_and_lt2_together_are_written_in_the_order_that_passes(self) -> None:
        local_hr(self, maximum=190, percent_limits=[80, 90, 100, 105, 111.7])
        for name, values, order in (
            # 140 < 170: LT1 first.
            ("lower", {"lt1_hr": 140, "lt2_hr": 160}, ["first_threshold", "zone_configuration"]),
            # 172 >= the 160 now in effect: LT2 first.
            ("higher", {"lt1_hr": 172, "lt2_hr": 180}, ["zone_configuration", "first_threshold"]),
        ):  # fmt: skip
            with self.subTest(name):
                before = len(history_types(self))
                receipt = run(self, {"run": values})
                self.assertEqual(order, history_types(self)[before:])
                self.assertTrue(
                    receipt["text"].startswith(f"LT1 {values['lt1_hr']} bpm · LT2")
                )
        with self.assertRaises(AppError) as raised:
            run(self, {"run": {"lt1_hr": 175, "lt2_hr": 174}})
        self.assertEqual(
            "Die erste Schwelle muss unter der LSHF (174 bpm) liegen.",
            str(raised.exception),
        )
        for values in ({"lt1_hr": 150, "lt2_hr": 190}, {"lt2_hr": 188}):
            # An LT2-only save above the 186 bpm maximum is refused too.
            with self.subTest(values), self.assertRaises(AppError) as raised:
                run(self, {"run": values})
            self.assertEqual(
                "Die LSHF muss unter der maximalen Herzfrequenz (186 bpm) liegen.",
                str(raised.exception),
            )
        self.assertEqual(180.0, local(self).threshold)

    def test_the_cap_line_names_a_moved_cap(self) -> None:
        # LT1 151 of 170 bpm caps at 151 bpm; LT1 140 caps at 140 bpm.
        self.lt1_store.save(Sport.RUN, 151.0, ORIGIN_MEASURED)
        receipt = run(self, {"run": {"lt1_hr": 140}})
        self.assertEqual("LT1 140 bpm · Deckel 151 → 140 bpm", receipt["text"])
        # A ride has no cap line, and only an LT1 of its own asks to be checked.
        receipt = run(self, {"ride": {"lt2_hr": 170}})
        self.assertEqual(
            ("LT2 170 bpm · HF-Zonen angepasst", []),
            (receipt["text"], receipt["hints"]),
        )

    def test_the_lt1_hint_follows_its_share_and_the_lt2_move(self) -> None:
        for lt1, old, new, hinted in (
            (151.0, 170.0, 172.0, False),  # 88 %, moved 2 bpm
            (151.0, 170.0, 173.0, True),  # moved 3 bpm
            (125.0, 170.0, 171.0, True),  # 73 %
            (165.0, 172.0, 173.0, False),  # 95.4 % shows as 95: inside
            (166.0, 172.0, 173.0, True),  # 96 %
            (None, 170.0, 180.0, False),  # no LT1 of its own
        ):
            with self.subTest(lt1=lt1, new=new):
                self.assertEqual(hinted, bool(lt1_hint(lt1, old, new)))
        self.assertEqual(
            "LT1 bleibt 125 bpm, jetzt 73 % der LT2 – prüfen?",
            lt1_hint(125.0, 170.0, 171.0),
        )

    def test_the_span_names_each_value_on_both_days(self) -> None:
        output_zone = {
            "maximum": None,
            "resting": None,
            "limits": None,
            "percent_limits": (75.0, 90.0, 100.0, 105.0, 120.0),
            "percent_basis": ZonePercentBasis.THRESHOLD,
        }
        # #4674: the run LT1 rose from 142 to 145 bpm on 2026-11-10, the run
        # LT2 from 168 to 172 bpm and 4:20 to 4:16 /km (1000 / 3.906 m/s =
        # 256 s/km), the FTP stayed 250 W; the ride has no LT1 of its own.
        lt1 = DatedFirstThresholds(
            [
                (Sport.RUN, FirstThreshold(142.0, ORIGIN_MEASURED, date(2026, 10, 1))),
                (Sport.RUN, FirstThreshold(145.0, ORIGIN_MEASURED, date(2026, 11, 10))),
            ]
        )
        start, end = date(2026, 11, 2), date(2026, 11, 29)
        zones = {
            (Sport.RUN, start): ZoneSettings(lthr=168, threshold_pace=1000 / 260),
            (Sport.RUN, end): ZoneSettings(lthr=172, threshold_pace=3.906),
            (Sport.RIDE, start): ZoneSettings(ftp=250, lthr=165),
            (Sport.RIDE, end): ZoneSettings(ftp=250, lthr=165),
        }
        # The run's HR set from 2026-11-10 and pace set from 2026-11-20 lie in
        # the block; one on its first day or before it does not, and a ride HR
        # set from 2026-11-15 that kept 165 bpm names no change (Gitar, #4709).
        configurations = [
            zone_configuration(
                sport=Sport.RIDE, valid_from=date(2026, 11, 15), threshold=165.0
            ),
            zone_configuration(valid_from=date(2026, 11, 10)),
            zone_configuration(
                metric=ZoneConfigurationMetric.PACE,
                valid_from=date(2026, 11, 20),
                **output_zone,
                threshold=3.906,
            ),
            zone_configuration(valid_from=start),
            zone_configuration(
                sport=Sport.RIDE,
                metric=ZoneConfigurationMetric.POWER,
                valid_from=date(2026, 10, 1),
                **output_zone,
                threshold=250.0,
            ),
        ]
        span = threshold_span(
            lt1, lambda sport, day: zones[(sport, day)], start, end, configurations
        )
        self.assertEqual(
            {
                "run": {
                    "lt1_hr": {"start": 142, "end": 145, "changed_on": "2026-11-10"},
                    "lt2_hr": {"start": 168, "end": 172, "changed_on": "2026-11-10"},
                    "lt2_pace": {"start": 260, "end": 256, "changed_on": "2026-11-20"},
                },
                "ride": {
                    "lt1_hr": {"start": None, "end": None, "changed_on": None},
                    "lt2_hr": {"start": 165, "end": 165, "changed_on": None},
                    "ftp": {"start": 250, "end": 250, "changed_on": None},
                },
            },
            span,
        )
        # Without resolved thresholds the values are unknown.
        empty = threshold_span(DatedFirstThresholds(), lambda *_: None, start, end)
        self.assertEqual(
            {"start": None, "end": None, "changed_on": None},
            empty["run"]["lt2_pace"],
        )

    def test_the_export_note_needs_a_consented_changed_field(self) -> None:
        for consent, values, noted in (
            (frozenset(), {"lt2_hr": 174}, False),
            (frozenset({"threshold_pace"}), {"lt2_hr": 175}, False),
            (frozenset({"threshold_pace"}), {"lt2_pace": 240}, True),
            (frozenset({"threshold_hr", "threshold_pace"}), {"lt1_hr": 150}, False),
        ):
            with self.subTest(consent=sorted(consent), values=values):
                self.consent = consent
                receipt = run(self, {"run": values})
                self.assertEqual(noted, "Intervals.icu" in receipt["text"])
        # 240 s per km is 4:00 /km, stored as 1000/240 m/s.
        with self.manager.reader() as db:
            pace: Any = self.zones.effective_on(
                db, ZoneConfigurationMetric.PACE, Sport.RUN, indoor=False
            )
        self.assertAlmostEqual(1000 / 240, pace.threshold, places=3)
        self.assertEqual((*PACE_ZONE_LIMITS, 999.0), pace.percent_limits)

    def test_only_runs_count_stale_units_and_never_zero(self) -> None:
        self.stale = [{"a"}, {"a"}]
        self.assertNotIn("veraltet", run(self, {"run": {"lt2_hr": 174}})["text"])
        self.stale = [{"a"}, {"a", "b"}]
        self.assertNotIn("veraltet", run(self, {"ride": {"ftp": 260}})["text"])
        self.assertIn(
            "1 übertragene Einheit veraltet",
            run(self, {"run": {"lt2_hr": 176}})["text"],
        )

    def test_a_coach_or_mcp_turn_keeps_the_refs_of_the_change(self) -> None:
        with change_history.collect_changes("coach") as outer:
            receipt = run(self, {"run": {"lt1_hr": 150, "lt2_hr": 174}})
        self.assertEqual(
            [change["id"] for change in receipt["changes"]],
            [change["id"] for change in outer],
        )
        self.assertEqual(2, len(outer))

    def test_an_lt1_write_runs_no_follow_up_inside_the_transaction(self) -> None:
        self.lt1_changes.clear()
        self.zone_changes.clear()
        run(self, {"run": {"lt1_hr": 150, "lt2_hr": 174, "lt2_pace": 245}})
        self.assertEqual(([], [1]), (self.lt1_changes, self.zone_changes))
        # An unchanged value writes nothing and asks for nothing.
        receipt = run(self, {"run": {"lt2_hr": 174}})
        self.assertEqual(
            ([], "", [1]), (receipt["changes"], receipt["text"], self.zone_changes)
        )

    def test_an_estimate_names_its_method_apart_from_the_recorded_hash(self) -> None:
        # A value entered by hand carries no estimate key, so the hashes of
        # values recorded before #4524 stay as they were.
        manual = run(self, {"run": {"lt1_hr": 145, "lt2_hr": 172}})
        with self.manager.reader() as db:
            rows = db.execute("SELECT id, diff FROM change_history").fetchall()
        fields = {row["id"]: set(json.loads(row["diff"])["fields"]) for row in rows}
        for change in manual["changes"]:
            self.assertFalse({"estimate", "threshold_estimate"} & fields[change["id"]])
        estimate = {"method": "dfa_alpha1", "from": "2026-10-12", "to": "2026-11-08"}
        receipt = run(
            self,
            {"run": {"lt1_hr": 150, "lt2_hr": 174}},
            lt1_origin=ORIGIN_ESTIMATED,
            threshold_origin="dfa_alpha1",
            estimate=estimate,
        )
        found = local(self)
        self.assertEqual(
            ("dfa_alpha1", estimate),
            (found.threshold_origin, dict(found.threshold_estimate)),
        )
        dated: Any = self.lt1_store.dated().on(Sport.RUN, TODAY)
        self.assertEqual(estimate, dict(dated.estimate))
        # The undo puts the values entered by hand back, without the estimate.
        undo_service(self).apply_batch({"changes": receipt["changes"]})
        dated = self.lt1_store.dated().on(Sport.RUN, TODAY)
        found = local(self)
        self.assertEqual(
            (145.0, ORIGIN_MEASURED, None), (dated.bpm, dated.origin, dated.estimate)
        )
        self.assertEqual(
            (172.0, None, None),
            (found.threshold, found.threshold_origin, found.threshold_estimate),
        )

    def test_requests_name_known_sports_fields_and_plausible_values(self) -> None:
        for thresholds, message in (
            ({"swim": {"lt2_hr": 150}}, "Schwellen gibt es nur für Laufen und Rad."),
            ({"run": {"ftp": 250}}, "Unbekannter Schwellenwert: ftp."),
            ({"run": {"lt2_hr": "174"}}, "Ungültiger Schwellenwert: lt2_hr."),
            ({"run": {"lt2_hr": 240}}, "Die LT2-Herzfrequenz muss zwischen 80 und 230 bpm liegen."),
            ({"run": {"lt2_pace": 100}}, "Die LT2-Pace muss zwischen 2:30 und 15:00 min/km liegen."),
            ({"ride": {"ftp": 2000}}, "Die FTP muss zwischen 50 und 1000 W liegen."),
        ):  # fmt: skip
            with self.subTest(message), self.assertRaises(AppError) as raised:
                run(self, thresholds)
            self.assertEqual(
                (400, message), (raised.exception.status, str(raised.exception))
            )

    def test_an_undo_reaches_intervals_only_for_a_consented_zone_field(self) -> None:
        receipt = run(self, {"run": {"lt1_hr": 150, "lt2_hr": 174}})
        zone, lt1 = sorted(
            receipt["changes"], key=lambda c: c["entity_type"] != "zone_configuration"
        )
        self.consent = frozenset({"threshold_hr"})
        service = undo_service(self)
        with self.manager.unit_of_work() as db:
            undone = service.apply_many(db, [lt1, zone])
        self.assertEqual(
            {"zone_configuration": False, "first_threshold": True},
            {item["entity_type"]: item["remote_untouched"] for item in undone},
        )
        receipt = run(self, {"run": {"lt2_hr": 176}})
        self.assertFalse(
            service.apply_batch({"changes": receipt["changes"]})["remote_untouched"]
        )
        self.consent = frozenset({"ftp"})
        receipt = run(self, {"run": {"lt2_hr": 176}})
        self.assertTrue(
            service.apply_batch({"changes": receipt["changes"]})["remote_untouched"]
        )

    def test_the_profile_and_its_thresholds_save_in_one_transaction(self) -> None:
        profile = ProfileService(
            self.manager,
            ProfileRepository(self.kv),
            self.kv,
            on_location_changed=lambda *args, **kwargs: None,
            mutation_coordinator=threading.RLock(),
            first_thresholds=lambda: self.lt1_store,
            threshold_change=lambda: self.change,
        )
        routes = AthletePutRoutes(
            lambda: profile, lambda: self.manager, threshold_change=lambda: self.change
        )

        def put(payload: Any, path: str = "/api/profile", method: str = "PUT") -> Any:
            handler = Mock()
            handler.read_json.return_value = payload
            self.assertTrue(dispatch_route(routes, handler, path, method=method))
            return handler.send_json.call_args.args

        self.lt1_store.save(Sport.RUN, 150.0, ORIGIN_MEASURED)
        # LT2 145 bpm lies under the LT1: refused, and the name with it.
        with self.assertRaises(AppError):
            put({"name": "Ada", "thresholds": {"run": {"lt2_hr": 145}}})
        self.assertEqual("", profile.get()["name"])
        provider_zones(self, garmin_hr())
        status, sent = put({"name": "Ada", "thresholds": {"run": {"lt2_hr": 174}}})
        self.assertEqual(200, status)
        receipt = sent.pop("threshold_receipt")
        self.assertTrue(all(isinstance(value, str) for value in sent.values()))
        self.assertEqual("Ada", sent["name"])
        # The receipt's batch holds the thresholds only, not the profile's change.
        self.assertEqual(
            ["zone_configuration"], [c["entity_type"] for c in receipt["changes"]]
        )
        (preview,) = receipt["previews"]
        status, taken = put(
            {**preview, "changes": receipt["changes"]}, THRESHOLD_ZONES_PATH, "POST"
        )
        self.assertEqual((200, 2), (status, len(taken["changes"])))
        self.assertEqual("Ada", profile.get()["name"])
