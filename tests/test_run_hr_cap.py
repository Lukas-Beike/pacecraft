"""Heart-rate caps of recovery, easy, endurance and long run units (#1851, #4292).

The plan stores percentages only; bpm is resolved from the lactate threshold HR in
effect on the unit's date. Cap values come from the constants table in
``backend/activities/hr_cap.py``; only worked examples of the percent-to-bpm
arithmetic use literals of their own.
"""

from __future__ import annotations

import unittest
from collections.abc import Sequence
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from canonical_domain_support import local_zone_configuration

from backend.activities.hr_cap import (
    EXPORT_FLOOR_BELOW_CAP_PCT,
    EXPORT_FLOOR_PERCENT,
    HR_CAP_PERCENT,
    LOW_PERCENT_KEY,
    ORIGIN_KEY,
    ORIGIN_LT1,
    ORIGIN_MANUAL,
    PERCENT_KEY,
    RECOVERY_BELOW_EASY_PCT,
    SOURCE_DEFAULT,
    SOURCE_ESTIMATED,
    SOURCE_KEY,
    SOURCE_MEASURED,
    cap_label,
    cap_percents,
    cap_table_text,
    effective_cap,
    effective_caps,
    export_floor_percent,
    hr_cap,
    normalize_hr_cap,
    percent_text,
    resolve_bpm,
    resolved_range,
    stored_cap,
    with_origin,
    without_origin,
)
from backend.activities.zone_settings import ZoneSettings
from backend.athlete.first_threshold_store import DatedFirstThresholds, FirstThreshold
from backend.athlete.profile import (
    COACH_READ_ONLY_FIELDS,
    FIRST_THRESHOLD_FIELD,
    normalize_profile,
)
from backend.canonical.first_threshold import (
    FIRST_THRESHOLD_BOUNDS,
    first_threshold_bpm,
    first_threshold_percent,
    percent_of_lthr,
    stored_percent,
)
from backend.canonical.vocabulary import Environment, Sport
from backend.coach.profile_update import CoachProfileUpdateService
from backend.coach.tool_schemas import HR_CAP_SCHEMA
from backend.errors import AppError
from backend.performance.current_metrics import coach_thresholds
from backend.performance.planned_targets import heart_rate_cap_execution
from backend.planning import plan_checks, run_hr_cap
from backend.planning.calendar_read_model import _resolved_hr_cap
from backend.planning.plan_guard_service import PlanCheckError, PlanGuardService
from backend.planning.planned_unit_load import estimate_planned_unit
from backend.planning.run_lthr import RunLthr
from backend.planning.session_focus import normalize_session_focus
from backend.providers.garmin_zone_mapping import map_garmin_heart_rate_zones

LTHR = 163.0
NEW_LTHR = 168.0
FIRST_PCT = 89.0  # a measured first threshold, percent of the LTHR
TODAY = date(2026, 11, 9)
BERLIN = ZoneInfo("Europe/Berlin")
FOCI = tuple(HR_CAP_PERCENT)


def unit(focus: str = FOCI[0], **overrides: Any) -> dict[str, Any]:
    return {
        "local_id": f"u-{focus}",
        "date": "2026-11-10",
        "sport": "run",
        "name": "Dauerlauf",
        "description": "- 40m Z2 HR",
        "planned_duration_s": 2400,
        "session_focus": focus,
        **overrides,
    }


def with_cap(
    focus: str, first: float | None = None, **overrides: Any
) -> dict[str, Any]:
    """A unit with the rule's cap as the Coach writes it: without an origin."""
    return unit(focus, hr_cap=without_origin(effective_caps(first)[focus]), **overrides)


def garmin_set(lthr: float, fetched_on: str, record: str) -> Any:
    """A dated Garmin watch zone set whose lactate threshold HR is ``lthr``."""
    node = {
        "sport": "DEFAULT",
        "trainingMethod": "LACTATE_THRESHOLD",
        "lactateThresholdHeartRateUsed": lthr,
        "maxHeartRateUsed": 190,
        "zone1Floor": 100,
        "zone2Floor": 120,
        "zone3Floor": 140,
        "zone4Floor": 155,
        "zone5Floor": 170,
        "fetchedOn": fetched_on,
    }
    return map_garmin_heart_rate_zones(
        node,
        source_record_id=record,
        retrieved_at=datetime(2026, 11, 1, 8, 0, tzinfo=UTC),
        zone=BERLIN,
    )


def lthr_on(configurations, day: date) -> float | None:
    return ZoneSettings.from_configurations(
        configurations, Sport.RUN, Environment.OUTDOOR, day
    ).lthr


class CapTableTests(unittest.TestCase):
    def test_worked_examples_of_the_percent_to_bpm_arithmetic(self) -> None:
        cap = {PERCENT_KEY: 80.0, LOW_PERCENT_KEY: 65.0, SOURCE_KEY: SOURCE_DEFAULT}
        self.assertEqual(120, resolve_bpm(80.0, 150.0))
        self.assertEqual((98, 120), resolved_range(cap, 150.0))  # 97.5 rounds up
        self.assertEqual((104, 128), resolved_range(cap, 160.0))
        self.assertEqual(142, resolve_bpm(87.0, 163.0))  # 141.81
        self.assertEqual(128, resolve_bpm(80.0, 160.0))

    def test_a_cap_is_percentages_and_a_source_only(self) -> None:
        for focus, percent in HR_CAP_PERCENT.items():
            with self.subTest(focus=focus):
                cap = hr_cap(percent)
                self.assertEqual({PERCENT_KEY, LOW_PERCENT_KEY, SOURCE_KEY}, set(cap))
                self.assertEqual(percent, cap[PERCENT_KEY])
                self.assertEqual(export_floor_percent(percent), cap[LOW_PERCENT_KEY])
                self.assertEqual(
                    cap, stored_cap({"hr_cap": cap, "session_focus": focus})
                )

    def test_the_lower_bound_is_the_table_percent_but_never_above_the_cap_gap(
        self,
    ) -> None:
        for percent in HR_CAP_PERCENT.values():
            self.assertEqual(
                min(EXPORT_FLOOR_PERCENT, percent - EXPORT_FLOOR_BELOW_CAP_PCT),
                export_floor_percent(percent),
            )
        close = EXPORT_FLOOR_PERCENT + EXPORT_FLOOR_BELOW_CAP_PCT - 5
        self.assertEqual(
            close - EXPORT_FLOOR_BELOW_CAP_PCT, export_floor_percent(close)
        )

    def test_bpm_is_never_invented(self) -> None:
        percent = HR_CAP_PERCENT[FOCI[0]]
        for lthr in (None, 0.0, -3.0):
            self.assertIsNone(resolve_bpm(percent, lthr))
            self.assertIsNone(resolved_range(hr_cap(percent), lthr))

    def test_the_card_label_is_percent_then_the_current_bpm_then_the_source(
        self,
    ) -> None:
        cap = hr_cap(HR_CAP_PERCENT[FOCI[0]])
        bpm = resolve_bpm(cap[PERCENT_KEY], LTHR)
        self.assertEqual(
            f"≤ {percent_text(cap[PERCENT_KEY])} % LSHF · {bpm} bpm · Standard",
            cap_label(cap, LTHR),
        )
        self.assertEqual(
            f"≤ {percent_text(cap[PERCENT_KEY])} % LSHF · Standard", cap_label(cap)
        )
        measured = hr_cap(HR_CAP_PERCENT[FOCI[0]], SOURCE_MEASURED)
        self.assertTrue(cap_label(measured, LTHR).endswith("gemessen"))

    def test_a_cap_left_over_from_another_focus_does_not_apply(self) -> None:
        cap = hr_cap(HR_CAP_PERCENT[FOCI[0]])
        for focus in ("threshold", "tempo", None):
            item = {
                "hr_cap": cap,
                **({} if focus is None else {"session_focus": focus}),
            }
            self.assertIsNone(stored_cap(item))

    def test_a_measured_threshold_that_no_cap_can_satisfy_falls_back_to_the_defaults(
        self,
    ) -> None:
        percents, source = cap_percents(40.0)
        self.assertEqual((dict(HR_CAP_PERCENT), SOURCE_DEFAULT), (percents, source))
        for percent in effective_caps(40.0).values():
            normalize_hr_cap(percent)  # every expected value is storable

    def test_malformed_caps_are_rejected(self) -> None:
        good = hr_cap(HR_CAP_PERCENT[FOCI[0]])
        for value in (
            "81",
            {PERCENT_KEY: 81},
            {**good, "bpm": 132},
            {**good, SOURCE_KEY: "guessed"},
            {**good, PERCENT_KEY: "x"},
            {**good, PERCENT_KEY: True},
            {**good, PERCENT_KEY: 500.0},
            {**good, LOW_PERCENT_KEY: good[PERCENT_KEY] + 1},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_hr_cap(value)
        self.assertIsNone(stored_cap({"hr_cap": {PERCENT_KEY: 81}}))

    def test_the_tool_schema_names_every_cap_from_the_table_and_no_bpm(self) -> None:
        self.assertIn(cap_table_text(), HR_CAP_SCHEMA["description"])
        self.assertEqual(
            {PERCENT_KEY, LOW_PERCENT_KEY, SOURCE_KEY}, set(HR_CAP_SCHEMA["properties"])
        )

    def test_the_coach_thresholds_carry_each_cap_in_percent_and_the_current_bpm(
        self,
    ) -> None:
        metrics = {
            key: {"value": value, "source": "Garmin Connect"}
            for key, value in {
                "cycling_ftp_watts": 250,
                "max_hr_bpm": 190,
                "bike_threshold_hr_bpm": 160,
                "run_threshold_hr_bpm": LTHR,
            }.items()
        }
        caps = coach_thresholds(metrics)["run_hr_caps"]
        self.assertEqual(set(FOCI), set(caps))
        for focus, cap in effective_caps(None).items():
            low, high = resolved_range(cap, LTHR) or (0, 0)
            # What the Coach copies carries no origin; the server derives it.
            self.assertEqual(
                {**(without_origin(cap) or {}), "low_bpm": low, "bpm": high},
                caps[focus],
            )
        # The stored first threshold is bpm (#3915): FIRST_PCT of the LTHR.
        measured = coach_thresholds(metrics, FIRST_PCT * LTHR / 100)["run_hr_caps"]
        self.assertEqual(
            {SOURCE_MEASURED}, {item[SOURCE_KEY] for item in measured.values()}
        )
        self.assertEqual(
            effective_caps(FIRST_PCT)[FOCI[1]][PERCENT_KEY],
            measured[FOCI[1]][PERCENT_KEY],
        )
        metrics["run_threshold_hr_bpm"]["value"] = None
        unknown = coach_thresholds(metrics)["run_hr_caps"]
        self.assertEqual(  # percent only, no bpm
            {focus: without_origin(cap) for focus, cap in effective_caps(None).items()},
            unknown,
        )


class LthrChangeTests(unittest.TestCase):
    """The watch's own LTHR moves between dated zone sets; the stored percent stays."""

    def configurations(self):
        return [
            *garmin_set(LTHR, "2026-11-01", "heart_rate_zones/2026-11-01-default"),
            *garmin_set(NEW_LTHR, "2026-11-20", "heart_rate_zones/2026-11-20-default"),
        ]

    def test_the_dated_garmin_set_decides_the_threshold_on_each_day(self) -> None:
        configurations = self.configurations()
        self.assertEqual(LTHR, lthr_on(configurations, date(2026, 11, 10)))
        self.assertEqual(NEW_LTHR, lthr_on(configurations, date(2026, 11, 21)))

    def test_local_zones_come_first(self) -> None:
        local = local_zone_configuration(
            sport=Sport.RUN, threshold=150.0, limits=(120.0, 130.0, 140.0, 150.0, 190.0)
        )
        configurations = [*self.configurations(), local]
        self.assertEqual(150.0, lthr_on(configurations, date(2026, 11, 21)))

    def test_the_bpm_moves_with_the_lthr_while_the_percent_stays(self) -> None:
        cap = hr_cap(HR_CAP_PERCENT[FOCI[1]])
        before = resolved_range(cap, lthr_on(self.configurations(), date(2026, 11, 10)))
        after = resolved_range(cap, lthr_on(self.configurations(), date(2026, 11, 21)))
        assert before is not None and after is not None
        self.assertGreater(after[1], before[1])
        self.assertGreater(after[0], before[0])
        self.assertEqual(hr_cap(HR_CAP_PERCENT[FOCI[1]]), cap)  # nothing was rewritten

    def test_the_card_reads_the_bpm_of_the_unit_day_without_an_edit(self) -> None:
        row = with_cap(FOCI[1], date="2026-11-21")
        entry = _resolved_hr_cap(row, [], self.configurations(), None, TODAY)
        low, high = resolved_range(row["hr_cap"], NEW_LTHR) or (0, 0)
        self.assertEqual(
            {"hr_cap": row["hr_cap"], "hr_cap_bpm": {"low": low, "high": high}}, entry
        )
        earlier = _resolved_hr_cap(
            {**row, "date": "2026-11-10"}, [], self.configurations(), None, TODAY
        )
        self.assertEqual(
            (resolved_range(row["hr_cap"], LTHR) or (0, 0))[1],
            earlier["hr_cap_bpm"]["high"],
        )

    def test_without_a_threshold_the_card_shows_percent_only(self) -> None:
        row = with_cap(FOCI[0])
        self.assertEqual(
            {"hr_cap": row["hr_cap"]}, _resolved_hr_cap(row, [], [], None, TODAY)
        )

    def test_the_card_shows_an_lt1_cap_on_the_lt1_of_the_unit_day(self) -> None:
        # #4523: LT1 144 bpm of the 163 bpm LTHR (88.3 %) until 2026-11-15, then
        # 150 bpm (92.0 %); the card follows without an edit of the unit.
        dated = DatedFirstThresholds(
            [
                (Sport.RUN, FirstThreshold(144.0, "measured", date(2026, 11, 1))),
                (Sport.RUN, FirstThreshold(150.0, "measured", date(2026, 11, 15))),
            ]
        )
        row = unit("easy", hr_cap={**hr_cap(84.0), ORIGIN_KEY: ORIGIN_LT1})
        configurations = garmin_set(LTHR, "2026-11-01", "heart_rate_zones/a")
        early = _resolved_hr_cap(row, [], configurations, dated, TODAY)
        late = _resolved_hr_cap(
            {**row, "date": "2026-11-16"}, [], configurations, dated, TODAY
        )
        self.assertEqual(
            (88.3, 144), (early["hr_cap"][PERCENT_KEY], early["hr_cap_bpm"]["high"])
        )
        self.assertEqual(
            (92.0, 150), (late["hr_cap"][PERCENT_KEY], late["hr_cap_bpm"]["high"])
        )
        self.assertEqual(hr_cap(84.0), without_origin(row["hr_cap"]))  # not rewritten


class MeasuredFirstThresholdTests(unittest.TestCase):
    def test_easy_and_long_are_the_threshold_itself(self) -> None:
        percents, source = cap_percents(FIRST_PCT)
        self.assertEqual(SOURCE_MEASURED, source)
        self.assertEqual(FIRST_PCT, percents["easy"])
        self.assertEqual(FIRST_PCT, percents["long"])

    def test_worked_example_of_an_adopted_lt1_without_a_margin(self) -> None:
        # #4254: LT1 129 bpm of an LTHR of 163 bpm is 79.14 %, floored to 79.1;
        # recovery is the lower of 80 and 79.1 - 7. Without LT1 the defaults stay.
        percents, source = cap_percents(129 / 163 * 100, estimated=True)
        self.assertEqual(
            (
                # Endurance ("Grundlage") follows easy (#4292).
                {"recovery": 72.1, "easy": 79.1, "endurance": 79.1, "long": 79.1},
                SOURCE_ESTIMATED,
            ),
            (percents, source),
        )
        self.assertEqual(
            (
                {"recovery": 80.0, "easy": 84.0, "endurance": 84.0, "long": 84.0},
                SOURCE_DEFAULT,
            ),
            cap_percents(None),
        )

    def test_recovery_is_the_lower_of_its_default_and_easy_minus_the_gap(self) -> None:
        percents, _ = cap_percents(FIRST_PCT)
        gap = percents["easy"] - RECOVERY_BELOW_EASY_PCT
        self.assertAlmostEqual(
            min(HR_CAP_PERCENT["recovery"], gap), percents["recovery"]
        )
        high, _ = cap_percents(99.0)
        self.assertEqual(HR_CAP_PERCENT["recovery"], high["recovery"])
        low, _ = cap_percents(70.0)
        self.assertLess(low["recovery"], HR_CAP_PERCENT["recovery"])

    def test_without_one_or_with_an_implausible_one_the_defaults_apply(self) -> None:
        for value in (None, 5.0, 130.0):
            percents, source = cap_percents(value)
            self.assertEqual((dict(HR_CAP_PERCENT), SOURCE_DEFAULT), (percents, source))

    def test_a_measured_cap_passes_and_a_default_one_does_not(self) -> None:
        self.assertIsNone(
            run_hr_cap.cap_problem(with_cap("easy", FIRST_PCT), FIRST_PCT)
        )
        problem = run_hr_cap.cap_problem(with_cap("easy"), FIRST_PCT)
        assert problem is not None
        self.assertIn(
            problem["reason"], {run_hr_cap.TOO_HIGH, run_hr_cap.SOURCE_MISMATCH}
        )
        self.assertEqual(SOURCE_MEASURED, problem["cap_source"])
        self.assertEqual(
            without_origin(effective_caps(FIRST_PCT)["easy"]), problem["expected"]
        )

    def test_a_measured_cap_without_a_measured_threshold_is_a_source_mismatch(
        self,
    ) -> None:
        measured = effective_caps(FIRST_PCT)["easy"]
        lower = hr_cap(measured[PERCENT_KEY] - 20, SOURCE_MEASURED)
        problem = run_hr_cap.cap_problem(unit("easy", hr_cap=lower), None)
        assert problem is not None
        self.assertEqual(run_hr_cap.SOURCE_MISMATCH, problem["reason"])


def lt1_cap(percent: float, source: str = SOURCE_DEFAULT) -> dict[str, Any]:
    return {**hr_cap(percent, source), ORIGIN_KEY: ORIGIN_LT1}


class EffectiveCapTests(unittest.TestCase):
    """The one reader of a stored cap (#4523); worked values at an LTHR of 160 bpm."""

    def bpm(self, cap: dict[str, Any] | None, lthr: float = 160.0) -> Any:
        return None if cap is None else resolved_range(cap, lthr)

    def test_an_lt1_cap_is_the_lt1_and_recovery_follows_easy(self) -> None:
        # LT1 144 bpm is 90.0 %: easy 90 % = 144 bpm from 65 % = 104 bpm;
        # recovery min(80, 90 - 7) = 80 % = 128 bpm.
        stale = lt1_cap(84.0)
        for focus, expected in (("easy", (104, 144)), ("long", (104, 144))):
            cap = effective_cap(unit(focus, hr_cap=stale), 160.0, 144.0)
            self.assertEqual(expected, self.bpm(cap))
            assert cap is not None
            self.assertEqual(
                (90.0, SOURCE_MEASURED), (cap[PERCENT_KEY], cap[SOURCE_KEY])
            )
        recovery = effective_cap(unit("recovery", hr_cap=stale), 160.0, 144.0)
        self.assertEqual((104, 128), self.bpm(recovery))
        # LT1 136 bpm is 85.0 %: recovery 78 % = 124.8, low 63 % = 100.8 bpm.
        recovery = effective_cap(unit("recovery", hr_cap=stale), 160.0, 136.0, True)
        self.assertEqual((101, 125), self.bpm(recovery))
        assert recovery is not None
        self.assertEqual(SOURCE_ESTIMATED, recovery[SOURCE_KEY])

    def test_an_lt1_cap_without_an_lt1_or_with_an_implausible_one_is_the_default(
        self,
    ) -> None:
        # 84 % of 160 = 134.4; LT1 60 bpm is 37.5 %, 170 bpm above the LTHR.
        for lt1 in (None, 60.0, 170.0):
            with self.subTest(lt1=lt1):
                cap = effective_cap(unit("easy", hr_cap=lt1_cap(90.0)), 160.0, lt1)
                self.assertEqual((104, 134), self.bpm(cap))
                assert cap is not None
                self.assertEqual(SOURCE_DEFAULT, cap[SOURCE_KEY])

    def test_an_lt1_or_lthr_change_moves_the_bpm_without_a_unit_write(self) -> None:
        item = unit("easy", hr_cap=lt1_cap(84.0))
        before = dict(item["hr_cap"])
        self.assertEqual(144, self.bpm(effective_cap(item, 160.0, 144.0))[1])
        self.assertEqual(148, self.bpm(effective_cap(item, 160.0, 148.0))[1])
        # LTHR 170: 144 bpm is 84.7 %, 143.99 bpm: the cap stays at the LT1.
        self.assertEqual(144, self.bpm(effective_cap(item, 170.0, 144.0), 170.0)[1])
        self.assertEqual(before, item["hr_cap"])

    def test_a_manual_cap_is_clamped_to_the_lt1_with_its_lower_bound_below(
        self,
    ) -> None:
        # LT1 136 bpm is 85 %: 90 % becomes 85 % = 136 bpm; a lower bound of
        # 80 % becomes the export floor of 85 %, 65 % = 104 bpm, and one of
        # 60 % = 96 bpm stays; 82 % = 131.2 bpm stays.
        high = unit("easy", hr_cap=hr_cap(90.0, SOURCE_MEASURED))
        self.assertEqual((104, 136), self.bpm(effective_cap(high, 160.0, 136.0)))
        for low_pct, expected in ((80.0, (104, 136)), (60.0, (96, 136))):
            wide = unit(
                "easy",
                hr_cap={**hr_cap(95.0, SOURCE_MEASURED), LOW_PERCENT_KEY: low_pct},
            )
            self.assertEqual(expected, self.bpm(effective_cap(wide, 160.0, 136.0)))
        low = unit("easy", hr_cap=hr_cap(82.0, SOURCE_MEASURED))
        self.assertEqual(stored_cap(low), effective_cap(low, 160.0, 136.0))
        self.assertEqual((104, 131), self.bpm(effective_cap(low, 160.0, 136.0)))
        # Without an LT1 (or an implausible one) nothing is clamped: an older
        # default of 87 % stays 87 % = 139 bpm for the athlete to update.
        old = unit("easy", hr_cap=hr_cap(87.0))
        for lt1 in (None, 40.0):
            self.assertEqual(stored_cap(old), effective_cap(old, 160.0, lt1))

    def test_a_cap_without_an_origin_is_manual(self) -> None:
        # The default 84 % below the 85 % rule stays 84 % = 134 bpm; as lt1 it
        # would be 136 bpm.
        plain = unit("easy", hr_cap=hr_cap(84.0))
        self.assertEqual((104, 134), self.bpm(effective_cap(plain, 160.0, 136.0)))
        marked = unit("easy", hr_cap={**hr_cap(84.0), ORIGIN_KEY: ORIGIN_MANUAL})
        self.assertEqual(stored_cap(marked), effective_cap(marked, 160.0, 136.0))

    def test_without_a_threshold_hr_the_stored_cap_stays(self) -> None:
        item = unit("easy", hr_cap=lt1_cap(84.0))
        for lthr in (None, 0.0):
            self.assertEqual(stored_cap(item), effective_cap(item, lthr, 144.0))

    def test_the_origin_is_derived_from_an_exact_rule_match(self) -> None:
        # LT1 144 of 160 gives easy 90 % measured; 87 % is the old LT1 - 3 rule.
        def origin(cap: Any, lt1: float | None = 144.0) -> Any:
            found = with_origin(unit("easy", hr_cap=cap), 160.0, lt1)
            return None if found is None else found[ORIGIN_KEY]

        self.assertEqual(ORIGIN_LT1, origin(hr_cap(90.0, SOURCE_MEASURED)))
        self.assertEqual(ORIGIN_MANUAL, origin(hr_cap(87.0, SOURCE_MEASURED)))
        self.assertEqual(ORIGIN_MANUAL, origin(hr_cap(90.0, SOURCE_ESTIMATED)))
        self.assertEqual(ORIGIN_LT1, origin(hr_cap(84.0), None))
        self.assertEqual(ORIGIN_MANUAL, origin(hr_cap(80.0), None))
        self.assertEqual(ORIGIN_LT1, origin(lt1_cap(70.0)))  # a stored one stays
        self.assertIsNone(origin(None))

    def test_the_origin_is_lt1_or_manual_and_optional(self) -> None:
        for origin in (ORIGIN_LT1, ORIGIN_MANUAL):
            cap = {**hr_cap(84.0), ORIGIN_KEY: origin}
            self.assertEqual(cap, normalize_hr_cap(cap))
        self.assertNotIn(ORIGIN_KEY, normalize_hr_cap(hr_cap(84.0)))
        with self.assertRaises(ValueError):
            normalize_hr_cap({**hr_cap(84.0), ORIGIN_KEY: "auto"})
        # The Coach never sends it: the server derives it.
        self.assertNotIn(ORIGIN_KEY, HR_CAP_SCHEMA["properties"])

    def test_an_lt1_cap_is_right_by_construction_and_never_outdated(self) -> None:
        stale = unit("easy", hr_cap=lt1_cap(84.0))
        self.assertIsNone(run_hr_cap.cap_problem(stale, FIRST_PCT))
        manual = unit("easy", hr_cap=hr_cap(84.0))
        problem = run_hr_cap.cap_problem(manual, FIRST_PCT)
        assert problem is not None
        self.assertEqual(run_hr_cap.SOURCE_MISMATCH, problem["reason"])
        old = unit("easy", hr_cap={**hr_cap(87.0), ORIGIN_KEY: ORIGIN_MANUAL})
        self.assertEqual(
            [87.0],
            [
                item["stored_percent_lthr"]
                for item in run_hr_cap.outdated_caps(
                    [old, unit("long", hr_cap=lt1_cap(87.0))]
                )
            ],
        )


class FirstThresholdStorageTests(unittest.TestCase):
    """The profile stores the first threshold in bpm; the percent is derived (#3915)."""

    def test_the_profile_keeps_a_plausible_bpm_and_rejects_others(self) -> None:
        kept = normalize_profile({FIRST_THRESHOLD_FIELD: "144"})
        self.assertEqual("144", kept[FIRST_THRESHOLD_FIELD])
        self.assertEqual(
            "146",
            normalize_profile({FIRST_THRESHOLD_FIELD: "145,5"})[FIRST_THRESHOLD_FIELD],
        )
        self.assertEqual("", normalize_profile({})[FIRST_THRESHOLD_FIELD])
        cleared = normalize_profile({FIRST_THRESHOLD_FIELD: "9"})
        self.assertEqual("", cleared[FIRST_THRESHOLD_FIELD])
        low, high = FIRST_THRESHOLD_BOUNDS
        for text in ("x", "9", str(low - 1), str(high + 1)):
            with self.subTest(text=text), self.assertRaises(AppError):
                normalize_profile({FIRST_THRESHOLD_FIELD: text}, validate_timezone=True)

    def test_the_percent_follows_todays_threshold_hr_and_the_bpm_stays(self) -> None:
        profile = {FIRST_THRESHOLD_FIELD: "144"}
        self.assertEqual(90.0, stored_percent(profile, 160.0))
        self.assertEqual(96.0, stored_percent(profile, 150.0))
        self.assertIsNone(stored_percent(profile, None))
        self.assertIsNone(stored_percent({}, 160.0))
        self.assertEqual(90.0, percent_of_lthr(144.0, 160.0))

    def test_parsers_read_profile_text(self) -> None:
        self.assertEqual(145.0, first_threshold_bpm(" 145 "))
        self.assertEqual(145.5, first_threshold_bpm("145,5"))
        self.assertEqual(88.0, first_threshold_percent("88"))
        for text in ("", "x", "nan", "5", "300"):
            self.assertIsNone(first_threshold_bpm(text))
        self.assertIsNone(first_threshold_percent("5"))

    def test_the_coach_can_read_but_never_write_it(self) -> None:
        self.assertIn(FIRST_THRESHOLD_FIELD, COACH_READ_ONLY_FIELDS)
        # The stored bpm and the percent of a profile before #3915 alike.
        for field in (FIRST_THRESHOLD_FIELD, "first_threshold_pct"):
            service = CoachProfileUpdateService(
                MagicMock(),
                MagicMock(),
            )
            change = {"field": field, "expected_value": "", "value": "150"}
            with (
                patch(
                    "backend.coach.profile_update.authorized_operations",
                    return_value={"update_profile"},
                ),
                patch("backend.coach.profile_update.require_coach_scope"),
                self.assertRaises(AppError) as raised,
            ):
                service.apply({"changes": [change]}, {})
            self.assertEqual("tool_arguments_invalid", raised.exception.reason)


class CapProblemTests(unittest.TestCase):
    def test_a_right_cap_has_no_problem(self) -> None:
        for focus in FOCI:
            with self.subTest(focus=focus):
                self.assertIsNone(run_hr_cap.cap_problem(with_cap(focus)))

    def test_a_missing_cap_is_named_with_the_value_to_write(self) -> None:
        for focus in FOCI:
            with self.subTest(focus=focus):
                problem = run_hr_cap.cap_problem(unit(focus))
                assert problem is not None
                self.assertEqual(run_hr_cap.MISSING, problem["reason"])
                value = hr_cap(HR_CAP_PERCENT[focus])
                self.assertEqual(value, problem["expected"])
                text = run_hr_cap.message(problem)
                self.assertIn(percent_text(value[PERCENT_KEY]), text)
                self.assertIn(percent_text(value[LOW_PERCENT_KEY]), text)

    def test_a_percent_above_the_table_value_is_too_high(self) -> None:
        for focus in FOCI:
            with self.subTest(focus=focus):
                high = unit(focus, hr_cap=hr_cap(HR_CAP_PERCENT[focus] + 1))
                problem = run_hr_cap.cap_problem(high)
                assert problem is not None
                self.assertEqual(run_hr_cap.TOO_HIGH, problem["reason"])
                self.assertEqual(hr_cap(HR_CAP_PERCENT[focus]), problem["expected"])

    def test_a_lower_percent_with_its_matching_lower_bound_is_allowed(self) -> None:
        low = unit(FOCI[0], hr_cap=hr_cap(HR_CAP_PERCENT[FOCI[0]] - 3))
        self.assertIsNone(run_hr_cap.cap_problem(low))

    def test_a_lower_bound_that_does_not_belong_to_the_percent_is_named(self) -> None:
        cap = hr_cap(HR_CAP_PERCENT[FOCI[0]])
        wrong = unit(FOCI[0], hr_cap={**cap, LOW_PERCENT_KEY: cap[LOW_PERCENT_KEY] - 5})
        problem = run_hr_cap.cap_problem(wrong)
        assert problem is not None
        self.assertEqual(run_hr_cap.LOW_MISMATCH, problem["reason"])

    def test_a_malformed_cap_is_named(self) -> None:
        problem = run_hr_cap.cap_problem(unit(FOCI[0], hr_cap={"percent_lthr": "x"}))
        assert problem is not None
        self.assertEqual(run_hr_cap.MALFORMED, problem["reason"])

    def test_other_units_have_no_cap_to_check(self) -> None:
        unset = unit(FOCI[0])
        del unset["session_focus"]
        for item in (
            unit("threshold"),
            unit(FOCI[0], sport="ride"),
            unit("upper", sport="strength"),
            unset,
        ):
            self.assertIsNone(run_hr_cap.cap_problem(item))


class CapFindingTests(unittest.TestCase):
    def test_the_code_blocks_like_strength_incomplete_and_can_not_be_accepted(
        self,
    ) -> None:
        self.assertIn("hr_cap_invalid", plan_checks.REQUIRED_CODES)
        self.assertNotIn("hr_cap_invalid", plan_checks.BLOCKING_CODES)
        self.assertIn("hr_cap_invalid", plan_checks.FINDING_CODES)
        (finding,) = plan_checks.hr_cap_invalid([unit(FOCI[0])])
        self.assertTrue(finding["blocking"])
        self.assertEqual(["u-" + FOCI[0]], finding["local_ids"])
        self.assertIn("hr_cap", finding["message"])

    def test_only_a_changed_unit_is_a_new_finding(self) -> None:
        old = unit(FOCI[0])
        before = plan_checks.hr_cap_invalid([old])
        edited = plan_checks.hr_cap_invalid([{**old, "description": "- 50m Z2 HR"}])
        self.assertEqual([], plan_checks.new_findings(before, before))
        self.assertEqual(1, len(plan_checks.new_findings(before, edited)))


class GuardTests(unittest.TestCase):
    def guard(
        self, units: list[dict[str, Any]], first: float | None = None
    ) -> PlanGuardService:
        # The stored bpm reaches the guard as percent of today's threshold HR (#3915).
        return PlanGuardService(
            planned_units=lambda: list(units),
            completed_activities=list,
            competitions=list,
            illness=lambda: "",
            progress=lambda: {"week_list": []},
            training_model=lambda: "pyramidal",
            today=lambda: TODAY,
            estimate_unit=lambda item: estimate_planned_unit(item, ZoneSettings()),
            profile=lambda: (
                {} if first is None else {FIRST_THRESHOLD_FIELD: str(first * 1.6)}
            ),
        ).with_first_threshold_percent(lambda: first)

    def test_a_coach_write_without_a_cap_is_rejected_with_the_percentages(self) -> None:
        before = self.guard([]).findings()
        with self.assertRaises(PlanCheckError) as raised:
            self.guard([unit(FOCI[0])]).verify(before, accepted=["hr_cap_invalid"])
        (finding,) = [
            item
            for item in raised.exception.findings
            if item["code"] == "hr_cap_invalid"
        ]
        self.assertIn(percent_text(HR_CAP_PERCENT[FOCI[0]]), finding["message"])

    def test_a_right_cap_passes_even_without_any_known_threshold(self) -> None:
        self.guard([with_cap(FOCI[0])]).verify([], accepted=[])

    def test_the_measured_threshold_changes_what_is_right(self) -> None:
        with self.assertRaises(PlanCheckError):
            self.guard([with_cap(FOCI[1])], FIRST_PCT).verify([], accepted=[])
        self.guard([with_cap(FOCI[1], FIRST_PCT)], FIRST_PCT).verify([], accepted=[])


class OutdatedCapTests(unittest.TestCase):
    """Units with a cap of an older rule get a brief note only (#3915, #4254)."""

    def test_a_grundlage_run_is_capped_and_offered_like_an_easy_run(self) -> None:
        # #4292: endurance ("Grundlage") lies below LT1 like easy: the same cap,
        # the post-session cap check (it reads the stored cap) and the offer.
        lt1 = 129 / 163 * 100
        percents, _source = cap_percents(lt1, estimated=True)
        self.assertEqual(percents["endurance"], percents["easy"])
        self.assertEqual(run_hr_cap.capped_focus(unit("endurance")), "endurance")
        capped = with_cap("endurance", lt1)
        self.assertEqual(stored_cap(capped), stored_cap(with_cap("easy", lt1)))
        old = unit("endurance", hr_cap=hr_cap(76.1, SOURCE_ESTIMATED))
        (found,) = run_hr_cap.outdated_caps([old, capped], lt1, estimated=True)
        self.assertEqual(
            (found["focus"], found["current_percent_lthr"]), ("endurance", 79.1)
        )

    def test_only_default_caps_above_todays_default_are_listed(self) -> None:
        old = unit(FOCI[1], hr_cap=hr_cap(87.0))
        current = with_cap(FOCI[1])
        measured = unit(FOCI[1], hr_cap=hr_cap(90.0, "measured"))
        found = run_hr_cap.outdated_caps([old, current, measured, unit("tempo")])
        self.assertEqual(
            [
                {
                    "id": "u-" + FOCI[1],
                    "date": "2026-11-10",
                    "name": "Dauerlauf",
                    "focus": FOCI[1],
                    "stored_percent_lthr": 87.0,
                    "stored_source": SOURCE_DEFAULT,
                    "current_percent_lthr": HR_CAP_PERCENT[FOCI[1]],
                }
            ],
            found,
        )

    def test_estimated_and_measured_caps_below_todays_cap_are_listed(self) -> None:
        # #4254: planned under LT1 minus 3, an estimated 76.1 % lies below 79.1 %.
        lt1 = 129 / 163 * 100
        old = unit("long", hr_cap=hr_cap(76.1, SOURCE_ESTIMATED))
        current = unit("easy", hr_cap=hr_cap(79.1, SOURCE_ESTIMATED))
        recovery = unit("recovery", hr_cap=hr_cap(69.1, SOURCE_ESTIMATED))
        # Another source is no older rule of today's cap: not offered.
        other_source = unit("easy", hr_cap=hr_cap(76.1, SOURCE_MEASURED))
        found = run_hr_cap.outdated_caps(
            [old, current, recovery, other_source], lt1, estimated=True
        )
        self.assertEqual(
            [
                ("long", 76.1, SOURCE_ESTIMATED, 79.1),
                ("recovery", 69.1, SOURCE_ESTIMATED, 72.1),
            ],
            [
                (
                    u["focus"],
                    u["stored_percent_lthr"],
                    u["stored_source"],
                    u["current_percent_lthr"],
                )
                for u in found
            ],
        )

    def test_both_caps_come_in_bpm_on_the_units_date_without_issue_numbers(
        self,
    ) -> None:
        # #4286: the R12 case, a stored 76.1 % resolves to 124 bpm while the
        # rule gives 129 bpm (LT1 129 of a threshold HR of 163).
        lt1 = 129 / 163 * 100
        old = unit("long", hr_cap=hr_cap(76.1, SOURCE_ESTIMATED))
        (found,) = run_hr_cap.outdated_caps(
            [old], lt1, estimated=True, lthr_for=lambda _unit: 163.0
        )
        self.assertEqual((found["stored_bpm"], found["current_bpm"]), (124, 129))
        (unknown,) = run_hr_cap.outdated_caps([old], lt1, estimated=True)
        self.assertNotIn("stored_bpm", unknown)  # no threshold HR, no bpm
        self.assertNotIn("#", run_hr_cap.OUTDATED_CAPS_NOTE)

    def test_the_brief_lists_an_estimated_cap_below_todays_cap(self) -> None:
        old = unit("long", hr_cap=hr_cap(76.1, SOURCE_ESTIMATED))
        guard = PlanGuardService(
            planned_units=lambda: [old],
            completed_activities=list,
            competitions=list,
            illness=lambda: "",
            progress=lambda: {"week_list": []},
            training_model=lambda: "pyramidal",
            today=lambda: TODAY,
            estimate_unit=lambda item: estimate_planned_unit(item, ZoneSettings()),
            profile=lambda: {
                FIRST_THRESHOLD_FIELD: 129,
                "first_threshold_origin": SOURCE_ESTIMATED,
            },
        ).with_first_threshold_percent(lambda: 129 / 163 * 100)
        brief = guard.brief()
        self.assertEqual(
            [(76.1, 79.1)],
            [
                (u["stored_percent_lthr"], u["current_percent_lthr"])
                for u in brief["outdated_hr_caps"]["units"]
            ],
        )
        # The lower stored cap still passes the guard: nothing is rewritten.
        guard.verify(guard.findings(), accepted=[])

    def test_the_brief_names_them_and_no_finding_blocks(self) -> None:
        old = unit(FOCI[1], hr_cap=hr_cap(87.0))
        guard = PlanGuardService(
            planned_units=lambda: [old],
            completed_activities=list,
            competitions=list,
            illness=lambda: "",
            progress=lambda: {"week_list": []},
            training_model=lambda: "pyramidal",
            today=lambda: TODAY,
            estimate_unit=lambda item: estimate_planned_unit(item, ZoneSettings()),
        )
        brief = guard.brief()
        self.assertEqual(
            [87.0],
            [u["stored_percent_lthr"] for u in brief["outdated_hr_caps"]["units"]],
        )
        self.assertIn("never change them unasked", brief["outdated_hr_caps"]["note"])
        # The untouched unit never blocks an unrelated write.
        guard.verify(guard.findings(), accepted=[])


class NormalizeTests(unittest.TestCase):
    def test_a_run_unit_keeps_a_valid_cap(self) -> None:
        record = with_cap(FOCI[0])
        normalize_session_focus(record)
        self.assertEqual(hr_cap(HR_CAP_PERCENT[FOCI[0]]), record["hr_cap"])

    def test_other_sports_and_malformed_caps_are_rejected(self) -> None:
        with self.assertRaises(AppError):
            normalize_session_focus(unit("upper", sport="strength", hr_cap={}))
        with self.assertRaises(AppError):
            normalize_session_focus(unit(FOCI[0], hr_cap={"percent_lthr": 81}))


class AnalysisTests(unittest.TestCase):
    @staticmethod
    def streams(values: Sequence[float]) -> dict[str, Any]:
        return {
            "time_s": [float(i) for i in range(len(values))],
            "channels": {"heart_rate_bpm": {"values": values}},
        }

    def test_the_session_is_judged_against_the_stored_cap_in_bpm_of_its_day(
        self,
    ) -> None:
        cap = hr_cap(HR_CAP_PERCENT[FOCI[1]])
        bpm = resolve_bpm(cap[PERCENT_KEY], LTHR) or 0
        cases = {
            "within_target": [bpm - 15] * 600,
            "upper_edge": [bpm - 3] * 600,
            "above_cap": [bpm + 6] * 600,
        }
        for verdict, values in cases.items():
            with self.subTest(verdict=verdict):
                result = heart_rate_cap_execution(cap, LTHR, self.streams(values))
                self.assertEqual(verdict, result["verdict"])
                self.assertEqual(cap_label(cap, LTHR), result["cap_label"])
                self.assertEqual(bpm, result["cap_bpm"])

    def test_the_same_run_is_judged_by_the_new_threshold_after_it_moved(self) -> None:
        cap = hr_cap(HR_CAP_PERCENT[FOCI[1]])
        bpm = resolve_bpm(cap[PERCENT_KEY], LTHR) or 0
        run = self.streams([bpm + 3] * 600)
        self.assertEqual(
            "above_cap", heart_rate_cap_execution(cap, LTHR, run)["verdict"]
        )
        self.assertNotEqual(
            "above_cap", heart_rate_cap_execution(cap, NEW_LTHR, run)["verdict"]
        )

    def test_time_above_the_cap_counts_even_with_a_low_mean(self) -> None:
        cap = hr_cap(HR_CAP_PERCENT[FOCI[1]])
        bpm = resolve_bpm(cap[PERCENT_KEY], LTHR) or 0
        values = [bpm - 25] * 400 + [bpm + 4] * 200
        result = heart_rate_cap_execution(cap, LTHR, self.streams(values))
        self.assertEqual("above_cap", result["verdict"])
        self.assertGreater(result["time_above_cap_pct"], 10)

    def test_the_target_band_names_minutes_below_in_and_above_it(self) -> None:
        # #4136: 10 warm-up minutes 20 bpm below the cap, 50 minutes 7 below
        # it inside a band from 10 below, one minute 3 above it: held, below
        # the band's middle. Then 33 more minutes below after the warm-up.
        cap = hr_cap(HR_CAP_PERCENT[FOCI[1]])
        bpm = resolve_bpm(cap[PERCENT_KEY], LTHR) or 0
        held = [bpm - 20] * 600 + [bpm - 7] * 3000 + [bpm + 3] * 60
        band = heart_rate_cap_execution(cap, LTHR, self.streams(held), bpm - 10)[
            "target_band"
        ]
        self.assertEqual(
            {
                "band_bpm": [bpm - 10, bpm],
                "floor_source": "plan",
                "total_min": 61,
                "in_band_min": 50,
                "below_min": 10,
                "below_in_warmup_min": 10,
                "above_cap_min": 1,
                "peak_bpm": bpm + 3,
                "lean": "below",
                "verdict": "held",
            },
            {
                key: band[key]
                for key in band
                if key not in {"in_band_pct", "after_warmup_mean_bpm"}
            },
        )
        # 33 of 50 minutes after the warm-up below the plan's floor: too easy.
        # A cap alone is a ceiling, so the same run below it is held.
        easy = self.streams([bpm - 20] * 2600 + [bpm - 7] * 1000)
        self.assertEqual(
            ("too_easy", ("held", "cap")),
            (
                heart_rate_cap_execution(cap, LTHR, easy, bpm - 10)["target_band"][
                    "verdict"
                ],
                tuple(
                    heart_rate_cap_execution(cap, LTHR, easy)["target_band"][key]
                    for key in ("verdict", "floor_source")
                ),
            ),
        )

    def test_without_a_stream_or_a_threshold_it_is_not_covered(self) -> None:
        cap = hr_cap(HR_CAP_PERCENT[FOCI[0]])
        self.assertEqual(
            "not_covered", heart_rate_cap_execution(cap, LTHR, None)["status"]
        )
        unknown = heart_rate_cap_execution(cap, None, self.streams([120.0] * 60))
        self.assertEqual("not_covered", unknown["status"])
        self.assertNotIn("cap_bpm", unknown)


class RunLthrTests(unittest.TestCase):
    """One snapshot of the run thresholds answers per unit date, as zones or as LTHR."""

    def lookup(self, thresholds: Any) -> RunLthr:
        return RunLthr(lambda: thresholds, lambda: date(2026, 11, 9), None)

    def test_zones_resolver_gives_the_run_zones_of_the_units_day(self) -> None:
        days: list[Any] = []
        zones = ZoneSettings(lthr=170.0, max_hr=190.0)

        def for_sport(sport: Any, environment: Any, day: date) -> Any:
            days.append((sport, day))
            return zones

        run_lthr = self.lookup(SimpleNamespace(unavailable=False, for_sport=for_sport))
        zones_for = run_lthr.zones_resolver()

        self.assertIs(zones, zones_for({"sport": "Run", "date": "2026-11-12"}))
        self.assertIs(zones, zones_for({"sport": "Run"}))
        self.assertEqual(
            [(Sport.RUN, date(2026, 11, 12)), (Sport.RUN, date(2026, 11, 9))], days
        )
        self.assertEqual(170.0, run_lthr.resolver()({"date": "2026-11-12"}))

    def test_the_cap_resolver_follows_the_dated_lt1_and_lthr(self) -> None:
        # #4523: an lt1 cap is the run LT1 of the unit's day in bpm, whatever
        # moved since it was written; the unit itself is never rewritten.
        state: dict[str, Any] = {"lthr": 160.0, "lt1": 144.0}
        thresholds: Any = SimpleNamespace(
            unavailable=False,
            for_sport=lambda *_args: ZoneSettings(lthr=state["lthr"], max_hr=190.0),
        )
        run_lthr = RunLthr(
            lambda: thresholds,
            lambda: TODAY,
            None,
            lambda: DatedFirstThresholds(
                [(Sport.RUN, FirstThreshold(state["lt1"], "measured", TODAY))]
            ),
        )
        item = unit("easy", hr_cap=lt1_cap(84.0))

        def high() -> Any:
            cap, lthr = run_lthr.cap_resolver()(item)
            assert cap is not None
            return resolve_bpm(cap[PERCENT_KEY], lthr)

        self.assertEqual(144, high())
        state["lt1"] = 148.0
        self.assertEqual(148, high())
        state["lthr"] = 170.0  # 148 bpm is 87.1 %, 148.07 bpm
        self.assertEqual(148, high())
        self.assertEqual(lt1_cap(84.0), item["hr_cap"])
        written = unit("easy", hr_cap=hr_cap(87.1, SOURCE_MEASURED))
        self.assertEqual(
            ORIGIN_LT1, (run_lthr.origin_resolver()(written) or {})[ORIGIN_KEY]
        )

    def test_unavailable_thresholds_give_no_zones(self) -> None:
        for thresholds in (None, SimpleNamespace(unavailable=True)):
            with self.subTest(thresholds=thresholds):
                run_lthr = self.lookup(thresholds)

                self.assertIsNone(run_lthr.zones_resolver()({"sport": "Run"}))
                self.assertIsNone(run_lthr.resolver()({"sport": "Run"}))


if __name__ == "__main__":
    unittest.main()
