"""Athlete-level first threshold estimate, its adoption and its Coach visibility (#1867)."""

import json
import re
import sqlite3
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock

from support import dispatch_route

from backend import change_history
from backend.activities.hr_cap import (
    SOURCE_ESTIMATED,
    SOURCE_MEASURED,
    SOURCES,
    cap_label,
    cap_percents,
    effective_caps,
    hr_cap,
    normalize_hr_cap,
    without_origin,
)
from backend.activities.zone_settings import (
    ZoneSettings,
    effective_zone_configuration,
    own_lt1_share,
)
from backend.athlete.first_threshold_store import (
    FirstThreshold,
    FirstThresholdStore,
    shown_run,
)
from backend.athlete.profile import (
    COACH_READ_ONLY_FIELDS,
    DEFAULT_PROFILE,
    FIRST_THRESHOLD_HINT_FIELD,
    LT1_FIELDS,
    ProfileService,
    audit_view,
    normalize_profile,
)
from backend.athlete.threshold_change import ThresholdChange
from backend.athlete.zones import ZoneConfigurationService
from backend.canonical.activity_detail import (
    ActivityDfaAlpha1,
    ActivityStreamSet,
    DfaWindow,
)
from backend.canonical.first_threshold import (
    FIRST_THRESHOLD_FIELD,
    FIRST_THRESHOLD_ORIGIN_FIELD,
    ORIGIN_ESTIMATED,
    ORIGIN_MEASURED,
    first_threshold_estimated,
)
from backend.canonical.records import Provenance
from backend.canonical.vocabulary import (
    ActivityDetailOrigin,
    DfaQuality,
    HeartRateSource,
    ProviderId,
    RecordingOrigin,
    SourceKind,
    Sport,
    StreamChannel,
    StreamResolution,
)
from backend.coach import tool_schemas
from backend.coach.context import CoachStructuredContextService
from backend.db import (
    DatabaseManager,
    activity_detail_store,
    canonical_store,
    row_factory,
)
from backend.db.activity_detail_store import (
    detail_sets_for,
    first_threshold_results,
    replace_detail_set,
    stored_dfa_alpha1,
)
from backend.db.repositories import KeyValueRepository, ProfileRepository
from backend.db.schema import initialize_schema
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.http_api.athlete_get import AthleteGetRoutes
from backend.http_api.athlete_put import AthletePutRoutes
from backend.http_api.first_threshold_post import ADOPT_PATH, FirstThresholdPostRoutes
from backend.performance.current_metrics import coach_thresholds
from backend.performance.first_threshold_estimate import (
    MIN_SESSIONS,
    SessionThreshold,
    estimate_view,
    first_threshold_estimate,
)
from backend.performance.first_threshold_service import FirstThresholdService
from backend.planning import run_hr_cap
from backend.sync.canonical_table_reader import CanonicalTableReader
from backend.sync.first_threshold_seed import FirstThresholdSeed
from tests.test_dfa_alpha1 import ramp
from tests.test_fit_rr_mapping import fit_with_rr, streams

TODAY = date(2026, 11, 9)
GOOD, LOW = DfaQuality.GOOD, DfaQuality.LOW
STAMP = "2026-11-01T08:00:00+00:00"


def session(days_ago, bpm, quality=GOOD):
    return SessionThreshold(TODAY - timedelta(days=days_ago), bpm, quality)


def lthr_of(value):
    return lambda _day: value


class AthleteEstimateTests(unittest.TestCase):
    def test_the_median_of_three_sessions_is_percent_of_the_lthr(self) -> None:
        # 150, 153 and 156 bpm at an LTHR of 170 are 88.2, 90.0 and 91.8 percent.
        estimate = first_threshold_estimate(
            [session(5, 150), session(10, 153), session(15, 156)],
            lthr_of(170.0),
            TODAY,
        )
        assert estimate is not None
        self.assertEqual(estimate.percent_lthr, 90.0)
        self.assertEqual(estimate.sessions, 3)
        self.assertEqual(estimate.spread_pct, 3.6)
        self.assertEqual(estimate.first_day, TODAY - timedelta(days=15))
        self.assertEqual(estimate.last_day, TODAY - timedelta(days=5))
        self.assertIs(estimate.quality, LOW)  # three sessions are the minimum only

    def test_fewer_than_three_sessions_give_no_estimate(self) -> None:
        self.assertEqual(MIN_SESSIONS, 3)
        sessions = [session(5, 150), session(10, 153)]
        self.assertIsNone(first_threshold_estimate(sessions, lthr_of(170.0), TODAY))
        self.assertIsNone(first_threshold_estimate([], lthr_of(170.0), TODAY))

    def test_each_session_uses_the_lthr_in_effect_on_its_own_day(self) -> None:
        sessions = [session(5, 162), session(10, 153), session(15, 144)]
        by_day = {
            TODAY - timedelta(days=5): 180.0,
            TODAY - timedelta(days=10): 170.0,
            TODAY - timedelta(days=15): 160.0,
        }
        estimate = first_threshold_estimate(sessions, by_day.get, TODAY)
        assert estimate is not None
        # 162/180, 153/170 and 144/160 are all 90 percent although the bpm differ.
        self.assertEqual((estimate.percent_lthr, estimate.spread_pct), (90.0, 0.0))

    def test_only_the_last_60_days_count(self) -> None:
        sessions = [
            session(5, 150),
            session(10, 153),
            session(59, 156),
            session(60, 120),
        ]
        estimate = first_threshold_estimate(sessions, lthr_of(170.0), TODAY)
        assert estimate is not None
        self.assertEqual(estimate.sessions, 3)  # day 59 counts, day 60 does not
        self.assertIsNone(
            first_threshold_estimate(
                [session(5, 150), session(10, 153), session(60, 156)],
                lthr_of(170.0),
                TODAY,
            )
        )

    def test_the_window_in_days_decides_which_sessions_count(self) -> None:
        sessions = [session(5, 150), session(10, 153), session(41, 156)]
        # The session 41 days back is the last day of 42 days, and just outside 41.
        found = first_threshold_estimate(sessions, lthr_of(170.0), TODAY, 42)
        assert found is not None
        self.assertEqual(found.sessions, 3)
        self.assertIsNone(first_threshold_estimate(sessions, lthr_of(170.0), TODAY, 41))
        # 70 days back needs a window of 12 weeks; the default is 60 days.
        old = [session(5, 150), session(10, 153), session(70, 156)]
        self.assertIsNone(first_threshold_estimate(old, lthr_of(170.0), TODAY))
        self.assertIsNone(first_threshold_estimate(old, lthr_of(170.0), TODAY, 56))
        wide = first_threshold_estimate(old, lthr_of(170.0), TODAY, 84)
        assert wide is not None
        self.assertEqual(wide.sessions, 3)

    def test_low_quality_and_implausible_sessions_do_not_qualify(self) -> None:
        sessions = [
            session(5, 150),
            session(10, 153),
            session(15, 156, LOW),
            session(20, 400),  # 235 percent of the threshold
        ]
        self.assertIsNone(first_threshold_estimate(sessions, lthr_of(170.0), TODAY))

    def test_a_session_without_a_known_threshold_does_not_qualify(self) -> None:
        sessions = [session(5, 150), session(10, 153), session(15, 156)]
        known = {TODAY - timedelta(days=10): 170.0, TODAY - timedelta(days=15): 170.0}
        self.assertIsNone(first_threshold_estimate(sessions, known.get, TODAY))
        known[TODAY - timedelta(days=5)] = 170.0
        self.assertIsNotNone(first_threshold_estimate(sessions, known.get, TODAY))

    def test_five_agreeing_sessions_make_a_good_estimate(self) -> None:
        agreeing = [
            session(day, bpm)
            for day, bpm in ((2, 150), (6, 152), (9, 153), (12, 154), (20, 155))
        ]
        estimate = first_threshold_estimate(agreeing, lthr_of(170.0), TODAY)
        assert estimate is not None
        self.assertIs(estimate.quality, GOOD)
        wide = [*agreeing[:4], session(30, 120)]
        low = first_threshold_estimate(wide, lthr_of(170.0), TODAY)
        assert low is not None
        self.assertIs(low.quality, LOW)  # spread above five points

    def test_the_view_resolves_bpm_with_the_current_threshold_and_names_the_source(
        self,
    ) -> None:
        estimate = first_threshold_estimate(
            [session(5, 153), session(10, 153), session(15, 153)],
            lthr_of(170.0),
            TODAY,
        )
        view = estimate_view(estimate, 172.0)
        assert view is not None
        self.assertEqual(view["percent_lthr"], 90.0)
        self.assertEqual(view["bpm"], 155)  # 90 percent of 172 is 154.8
        self.assertEqual(view["quality"], "low")
        self.assertEqual(view["sessions"], 3)
        self.assertIn("kein Laborwert", view["source"])
        without_threshold = estimate_view(estimate, None)
        assert without_threshold is not None
        self.assertIsNone(without_threshold["bpm"])
        self.assertIsNone(estimate_view(None, 170.0))


class CapSourceTests(unittest.TestCase):
    def test_an_adopted_estimate_gives_the_estimated_cap_source(self) -> None:
        percents, source = cap_percents(90.0, True)
        self.assertEqual(source, SOURCE_ESTIMATED)
        self.assertEqual(percents["easy"], cap_percents(90.0)[0]["easy"])
        self.assertEqual(cap_percents(90.0)[1], SOURCE_MEASURED)
        self.assertEqual(cap_percents(None, True)[1], "default")
        self.assertEqual(effective_caps(90.0, True)["easy"]["source"], "estimated")

    def test_the_third_source_is_accepted_labelled_and_checked(self) -> None:
        self.assertEqual(SOURCES, ("default", "measured", "estimated"))
        cap = hr_cap(87.0, SOURCE_ESTIMATED)
        self.assertEqual(normalize_hr_cap(cap)["source"], "estimated")
        self.assertTrue(cap_label(cap, 170.0).endswith("geschätzt"))
        unit = {"sport": "run", "session_focus": "easy", "hr_cap": cap}
        mismatch = run_hr_cap.cap_problem(unit, 90.0)
        assert mismatch is not None
        self.assertEqual(mismatch["reason"], run_hr_cap.SOURCE_MISMATCH)
        # As the Coach writes it: without an origin (#4523).
        written = without_origin(effective_caps(90.0, True)["easy"])
        adopted = {**unit, "hr_cap": written}
        self.assertIsNone(run_hr_cap.cap_problem(adopted, 90.0, True))
        self.assertEqual(len(run_hr_cap.problems([adopted], 90.0, False)), 1)

    def test_the_profile_origin_decides_the_estimated_flag_and_the_coach_thresholds(
        self,
    ) -> None:
        stored = {
            FIRST_THRESHOLD_FIELD: "90",
            FIRST_THRESHOLD_ORIGIN_FIELD: "estimated",
        }
        self.assertTrue(first_threshold_estimated(stored))
        measured = {**stored, FIRST_THRESHOLD_ORIGIN_FIELD: "measured"}
        self.assertFalse(first_threshold_estimated(measured))
        self.assertFalse(
            first_threshold_estimated({FIRST_THRESHOLD_ORIGIN_FIELD: "estimated"})
        )
        metrics: dict[str, dict[str, Any]] = {
            "cycling_ftp_watts": {"value": None, "source": None},
            "max_hr_bpm": {"value": 190},
            "bike_threshold_hr_bpm": {"value": 170},
            "run_threshold_hr_bpm": {"value": 170},
        }
        thresholds = coach_thresholds(metrics, 90.0, True)
        self.assertEqual(thresholds["run_hr_caps"]["easy"]["source"], "estimated")
        # #4255: the adopted 129 bpm of a 167 bpm LTHR, its state, caps and rule.
        metrics["run_threshold_hr_bpm"] = {"value": 167}
        adopted = coach_thresholds(metrics, 129.0, True)
        self.assertEqual(
            {
                "lt1_bpm": 129,
                "lt1_pct": 77.2,
                "lt1": "adopted_estimate",
                "rule": "easy, endurance, long ≤ LT1 % LSHF = 77.2 %; "
                "recovery ≤ min(80, easy - 7) = 70.2 %",
            },
            adopted["run_hr_cap_basis"],
        )
        self.assertEqual(
            {
                "recovery": (70.2, 117),
                "easy": (77.2, 129),
                "endurance": (77.2, 129),
                "long": (77.2, 129),
            },
            {
                focus: (cap["percent_lthr"], cap["bpm"])
                for focus, cap in adopted["run_hr_caps"].items()
            },
        )
        measured = coach_thresholds(metrics, 129.0, False)["run_hr_cap_basis"]
        self.assertEqual("measured", measured["lt1"])
        self.assertEqual(
            {
                "lt1": "default",
                "rule": "no measured or adopted LT1: default "
                "recovery ≤80 %, easy ≤84 %, endurance ≤84 %, long ≤84 % LSHF",
            },
            coach_thresholds(metrics)["run_hr_cap_basis"],
        )
        # A stored LT1 that gives no cap keeps its adoption state.
        implausible = coach_thresholds(metrics, 200.0, True)["run_hr_cap_basis"]
        metrics["run_threshold_hr_bpm"] = {"value": None}
        no_lthr = coach_thresholds(metrics, 129.0, True)["run_hr_cap_basis"]
        self.assertEqual(
            {
                "lt1": "adopted_estimate",
                "lt1_bpm": 129,
                "rule": "stored LT1 gives no cap (no run LTHR or implausible): "
                "default recovery ≤80 %, easy ≤84 %, endurance ≤84 %, long ≤84 % LSHF",
            },
            no_lthr,
        )
        self.assertEqual({**no_lthr, "lt1_bpm": 200}, implausible)


def stream_set(
    activity_id, estimate=None, *, provider=ProviderId.GARMIN, hr_source=None
):
    return ActivityStreamSet(
        provider_activity_id=activity_id,
        provenance=Provenance(
            provider=provider,
            source_kind=SourceKind.PROVIDER_REPORTED,
            source_record_id=None,
            recorded_by=RecordingOrigin.GARMIN,
            retrieved_at=datetime(2026, 11, 9, 8, tzinfo=UTC),
            label=None,
        ),
        origin=ActivityDetailOrigin.FETCH,
        resolution=StreamResolution.FULL,
        channels={
            StreamChannel.TIME_S: (0.0, 1.0, 2.0),
            StreamChannel.HEART_RATE_BPM: (120.0, 121.0, 122.0),
        },
        dfa_alpha1=estimate,
        hr_source=hr_source,
    )


def result(bpm, quality=GOOD, windows=40):
    return ActivityDfaAlpha1(
        estimate_bpm=bpm,
        windows=windows,
        artifact_share=0.01,
        quality=quality,
        method=1,
    )


def open_database(case: Any) -> None:
    """Give ``case`` a temporary encrypted-schema database in ``case.manager``."""
    temporary = tempfile.TemporaryDirectory()
    case.addCleanup(temporary.cleanup)
    case.manager = DatabaseManager(
        Path(temporary.name) / "first.db", sqlite3, row_factory=row_factory
    )
    case.addCleanup(case.manager.close)
    with case.manager.unit_of_work() as db:
        initialize_schema(db)
    case.counter = 0


def add_session(db, activity_id, provider, record_id, day):
    db.execute(
        "INSERT INTO activity_sessions(activity_id, primary_provider, "
        "primary_provider_activity_id, started_at, local_date, created_at, "
        "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            activity_id,
            provider,
            record_id,
            f"{day}T07:00:00+00:00",
            day,
            STAMP,
            STAMP,
        ),
    )


def add_record(db, activity_id, provider, record_id, day, sport):
    db.execute(
        "INSERT INTO activity_records(provider, provider_activity_id, activity_id, "
        "state, mapper_version, source_kind, recorded_by, sport, environment, "
        "started_at, local_date, load_model, fetched_at, created_at, updated_at) "
        "VALUES (?, ?, ?, 'active', 1, 'provider_reported', ?, ?, 'outdoor', ?, ?, "
        "'unknown', ?, ?, ?)",
        (
            provider,
            record_id,
            activity_id,
            provider,
            sport,
            f"{day}T07:00:00+00:00",
            day,
            STAMP,
            STAMP,
            STAMP,
        ),
    )


def add_run(
    case: Any,
    days_ago,
    estimate,
    *,
    sport="run",
    provider="garmin",
    session=None,
    hr_source=None,
):
    """A live session with one record and a stream set holding ``estimate``."""
    case.counter += 1
    day = (TODAY - timedelta(days=days_ago)).isoformat()
    activity_id = session or f"act_{case.counter}"
    record_id = f"r{case.counter}"
    with case.manager.unit_of_work() as db:
        if session is None:
            add_session(db, activity_id, provider, record_id, day)
        add_record(db, activity_id, provider, record_id, day, sport)
        replace_detail_set(
            db,
            stream_set(
                record_id, estimate, provider=ProviderId(provider), hr_source=hr_source
            ),
            mapper_version=6,
            summary_sha256=None,
            now=STAMP,
        )
    return activity_id


class StoredEstimateTests(unittest.TestCase):
    manager: DatabaseManager
    counter: int

    def setUp(self) -> None:
        open_database(self)

    def test_the_estimate_round_trips_with_its_stream_set(self) -> None:
        add_run(self, 3, result(152.5))
        with self.manager.reader() as db:
            stored = detail_sets_for(db, "garmin", "r1")
            text = db.execute("SELECT dfa_alpha1 FROM activity_detail_sets").fetchone()[
                "dfa_alpha1"
            ]
        detail = stored[0].detail
        assert isinstance(detail, ActivityStreamSet)
        self.assertEqual(detail.dfa_alpha1, result(152.5))
        self.assertEqual(
            json.loads(text),
            {
                "estimate_bpm": 152.5,
                "windows": 40,
                "artifact_share": 0.01,
                "quality": "good",
                "method": 1,
            },
        )

    def test_a_set_without_an_estimate_stores_null_and_bad_text_reads_as_none(
        self,
    ) -> None:
        add_run(self, 3, None)
        with self.manager.reader() as db:
            row = db.execute("SELECT dfa_alpha1 FROM activity_detail_sets").fetchone()
        self.assertIsNone(row["dfa_alpha1"])
        for text in ("{}", '{"estimate_bpm": 5000}', '{"quality": "x"}', "[]"):
            self.assertIsNone(stored_dfa_alpha1(text), text)

    def test_the_series_round_trips_and_a_bad_series_keeps_the_estimate(self) -> None:
        # #3273: a method-3 row keeps its windows; a malformed series reads as an
        # empty one (not evaluated) and never drops the 0.75 result.
        window = DfaWindow(
            start_s=30.0, heart_rate_bpm=150.2, alpha1=0.81, artifact_share=0.0
        )
        add_run(self, 3, replace(result(152.5), method=3, series=(window,)))
        with self.manager.reader() as db:
            text = db.execute("SELECT dfa_alpha1 FROM activity_detail_sets").fetchone()[
                "dfa_alpha1"
            ]
        read = stored_dfa_alpha1(text)
        assert read is not None
        self.assertEqual(read.series, (window,))
        self.assertTrue(read.series_evaluated)
        for series in ('"x"', "[[1, 2]]", "[[0, 500, 1, 0]]", "[[0, 150, 1, 2]]"):
            item = {**json.loads(text), "series": json.loads(series)}
            broken = stored_dfa_alpha1(json.dumps(item))
            assert broken is not None, series
            self.assertEqual(broken.estimate_bpm, 152.5)
            self.assertEqual(broken.series, ())
            self.assertFalse(broken.series_evaluated)

    def test_a_series_only_row_reads_without_an_estimate_and_older_builds_skip_it(
        self,
    ) -> None:
        # A recording without a 0.75 crossing stores null estimate and quality:
        # this build reads its series; a build before method 3 required a number
        # for estimate_bpm and so reads the row as no result at all (rollback).
        window = DfaWindow(
            start_s=0.0, heart_rate_bpm=171.0, alpha1=0.48, artifact_share=0.0
        )
        add_run(
            self,
            3,
            ActivityDfaAlpha1(
                estimate_bpm=None,
                windows=1,
                artifact_share=0.0,
                quality=None,
                method=3,
                series=(window,),
            ),
        )
        with self.manager.reader() as db:
            text = db.execute("SELECT dfa_alpha1 FROM activity_detail_sets").fetchone()[
                "dfa_alpha1"
            ]
            rows = first_threshold_results(
                db, since=TODAY - timedelta(days=59), until=TODAY, sport=Sport.RUN
            )
        item = json.loads(text)
        self.assertIsNone(item["estimate_bpm"])
        self.assertIsNone(item["quality"])
        read = stored_dfa_alpha1(text)
        assert read is not None
        self.assertEqual(read.series, (window,))
        self.assertEqual(rows, [])  # the LT1 reader skips it

    def test_a_method_2_row_is_not_evaluated_and_still_counts_for_lt1(self) -> None:
        # Rows stored before #3273 have no series: "not evaluated", never "no
        # crossing"; their 0.75 estimate stays an LT1 input.
        add_run(self, 3, replace(result(150.0), method=2))
        with self.manager.reader() as db:
            rows = first_threshold_results(
                db, since=TODAY - timedelta(days=59), until=TODAY, sport=Sport.RUN
            )
        self.assertEqual([row.result.estimate_bpm for row in rows], [150.0])
        self.assertFalse(rows[0].result.series_evaluated)

    def test_diagnostics_count_chest_strap_runs_by_dfa_method(self) -> None:
        # #3273: counts only, chest-strap runs of the window; a ride, an optical
        # run and an older run stay out.
        window = DfaWindow(
            start_s=0.0, heart_rate_bpm=150.0, alpha1=0.8, artifact_share=0.0
        )
        strap = HeartRateSource.CHEST_STRAP
        add_run(
            self, 2, replace(result(150.0), method=3, series=(window,)), hr_source=strap
        )
        add_run(self, 3, replace(result(151.0), method=2), hr_source=strap)
        add_run(self, 4, None, hr_source=strap)
        add_run(self, 5, None, sport="ride", hr_source=strap)
        add_run(
            self, 6, replace(result(150.0), method=2), hr_source=HeartRateSource.OPTICAL
        )
        add_run(self, 70, replace(result(150.0), method=2), hr_source=strap)
        with self.manager.reader() as db:
            counts = activity_detail_store.dfa_series_counts(
                db, since=TODAY - timedelta(days=59)
            )
        self.assertEqual(
            counts,
            {
                "runs": 3,
                "with_series": 1,
                "unreadable_series": 0,
                "before_series": 1,
                "without_result": 1,
            },
        )

    def test_the_chest_strap_max_hr_ignores_optical_and_older_recordings(self) -> None:
        # #3920 C6: the highest max HR of a chest-strap recording since the day,
        # any sport; an optical recording and one before the window never count.
        strap = HeartRateSource.CHEST_STRAP
        for days_ago, bpm, source, sport in (
            (10, 188.0, strap, "run"),
            (20, 191.0, strap, "ride"),
            (5, 199.0, HeartRateSource.OPTICAL, "run"),
            (400, 195.0, strap, "run"),
        ):
            activity_id = add_run(self, days_ago, None, sport=sport, hr_source=source)
            with self.manager.unit_of_work() as db:
                db.execute(
                    "UPDATE activity_records SET details = ? WHERE activity_id = ?",
                    (json.dumps({"max_hr": bpm}), activity_id),
                )

        def read(since: date):
            with self.manager.reader() as db:
                return canonical_store.chest_strap_max_hr_row(
                    db, since=since.isoformat(), low=20.0, high=250.0
                )

        row = read(TODAY - timedelta(days=365))
        assert row is not None
        self.assertEqual(row["max_hr"], 191.0)
        self.assertEqual(row["local_date"], (TODAY - timedelta(days=20)).isoformat())
        self.assertIsNone(read(TODAY - timedelta(days=2)))

    def test_quality_ranks_before_the_series_within_a_session(self) -> None:
        # Fable review of #3279: a method-3 `low` record must not beat a method-2
        # `good` one of the same session; among equal quality the series wins.
        window = DfaWindow(
            start_s=0.0, heart_rate_bpm=150.0, alpha1=0.8, artifact_share=0.0
        )
        for quality, expected in ((LOW, 151.0), (GOOD, 149.0)):
            with self.subTest(quality=quality):
                open_database(self)
                shared = add_run(self, 4, replace(result(151.0, GOOD, 60), method=2))
                add_run(
                    self,
                    4,
                    replace(result(149.0, quality, 20), method=3, series=(window,)),
                    provider="wahoo",
                    session=shared,
                )
                with self.manager.reader() as db:
                    rows = first_threshold_results(
                        db,
                        since=TODAY - timedelta(days=59),
                        until=TODAY,
                        sport=Sport.RUN,
                    )
                self.assertEqual([row.result.estimate_bpm for row in rows], [expected])

    def test_a_series_only_record_leaves_the_session_its_method_2_estimate(
        self,
    ) -> None:
        window = DfaWindow(
            start_s=0.0, heart_rate_bpm=171.0, alpha1=0.48, artifact_share=0.0
        )
        shared = add_run(self, 4, replace(result(150.0, GOOD, 40), method=2))
        add_run(
            self,
            4,
            ActivityDfaAlpha1(
                estimate_bpm=None,
                windows=1,
                artifact_share=0.0,
                quality=None,
                method=3,
                series=(window,),
            ),
            provider="wahoo",
            session=shared,
        )
        with self.manager.reader() as db:
            rows = first_threshold_results(
                db, since=TODAY - timedelta(days=59), until=TODAY, sport=Sport.RUN
            )
        self.assertEqual(
            [(row.result.estimate_bpm, row.result.method) for row in rows], [(150.0, 2)]
        )

    def test_reader_returns_one_estimate_per_live_run_session_in_the_range(
        self,
    ) -> None:
        add_run(self, 3, result(150.0))
        shared = add_run(self, 8, result(151.0, LOW, 12))
        # The better record of the same session wins.
        add_run(self, 8, result(152.0, GOOD, 30), provider="wahoo", session=shared)
        add_run(self, 12, result(160.0), sport="ride")
        add_run(self, 70, result(140.0))
        add_run(self, 20, None)
        with self.manager.reader() as db:
            rows = first_threshold_results(
                db, since=TODAY - timedelta(days=59), until=TODAY, sport=Sport.RUN
            )
        self.assertEqual(
            [(row.day, row.result.estimate_bpm) for row in rows],
            [
                (TODAY - timedelta(days=8), 152.0),
                (TODAY - timedelta(days=3), 150.0),
            ],
        )

    def test_a_merged_duplicate_session_counts_once(self) -> None:
        primary = add_run(self, 5, result(150.0, GOOD, 30))
        duplicate = add_run(self, 5, result(151.0, GOOD, 31), provider="wahoo")
        with self.manager.unit_of_work() as db:
            db.execute(
                "UPDATE activity_sessions SET state = 'duplicate', merged_into = ? "
                "WHERE activity_id = ?",
                (primary, duplicate),
            )
        with self.manager.reader() as db:
            rows = first_threshold_results(
                db, since=TODAY - timedelta(days=59), until=TODAY, sport=Sport.RUN
            )
        self.assertEqual(
            [(row.session_id, row.result.estimate_bpm) for row in rows],
            [(primary, 151.0)],
        )


def threshold_change(case: Any) -> ThresholdChange:
    """The threshold change use case over ``case``'s database and LT1 store."""
    return ThresholdChange(
        case.manager,
        case.kv,
        zones=lambda: ZoneConfigurationService(
            case.manager,
            CanonicalTableReader(),
            lambda: STAMP,
            today=lambda: case.today,
            effective_zone=effective_zone_configuration,
        ),
        first_thresholds=lambda: case.lt1_store,
        thresholds_on=lambda _sport, _day: ZoneSettings(
            lthr=case.lthr, max_hr=case.max_hr
        ),
        today=lambda: case.today,
        easy_cap_bpm=lambda *_args: None,
        stale_runs=lambda _db: set(),
        export_fields=lambda _db: frozenset(),
        on_change=lambda: None,
    )


def profile_service(case: Any, run_lthr_on: Any = None) -> ProfileService:
    """A profile service over ``case``'s database whose LT1 edits go to
    ``case.lt1_store``, the dated LT1 store of today ``case.today`` (#4522); the
    thresholds in effect are ``case.lthr`` and ``case.max_hr``."""
    case.kv = getattr(case, "kv", None) or KeyValueRepository(lambda: STAMP)
    case.lthr = getattr(case, "lthr", 170.0)
    case.max_hr = getattr(case, "max_hr", 190.0)
    case.today = getattr(case, "today", TODAY)
    profile = ProfileService(
        case.manager,
        ProfileRepository(case.kv),
        case.kv,
        on_location_changed=lambda *args, **kwargs: None,
        mutation_coordinator=threading.RLock(),
        **({} if run_lthr_on is None else {"run_lthr_on": run_lthr_on}),
        first_thresholds=lambda: case.lt1_store,
        # An LT1 edit goes through the threshold change use case (#4524).
        threshold_change=lambda: threshold_change(case),
    )
    case.lt1_store = FirstThresholdStore(
        case.manager,
        lambda: STAMP,
        lambda: case.today,
        legacy=profile.legacy_first_threshold,
        zones_on=lambda _sport, _day: ZoneSettings(lthr=case.lthr, max_hr=case.max_hr),
    )
    return profile


def open_service(case: Any) -> None:
    """Give ``case`` a profile service and a first threshold service over its database."""
    case.profile = profile_service(case, lambda _day: case.lthr)
    case.service = FirstThresholdService(
        case.manager,
        case.profile,
        lambda: lambda _day: case.lthr,
        lambda: TODAY,
        lambda: threshold_change(case),
    )


def seed(case: Any, bpms=(150.0, 153.0, 156.0, 153.0)):
    for index, bpm in enumerate(bpms):
        add_run(case, 5 * (index + 1), result(bpm))


def history(case: Any, entity: str = "first_threshold"):
    with case.manager.reader() as db:
        return [
            json.loads(row["diff"])
            for row in db.execute(
                "SELECT diff FROM change_history WHERE entity_type = ? ORDER BY rowid",
                (entity,),
            )
        ]


class AdoptFlowTests(unittest.TestCase):
    manager: DatabaseManager
    counter: int
    kv: KeyValueRepository
    lthr: float
    max_hr: float
    today: date
    profile: ProfileService
    service: FirstThresholdService
    lt1_store: FirstThresholdStore

    def setUp(self) -> None:
        open_database(self)
        open_service(self)

    def test_the_profile_read_shows_the_estimate_and_changes_nothing(self) -> None:
        seed(self)
        view = self.service.estimate()
        assert view is not None
        self.assertEqual(
            (view["percent_lthr"], view["bpm"], view["sessions"], view["quality"]),
            (90.0, 153, 4, "low"),
        )
        self.assertEqual(self.profile.get()[FIRST_THRESHOLD_FIELD], "")
        self.assertEqual(history(self), [])

    def test_without_enough_sessions_there_is_nothing_to_show_or_adopt(self) -> None:
        seed(self, (150.0, 153.0))
        self.assertIsNone(self.service.estimate())
        with self.assertRaises(AppError) as raised:
            self.service.adopt({"percent_lthr": 90.0})
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(self.profile.get()[FIRST_THRESHOLD_FIELD], "")

    def test_adopting_stores_bpm_and_origin_with_a_change_receipt(self) -> None:
        # 90 % of today's threshold HR of 170 bpm is stored as 153 bpm (#3915).
        seed(self)
        outcome = self.service.adopt({"percent_lthr": 90.0})
        stored = self.profile.get()
        self.assertEqual(stored[FIRST_THRESHOLD_FIELD], "153")
        self.assertEqual(stored[FIRST_THRESHOLD_ORIGIN_FIELD], ORIGIN_ESTIMATED)
        self.assertEqual(outcome["profile"][FIRST_THRESHOLD_ORIGIN_FIELD], "estimated")
        # #4522: the run LT1 valid from today in the dated store, not the profile;
        # #4518: with the estimate's method and window (4 sessions in 60 days).
        (entry,) = history(self)
        self.assertEqual(
            {
                "date": "2026-11-09",
                "sport": "run",
                "value": 153.0,
                "origin": "estimated",
                "estimate": {
                    "method": "dfa_alpha1",
                    "sessions": "4",
                    "window_days": "60",
                },
            },
            {field: change["after"] for field, change in entry["fields"].items()},
        )
        # The threshold change's receipt, with one undo batch of that entry (#4518).
        receipt = outcome["threshold_receipt"]
        self.assertEqual(
            ("LT1 153 bpm", [], []),
            (receipt["text"], receipt["hints"], receipt["previews"]),
        )
        (change,) = receipt["changes"]
        self.assertEqual("first_threshold", change["entity_type"])
        with self.manager.reader() as db:
            (row,) = db.execute(
                "SELECT id FROM change_history WHERE entity_type = 'first_threshold'"
            ).fetchall()
        self.assertEqual(row["id"], change["id"])
        self.assertEqual([], history(self, "profile"))
        self.assertEqual(
            {"bpm": 153, "origin": "estimated", "valid_from": "2026-11-09"},
            self.lt1_store.in_effect()["run"],
        )
        self.assertTrue(first_threshold_estimated(stored))

    def test_an_adoption_checks_the_estimate_of_the_window_it_was_shown_for(
        self,
    ) -> None:
        # Four runs inside every window; two more, 65 and 70 days back, only in 12 weeks.
        seed(self)
        add_run(self, 65, result(144.0))
        add_run(self, 70, result(141.0))
        view = self.service.estimate()
        assert view is not None
        self.assertEqual((view["percent_lthr"], view["sessions"]), (90.0, 4))
        wide = self.service.estimate(84)
        assert wide is not None
        # 141, 144, 150, 153, 153 and 156 of 170 bpm: the two middle ones are 88.2 and 90.0.
        self.assertEqual((wide["percent_lthr"], wide["sessions"]), (89.1, 6))
        # Without a window the 60 days of the profile read apply: today's behaviour.
        for payload in (
            {"percent_lthr": 89.1},
            {"percent_lthr": 90.0, "window_weeks": 12},
        ):
            with self.subTest(payload), self.assertRaises(AppError) as raised:
                self.service.adopt(payload)
            self.assertEqual(raised.exception.status, 409)
        self.assertEqual(self.profile.get()[FIRST_THRESHOLD_FIELD], "")
        with self.assertRaises(AppError) as raised:
            self.service.adopt({"percent_lthr": 89.1, "window_weeks": 5})
        self.assertEqual(raised.exception.status, 400)
        # 89.1 percent of 170 bpm is 151 bpm; the estimate names its window and runs.
        self.assertTrue(
            self.service.adopt({"percent_lthr": 89.1, "window_weeks": 12})["adopted"]
        )
        self.assertEqual(self.profile.get()[FIRST_THRESHOLD_FIELD], "151")
        (entry,) = history(self)
        self.assertEqual(
            {"method": "dfa_alpha1", "sessions": "6", "window_days": "84"},
            entry["fields"]["estimate"]["after"],
        )

    def test_adopting_the_value_already_stored_writes_nothing(self) -> None:
        seed(self)
        first = self.service.adopt({"percent_lthr": 90.0})
        self.assertTrue(first["adopted"])
        entries = len(history(self))
        again = self.service.adopt({"percent_lthr": 90.0})
        self.assertFalse(again["adopted"])
        self.assertNotIn("threshold_receipt", again)
        self.assertEqual(again["profile"][FIRST_THRESHOLD_FIELD], "153")
        self.assertEqual(again["profile"][FIRST_THRESHOLD_ORIGIN_FIELD], "estimated")
        self.assertEqual(again["first_threshold_estimate"]["percent_lthr"], 90.0)
        self.assertEqual(len(history(self)), entries)
        # The shown value is checked and stored under the profile lock (#3956).
        lock = MagicMock(wraps=self.profile.mutation_coordinator)
        self.profile.mutation_coordinator = lock
        self.service.adopt({"percent_lthr": 90.0})
        lock.__enter__.assert_called()

    def test_a_stale_or_missing_shown_value_is_refused(self) -> None:
        seed(self)
        for payload in ({"percent_lthr": 89.0}, {}, {"percent_lthr": "x"}):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.service.adopt(payload)
            self.assertEqual(raised.exception.status, 409)
        with self.assertRaises(AppError):
            self.service.adopt([])
        self.assertEqual(history(self), [])

    def test_a_measured_value_is_replaced_only_when_the_request_says_so(self) -> None:
        seed(self)
        self.profile.patch({FIRST_THRESHOLD_FIELD: "145"})
        self.assertEqual(
            self.profile.get()[FIRST_THRESHOLD_ORIGIN_FIELD], ORIGIN_MEASURED
        )
        with self.assertRaises(AppError) as raised:
            self.service.adopt({"percent_lthr": 90.0})
        self.assertEqual(raised.exception.status, 409)
        self.assertEqual(self.profile.get()[FIRST_THRESHOLD_FIELD], "145")
        self.service.adopt({"percent_lthr": 90.0, "replace_measured": True})
        self.assertEqual(self.profile.get()[FIRST_THRESHOLD_FIELD], "153")
        # An adopted estimate needs no confirmation to be adopted again.
        add_run(self, 1, result(160.0))
        view = self.service.estimate()
        assert view is not None
        self.service.adopt({"percent_lthr": view["percent_lthr"]})
        stored = self.profile.get()
        self.assertEqual(stored[FIRST_THRESHOLD_ORIGIN_FIELD], ORIGIN_ESTIMATED)
        self.assertEqual(
            stored[FIRST_THRESHOLD_FIELD], f"{round(view['percent_lthr'] * 1.7)}"
        )

    def test_a_good_step_test_lt1_is_adopted_only_on_request(self) -> None:
        # #3833: the step test's 153 bpm is stored as bpm (#3915), as estimated.
        tests: dict[str, dict[str, Any]] = {
            "good": {"lt1": {"status": "ok", "heart_rate_bpm": 153, "quality": "good"}},
            "low": {"lt1": {"status": "ok", "heart_rate_bpm": 153, "quality": "low"}},
            "missing": {"lt1": {"status": "not_reached", "reason": "x"}},
        }
        self.assertEqual(self.profile.get()[FIRST_THRESHOLD_FIELD], "")
        for payload in (
            {"step_test": "low", "heart_rate_bpm": 153},
            {"step_test": "missing", "heart_rate_bpm": 153},
            {"step_test": "good", "heart_rate_bpm": 152},
            {"step_test": "unknown", "heart_rate_bpm": 153},
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.service.adopt(payload, tests.get(str(payload["step_test"])))
            self.assertEqual(raised.exception.status, 409)
        self.assertEqual(history(self), [])
        outcome = self.service.adopt(
            {"step_test": "good", "heart_rate_bpm": 153}, tests["good"]
        )
        self.assertTrue(outcome["adopted"])
        stored = self.profile.get()
        self.assertEqual(stored[FIRST_THRESHOLD_FIELD], "153")
        self.assertEqual(stored[FIRST_THRESHOLD_ORIGIN_FIELD], ORIGIN_ESTIMATED)
        (entry,) = history(self)
        self.assertEqual(
            {"method": "step_test", "activity_id": "good"},
            entry["fields"]["estimate"]["after"],
        )
        self.assertEqual(
            ("LT1 153 bpm", 1),
            (
                outcome["threshold_receipt"]["text"],
                len(outcome["threshold_receipt"]["changes"]),
            ),
        )

    def test_a_manual_entry_or_edit_resets_the_origin_to_measured(self) -> None:
        seed(self)
        self.service.adopt({"percent_lthr": 90.0})
        self.profile.patch({FIRST_THRESHOLD_FIELD: "144"})  # stored as entered
        stored = self.profile.get()
        self.assertEqual(stored[FIRST_THRESHOLD_FIELD], "144")
        self.assertEqual(stored[FIRST_THRESHOLD_ORIGIN_FIELD], ORIGIN_MEASURED)
        self.service.adopt({"percent_lthr": 90.0, "replace_measured": True})
        self.profile.patch({FIRST_THRESHOLD_FIELD: "150"})
        self.assertEqual(
            self.profile.get()[FIRST_THRESHOLD_ORIGIN_FIELD], ORIGIN_MEASURED
        )
        self.service.adopt({"percent_lthr": 90.0, "replace_measured": True})
        self.profile.patch({"name": "Ada"})  # other edits keep the origin
        self.assertEqual(
            self.profile.get()[FIRST_THRESHOLD_ORIGIN_FIELD], ORIGIN_ESTIMATED
        )
        self.profile.patch({FIRST_THRESHOLD_FIELD: ""})
        self.assertEqual(self.profile.get()[FIRST_THRESHOLD_ORIGIN_FIELD], "")

    def test_a_full_replacement_without_the_origin_keeps_it(self) -> None:
        seed(self)
        self.service.adopt({"percent_lthr": 90.0})
        replacement = {
            key: value
            for key, value in self.profile.get().items()
            if key != FIRST_THRESHOLD_ORIGIN_FIELD
        }
        self.profile.save({**replacement, "name": "Ada"})
        stored = self.profile.get()
        self.assertEqual(stored["name"], "Ada")
        self.assertEqual(stored[FIRST_THRESHOLD_ORIGIN_FIELD], ORIGIN_ESTIMATED)

    def test_a_profile_stored_before_the_origin_existed_reads_as_measured(self) -> None:
        with self.manager.unit_of_work() as db:
            self.kv.set(db, "profile", json.dumps({FIRST_THRESHOLD_FIELD: "150"}))
        stored = self.profile.get()
        self.assertEqual(stored[FIRST_THRESHOLD_ORIGIN_FIELD], ORIGIN_MEASURED)
        self.assertFalse(first_threshold_estimated(stored))

    def test_the_lt1_of_a_day_is_the_latest_dated_value_up_to_it(self) -> None:
        # #4522: the profile's 150 bpm holds every day until a dated value; an
        # edit on 11-09 holds from that day, a clear on 11-12 ends it, and the
        # ride has only the own value it was given on 11-12.
        run, ride = Sport.RUN, Sport.RIDE
        with self.manager.unit_of_work() as db:
            self.kv.set(db, "profile", json.dumps({FIRST_THRESHOLD_FIELD: "150"}))
        self.profile.patch({FIRST_THRESHOLD_FIELD: "145"})
        self.today = date(2026, 11, 12)
        self.lt1_store.save(ride, 140.0, ORIGIN_MEASURED)
        self.lt1_store.save(run, None, "")
        dated = self.lt1_store.dated()
        self.assertEqual(
            [
                FirstThreshold(150.0, "measured", None),
                FirstThreshold(145.0, "measured", date(2026, 11, 9)),
                FirstThreshold(145.0, "measured", date(2026, 11, 9)),
                FirstThreshold(None, "", date(2026, 11, 12)),
            ],
            [
                dated.on(run, day)
                for day in (
                    date(2026, 11, 8),
                    date(2026, 11, 9),
                    date(2026, 11, 11),
                    date(2026, 11, 13),
                )
            ],
        )
        self.assertEqual(
            (None, 140.0),
            (dated.bpm_on(ride, date(2026, 11, 11)), dated.bpm_on(ride, self.today)),
        )
        # The profile shows the latest run value; its own stored 150 stays.
        self.assertEqual(("", ""), tuple(self.profile.get()[key] for key in LT1_FIELDS))
        with self.manager.reader() as db:
            raw = json.loads(self.kv.get(db, "profile") or "{}")
        self.assertEqual("150", raw[FIRST_THRESHOLD_FIELD])
        self.assertEqual(
            {"run": {"bpm": None, "origin": "", "valid_from": "2026-11-12"},
             "ride": {"bpm": 140, "origin": "measured", "valid_from": "2026-11-12"}},
            self.lt1_store.in_effect(),
        )  # fmt: skip

    def test_an_lt1_write_is_checked_against_the_thresholds_in_effect(self) -> None:
        # #4522, worked values with an LSHF of 170 and a maximum of 190 bpm.
        for bpm, message in (
            ("170", "Die erste Schwelle muss unter der LSHF (170 bpm) liegen."),
            ("185", "Die erste Schwelle muss unter der LSHF (170 bpm) liegen."),
        ):
            with self.subTest(bpm=bpm), self.assertRaises(AppError) as raised:
                self.profile.patch({FIRST_THRESHOLD_FIELD: bpm})
            self.assertEqual(
                (400, message), (raised.exception.status, str(raised.exception))
            )
        self.lthr, self.max_hr = 0.0, 150.0
        with self.assertRaises(AppError) as raised:
            self.profile.patch({FIRST_THRESHOLD_FIELD: "150"})
        self.assertEqual(
            "Die erste Schwelle muss unter der maximalen Herzfrequenz (150 bpm) liegen.",
            str(raised.exception),
        )
        self.assertEqual([], history(self))
        # 120 of 170 bpm is 71 %: stored, with a hint; 150 bpm (88 %) without.
        self.lthr, self.max_hr = 170.0, 190.0
        saved = self.profile.patch({FIRST_THRESHOLD_FIELD: "120"})
        self.assertEqual(
            "Die erste Schwelle liegt bei 71 % der LSHF; üblich sind 75 bis 95 %.",
            saved[FIRST_THRESHOLD_HINT_FIELD],
        )
        self.assertTrue(all(isinstance(value, str) for value in saved.values()))
        saved = self.profile.patch({FIRST_THRESHOLD_FIELD: "150"})
        self.assertNotIn(FIRST_THRESHOLD_HINT_FIELD, saved)
        self.assertEqual(("150", "measured"), tuple(saved[key] for key in LT1_FIELDS))
        # A later threshold HR at or below the LT1 in effect is refused.
        zones = ZoneConfigurationService(
            self.manager,
            CanonicalTableReader(),
            lambda: STAMP,
            today=lambda: TODAY,
            effective_zone=effective_zone_configuration,
            first_threshold_check=self.lt1_store.check_threshold,
        )
        payload = {"sport": "run", "metric": "heart_rate",
                   "percent_limits": [80, 90, 100, 105], "maximum": 190}  # fmt: skip
        with self.assertRaises(AppError) as raised:
            zones.save({**payload, "threshold": 150})
        self.assertEqual(
            "Die LSHF muss über der ersten Schwelle (150 bpm) liegen.",
            str(raised.exception),
        )
        self.assertEqual(
            151, zones.save({**payload, "threshold": 151})["configuration"]["threshold"]
        )
        # A ride without its own LT1 has nothing to check against.
        zones.save({**payload, "sport": "ride", "threshold": 140})
        # The check covers the whole span a configuration holds: the ride's
        # own LT1 is 140 bpm from 10-01 and 155 bpm from 11-05.
        for day, ride_bpm in ((date(2026, 10, 1), 140.0), (date(2026, 11, 5), 155.0)):
            self.today = day
            self.lt1_store.save(Sport.RIDE, ride_bpm, ORIGIN_MEASURED)
        self.today = TODAY
        ride = {**payload, "sport": "ride"}
        for name, change, refused in (
            # 11-01 onward, nothing later: 150 bpm would govern days under 155.
            ("past start, open", {"threshold": 150, "valid_from": "2026-11-01"}, 155),
            ("next value from 11-05", {"threshold": 170, "valid_from": "2026-11-05"}, None),
            # The beginning up to 11-05 only meets 140 bpm, not today's 155.
            ("from the beginning", {"threshold": 150, "from_beginning": True}, None),
            ("past start, closed", {"threshold": 150, "valid_from": "2026-11-01"}, None),
        ):  # fmt: skip
            with self.subTest(name):
                if refused is None:
                    zones.save({**ride, **change})
                    continue
                with self.assertRaises(AppError) as raised:
                    zones.save({**ride, **change})
                self.assertEqual(
                    f"Die LSHF muss über der ersten Schwelle ({refused} bpm) liegen.",
                    str(raised.exception),
                )

    def test_a_row_dated_after_today_never_overrides_a_later_edit(self) -> None:
        # After a move west "today" is a day earlier than the latest row's day.
        self.today = date(2026, 11, 10)
        self.profile.patch({FIRST_THRESHOLD_FIELD: "145"})
        # Until a save retires it, the profile shows the row in effect, not
        # the one dated after today (Gitar, #4541).
        with self.manager.reader() as db:
            self.assertIsNone(shown_run(db, date(2026, 11, 9)))
            self.assertEqual(
                {"first_threshold_hr": "145", "first_threshold_origin": "measured"},
                shown_run(db, date(2026, 11, 10)),
            )
        self.today = TODAY
        saved = self.profile.patch({FIRST_THRESHOLD_FIELD: "150"})
        self.assertEqual("150", saved[FIRST_THRESHOLD_FIELD])
        self.assertEqual(
            150.0, self.lt1_store.dated().bpm_on(Sport.RUN, date(2026, 11, 10))
        )
        with self.manager.reader() as db:
            actions = [
                (row["entity_id"], row["action"])
                for row in db.execute(
                    "SELECT entity_id, action FROM change_history "
                    "WHERE entity_type = 'first_threshold' ORDER BY rowid"
                )
            ]
        self.assertEqual(
            [
                ("run:2026-11-10", "create"),
                ("run:2026-11-10", "delete"),
                ("run:2026-11-09", "create"),
            ],
            actions,
        )

    def test_the_profile_lt1_is_copied_once_as_valid_from_the_beginning(self) -> None:
        # Athlete decision D-a (2026-12-04, #4522): stamped, recorded, once.
        with self.manager.unit_of_work() as db:
            self.kv.set(
                db,
                "profile",
                json.dumps(
                    {
                        FIRST_THRESHOLD_FIELD: "150",
                        FIRST_THRESHOLD_ORIGIN_FIELD: "estimated",
                    }
                ),
            )
        stage = FirstThresholdSeed(
            key_values=self.kv,
            store=lambda: self.lt1_store,
            legacy=self.profile.legacy_first_threshold,
            clock=lambda: STAMP,
        )
        with self.manager.unit_of_work() as db:
            report = stage.run_batch(db)
            rows = db.execute(
                "SELECT entity_id, source, action FROM change_history "
                "WHERE entity_type = 'first_threshold'"
            ).fetchall()
            state = stage.state(db)
        self.assertEqual((1, True), (report.items, report.done))
        self.assertEqual(
            [("run:0001-01-01", "system:#4522", "create")],
            [(row["entity_id"], row["source"], row["action"]) for row in rows],
        )
        self.assertEqual(("complete", True), (state["status"], state["stored"]))
        self.assertEqual(
            FirstThreshold(150.0, "estimated", date(1, 1, 1)),
            self.lt1_store.dated().on(Sport.RUN, date(2000, 1, 1)),
        )
        # Never again, whatever the profile holds now.
        with self.manager.unit_of_work() as db:
            self.kv.set(db, "profile", json.dumps({FIRST_THRESHOLD_FIELD: "160"}))
            again = stage.run_batch(db)
        self.assertEqual(0, again.items)
        self.assertEqual(150.0, self.lt1_store.dated().bpm_on(Sport.RUN, TODAY))
        self.assertEqual(1, len(history(self)))

    def test_without_a_profile_lt1_the_copy_stores_nothing(self) -> None:
        stage = FirstThresholdSeed(
            key_values=self.kv,
            store=lambda: self.lt1_store,
            legacy=self.profile.legacy_first_threshold,
            clock=lambda: STAMP,
        )
        with self.manager.unit_of_work() as db:
            self.assertEqual(0, stage.run_batch(db).items)
            self.assertEqual(
                ("complete", False),
                tuple(stage.state(db)[key] for key in ("status", "stored")),
            )
        self.assertEqual([], history(self))

    def test_the_profile_put_route_stores_the_run_lt1_from_today(self) -> None:
        # The current UI field (PUT /api/profile with the changed fields) keeps
        # working until the editor of P4: every returned field is a string.
        routes = AthletePutRoutes(lambda: self.profile, lambda: self.manager)
        handler = Mock()
        handler.read_json.return_value = {FIRST_THRESHOLD_FIELD: "152", "name": "Ada"}
        self.assertTrue(dispatch_route(routes, handler, "/api/profile", method="PUT"))
        status, sent = handler.send_json.call_args.args
        self.assertEqual(200, status)
        self.assertTrue(all(isinstance(value, str) for value in sent.values()))
        self.assertEqual(
            ("152", "measured", "Ada"),
            (
                sent[FIRST_THRESHOLD_FIELD],
                sent[FIRST_THRESHOLD_ORIGIN_FIELD],
                sent["name"],
            ),
        )
        self.assertEqual(
            FirstThreshold(152.0, "measured", TODAY),
            self.lt1_store.dated().on(Sport.RUN, TODAY),
        )

    def test_undoing_an_lt1_edit_puts_the_day_back(self) -> None:
        with self.manager.unit_of_work() as db:
            self.kv.set(db, "profile", json.dumps({FIRST_THRESHOLD_FIELD: "150"}))
        self.profile.patch({FIRST_THRESHOLD_FIELD: "145"})
        self.profile.patch({FIRST_THRESHOLD_FIELD: "140"})
        with self.manager.reader() as db:
            changes = [
                {"id": row["id"], "after_hash": row["after_hash"]}
                for row in db.execute(
                    "SELECT id, after_hash FROM change_history "
                    "WHERE entity_type = 'first_threshold' ORDER BY rowid"
                )
            ]
        services = {"first_threshold": self.lt1_store}
        unused: Any = None
        undo = HistoryUndoService(
            self.manager,
            ChangeHistoryService(self.manager, unused, record_services=services),
            *(unused,) * 6,
            record_services=services,
            profile_mutation_coordinator=threading.RLock(),
        )
        with self.manager.unit_of_work() as db:
            undo.apply_many(db, changes[1:])
        self.assertEqual("145", self.profile.get()[FIRST_THRESHOLD_FIELD])
        with self.manager.unit_of_work() as db:
            undo.apply_many(db, changes[:1])
        # No dated value is left: the profile's own value holds again.
        self.assertEqual("150", self.profile.get()[FIRST_THRESHOLD_FIELD])
        self.assertEqual(
            FirstThreshold(150.0, "measured", None),
            self.lt1_store.dated().on(Sport.RUN, TODAY),
        )
        # Undoing a clear puts the cleared value back.
        self.profile.patch({FIRST_THRESHOLD_FIELD: "145"})
        self.profile.patch({FIRST_THRESHOLD_FIELD: ""})
        self.assertEqual("", self.profile.get()[FIRST_THRESHOLD_FIELD])
        with self.manager.reader() as db:
            row = db.execute(
                "SELECT id, after_hash FROM change_history WHERE entity_type = "
                "'first_threshold' AND action = 'update' ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        with self.manager.unit_of_work() as db:
            undo.apply_many(db, [{"id": row["id"], "after_hash": row["after_hash"]}])
        self.assertEqual(
            FirstThreshold(145.0, "measured", TODAY),
            self.lt1_store.dated().on(Sport.RUN, TODAY),
        )

    def test_a_percent_stored_before_the_bpm_field_reads_in_bpm_until_a_save(
        self,
    ) -> None:
        # #3915: 90 % with the threshold HR of the day the percent was last
        # changed (160 bpm on 2026-10-01) is 144 bpm; the read writes nothing.
        profile = profile_service(
            self, lambda day: 160.0 if day == date(2026, 10, 1) else 170.0
        )
        legacy = {
            "first_threshold_pct": "90",
            FIRST_THRESHOLD_ORIGIN_FIELD: "estimated",
        }
        with self.manager.unit_of_work() as db:
            self.kv.set(db, "profile", json.dumps(legacy))
        stored = profile.get()
        # Without a change-history entry the threshold HR of today applies.
        self.assertEqual(stored[FIRST_THRESHOLD_FIELD], "153")
        with self.manager.unit_of_work() as db:
            db.execute(
                "INSERT INTO change_history(id, entity_type, entity_id, action, "
                "source, created_at, before_hash, after_hash, diff) "
                "VALUES ('h1', 'profile', 'profile', 'update', 'local', "
                "'2026-10-01T08:00:00+00:00', 'a', 'b', ?)",
                (
                    json.dumps(
                        {
                            "fields": {
                                "first_threshold_pct": {"before": "", "after": "90"}
                            }
                        }
                    ),
                ),
            )
        stored = profile.get()
        self.assertEqual(stored[FIRST_THRESHOLD_FIELD], "144")
        self.assertEqual(stored[FIRST_THRESHOLD_ORIGIN_FIELD], ORIGIN_ESTIMATED)
        self.assertNotIn("first_threshold_pct", stored)
        with self.manager.reader() as db:
            raw = json.loads(self.kv.get(db, "profile") or "{}")
        self.assertEqual(raw, legacy)
        # Since #4522 a save keeps the stored LT1 fields as they are: legacy.
        profile.patch({"name": "Ada"})
        with self.manager.reader() as db:
            raw = json.loads(self.kv.get(db, "profile") or "{}")
        self.assertEqual(
            {**legacy, "name": "Ada"}, {key: raw[key] for key in (*legacy, "name")}
        )
        self.assertEqual("", raw[FIRST_THRESHOLD_FIELD])
        self.assertEqual("144", profile.get()[FIRST_THRESHOLD_FIELD])
        # Without any threshold HR the percent gives no value.
        blind = profile_service(self)
        with self.manager.unit_of_work() as db:
            self.kv.set(db, "profile", json.dumps(legacy))
        self.assertEqual(blind.get()[FIRST_THRESHOLD_FIELD], "")


class LegacyPercentTests(unittest.TestCase):
    """A profile stored before #3915 reads in bpm; since #4522 no save rewrites it."""

    manager: DatabaseManager
    counter: int
    kv: KeyValueRepository
    lthr: float
    profile: ProfileService
    service: FirstThresholdService
    lt1_store: FirstThresholdStore

    def setUp(self) -> None:
        open_database(self)
        open_service(self)

    def profile_service(self, run_lthr_on: Any) -> ProfileService:
        return profile_service(self, run_lthr_on)

    def store(self, profile: dict[str, Any]) -> None:
        with self.manager.unit_of_work() as db:
            self.kv.set(db, "profile", json.dumps(profile))

    def raw(self) -> dict[str, Any]:
        with self.manager.reader() as db:
            return json.loads(self.kv.get(db, "profile") or "{}")

    def test_the_threshold_lookup_reading_the_profile_never_recurses(self) -> None:
        # The run threshold lookup reads the athlete's local date, which reads
        # the profile again (the real wiring); the inner read sees no LT1.
        inner: list[str] = []

        def run_lthr_on(_day: Any) -> float:
            inner.append(service.get()[FIRST_THRESHOLD_FIELD])
            return 170.0

        service = self.profile_service(run_lthr_on)
        self.store(
            {"first_threshold_pct": "90", FIRST_THRESHOLD_ORIGIN_FIELD: "measured"}
        )
        self.assertEqual("153", service.get()[FIRST_THRESHOLD_FIELD])
        self.assertEqual([""], inner)

    def test_without_a_threshold_hr_the_percent_survives_an_unrelated_save(
        self,
    ) -> None:
        service = self.profile_service(lambda _day: None)
        self.store(
            {"first_threshold_pct": "88", FIRST_THRESHOLD_ORIGIN_FIELD: "measured"}
        )
        self.assertEqual("", service.get()[FIRST_THRESHOLD_FIELD])
        service.patch({"name": "Ada"})
        raw = self.raw()
        self.assertEqual(
            ("Ada", "88", "measured"),
            (
                raw["name"],
                raw["first_threshold_pct"],
                raw[FIRST_THRESHOLD_ORIGIN_FIELD],
            ),
        )
        # Once a threshold HR is known the read gives the bpm; a save keeps the
        # stored percent as it is (#4522).
        known = self.profile_service(lambda _day: 170.0)
        self.assertEqual("150", known.get()[FIRST_THRESHOLD_FIELD])
        known.patch({"name": "Ada B."})
        raw = self.raw()
        self.assertEqual(
            ("", "88"), (raw[FIRST_THRESHOLD_FIELD], raw["first_threshold_pct"])
        )
        self.assertEqual("150", known.get()[FIRST_THRESHOLD_FIELD])

    def test_a_save_that_keeps_the_percent_stays_undoable(self) -> None:
        service = self.profile_service(lambda _day: None)
        self.store(
            {"first_threshold_pct": "88", FIRST_THRESHOLD_ORIGIN_FIELD: "measured"}
        )
        service.patch({"name": "Ada"})
        with self.manager.unit_of_work() as db:
            row = db.execute(
                "SELECT after_hash FROM change_history WHERE entity_type='profile' "
                "ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        current = change_history.audit_projection("profile", audit_view(self.raw()))
        self.assertIn(
            row["after_hash"], change_history.accepted_audit_hashes("profile", current)
        )

    def test_clearing_a_legacy_derived_bpm_clears_it_from_today(self) -> None:
        # #4522: the clear is a dated row; the stored percent stays for the days before.
        service = self.profile_service(lambda _day: 170.0)
        self.store(
            {"first_threshold_pct": "88", FIRST_THRESHOLD_ORIGIN_FIELD: "measured"}
        )
        self.assertEqual("150", service.get()[FIRST_THRESHOLD_FIELD])
        service.patch({FIRST_THRESHOLD_FIELD: ""})
        self.assertEqual("88", self.raw()["first_threshold_pct"])
        self.assertEqual("", service.get()[FIRST_THRESHOLD_FIELD])
        dated = self.lt1_store.dated()
        self.assertIsNone(dated.bpm_on(Sport.RUN, TODAY))
        self.assertEqual(150.0, dated.bpm_on(Sport.RUN, TODAY - timedelta(days=1)))

    def test_rows_recorded_before_the_bpm_field_still_match_for_undo(self) -> None:
        stored = {
            "first_threshold_pct": "88",
            FIRST_THRESHOLD_ORIGIN_FIELD: "measured",
            "name": "Ada",
        }
        # How a pre-#3915 save projected this profile (no bpm field yet).
        old = normalize_profile({**stored, FIRST_THRESHOLD_FIELD: ""})
        old.pop(FIRST_THRESHOLD_FIELD)
        # Nor the fields added later, such as the planned bedtime (#4802).
        old.pop("planned_bedtime")
        old["first_threshold_pct"] = "88"
        old[FIRST_THRESHOLD_ORIGIN_FIELD] = "measured"
        recorded = change_history.audit_hash(
            change_history.audit_projection("profile", old)
        )
        current = change_history.audit_projection("profile", audit_view(stored))
        self.assertIn(
            recorded, change_history.accepted_audit_hashes("profile", current)
        )

    def test_no_profile_save_or_restore_rewrites_the_first_threshold(self) -> None:
        # #4522: a whole-profile save (a cached client, the Coach) and the undo
        # of an old profile change carry the stored LT1 fields over unchanged.
        service = self.profile_service(lambda _day: 170.0)
        self.store(
            {
                FIRST_THRESHOLD_FIELD: "150",
                FIRST_THRESHOLD_ORIGIN_FIELD: "measured",
                "name": "Ada",
            }
        )
        service.save(
            {
                **service.get(),
                FIRST_THRESHOLD_FIELD: "120",
                FIRST_THRESHOLD_ORIGIN_FIELD: "estimated",
                "first_threshold_pct": "70",
                "name": "Bea",
            }
        )
        same_lt1 = {
            FIRST_THRESHOLD_FIELD: "150",
            FIRST_THRESHOLD_ORIGIN_FIELD: "measured",
        }
        with self.manager.unit_of_work() as db:
            restored = service.restore_in_transaction(
                db, service.get_from_db(db), {**same_lt1, "name": "Cleo"}
            )
        raw = self.raw()
        self.assertEqual(
            ("Cleo", "150", "measured"),
            (
                raw["name"],
                raw[FIRST_THRESHOLD_FIELD],
                raw[FIRST_THRESHOLD_ORIGIN_FIELD],
            ),
        )
        self.assertNotIn("first_threshold_pct", raw)
        self.assertEqual("150", restored[FIRST_THRESHOLD_FIELD])
        # A PATCH that resends the shown value stores no dated LT1 either.
        saved = service.patch({FIRST_THRESHOLD_FIELD: "150", "name": "Dana"})
        self.assertEqual(("150", "Dana"), (saved[FIRST_THRESHOLD_FIELD], saved["name"]))
        self.assertEqual([], history(self))
        # Undoing a row from before #4522 that changed the LT1 really puts the
        # recorded 175 bpm back, as the run LT1 from today and unchecked (it is
        # above today's LSHF of 170 bpm); the profile's own fields stay.
        with self.manager.unit_of_work() as db:
            service.restore_in_transaction(
                db,
                service.get_from_db(db),
                {
                    FIRST_THRESHOLD_FIELD: "175",
                    FIRST_THRESHOLD_ORIGIN_FIELD: "measured",
                    "name": "Eve",
                },
            )
        self.assertEqual(
            ("150", "Eve"), (self.raw()[FIRST_THRESHOLD_FIELD], self.raw()["name"])
        )
        self.assertEqual(
            FirstThreshold(175.0, "measured", TODAY),
            self.lt1_store.dated().on(Sport.RUN, TODAY),
        )
        self.assertEqual("175", service.get()[FIRST_THRESHOLD_FIELD])
        self.assertEqual(1, len(history(self)))
        # Undoing a row that did not touch the LT1 (a name edit, a creation)
        # leaves the LT1 in effect alone: a history target names changed fields only.
        for target in ({"name": "Fay"}, None):
            with self.subTest(target=target), self.manager.unit_of_work() as db:
                service.restore_in_transaction(db, service.get_from_db(db), target)
            self.assertEqual(
                FirstThreshold(175.0, "measured", TODAY),
                self.lt1_store.dated().on(Sport.RUN, TODAY),
            )
            self.assertEqual(1, len(history(self)))

    def test_an_implausible_share_keeps_the_stand_in(self) -> None:
        self.assertEqual(0.9, own_lt1_share(153.0, 170.0))
        for bpm, lthr in (
            (150.0, 148.0),
            (150.0, 150.0),
            (60.0, 170.0),
            (None, 170.0),
            (150.0, None),
        ):
            with self.subTest(bpm=bpm, lthr=lthr):
                self.assertIsNone(own_lt1_share(bpm, lthr))


class ProfileReadTests(unittest.TestCase):
    def read(self, service):
        handler = Mock()
        profile = Mock()
        profile.get.return_value = {"name": "Test Athlete"}
        competitions = Mock()
        competitions.list.return_value = []
        routes = AthleteGetRoutes(
            lambda: Mock(),
            lambda: profile,
            lambda: competitions,
            lambda: Mock(),
            first_threshold_service=service,
        )
        self.assertTrue(dispatch_route(routes, handler, "/api/profile"))
        return handler.send_json.call_args.args[1]

    def test_the_profile_read_carries_the_estimate_or_null(self) -> None:
        estimate = {"percent_lthr": 90.0, "sessions": 4, "quality": "low"}
        service = Mock()
        service.estimate.return_value = estimate
        self.assertEqual(
            self.read(lambda: service)["first_threshold_estimate"], estimate
        )
        service.estimate.return_value = None
        self.assertIsNone(self.read(lambda: service)["first_threshold_estimate"])

    def test_a_failing_estimate_never_fails_the_profile_read(self) -> None:
        service = Mock()
        service.estimate.side_effect = RuntimeError("synthetic failure")
        payload = self.read(lambda: service)
        self.assertIsNone(payload["first_threshold_estimate"])
        self.assertEqual(payload["profile"], {"name": "Test Athlete"})


class RouteTests(unittest.TestCase):
    def test_the_route_adopts_through_the_service_under_the_profile_lock(self) -> None:
        # The service takes the profile lock (#3956), so the route and the
        # Coach share it; the route reads a step test before calling it.
        service = Mock()
        service.adopt.return_value = {"profile": {}, "first_threshold_estimate": None}
        step_test = Mock()
        routes = FirstThresholdPostRoutes(lambda: service, step_test=step_test)
        handler = Mock()
        handler.read_json.return_value = {"percent_lthr": 90.0}
        self.assertTrue(dispatch_route(routes, handler, ADOPT_PATH, method="POST"))
        service.adopt.assert_called_once_with({"percent_lthr": 90.0}, None)
        step_test.assert_not_called()
        handler.send_json.assert_called_once_with(
            200, {"profile": {}, "first_threshold_estimate": None}
        )
        # A step test's detail read (#3833) runs before the profile lock is taken.
        events: list[str] = []

        def adopt(*_args: Any) -> dict[str, Any]:
            events.append("lock")
            return {}

        service.adopt.side_effect = adopt

        def read(activity_id: str) -> dict[str, str]:
            events.append("read")
            return {"read": activity_id}

        step_test.side_effect = read
        handler.read_json.return_value = {"step_test": "act_1", "heart_rate_bpm": 152}
        service.adopt.reset_mock()
        dispatch_route(routes, handler, ADOPT_PATH, method="POST")
        service.adopt.assert_called_once_with(
            {"step_test": "act_1", "heart_rate_bpm": 152}, {"read": "act_1"}
        )
        self.assertEqual(events, ["read", "lock"])
        self.assertFalse(dispatch_route(routes, handler, "/api/profile", method="POST"))


class CoachVisibilityTests(unittest.TestCase):
    def test_the_coach_sees_the_estimate_with_quality_count_and_source(self) -> None:
        estimate = {
            "percent_lthr": 90.0,
            "bpm": 153,
            "sessions": 4,
            "quality": "low",
            "from": "2026-10-10",
            "to": "2026-11-04",
            "spread_pct": 3.6,
            "source": "Schätzung aus Brustgurt-RR-Intervallen (DFA-α1), kein Laborwert",
        }
        performance = Mock()
        performance.current_performance.return_value = {"ftp": 260}

        def current(read):
            return CoachStructuredContextService(
                Mock(),
                Mock(),
                Mock(),
                Mock(),
                performance,
                first_threshold_estimate=read,
            )._current_performance(None)

        seen = current(lambda: estimate)["first_threshold_estimate"]
        self.assertEqual(seen, estimate)
        self.assertLessEqual({"quality", "sessions", "source"}, set(seen))
        self.assertNotIn("first_threshold_estimate", current(lambda: None))

        def failing():
            raise RuntimeError("synthetic failure")

        self.assertNotIn("first_threshold_estimate", current(failing))

    def test_no_coach_tool_writes_the_first_threshold_or_adopts_the_estimate(
        self,
    ) -> None:
        self.assertLessEqual(
            {FIRST_THRESHOLD_FIELD, FIRST_THRESHOLD_ORIGIN_FIELD},
            COACH_READ_ONLY_FIELDS,
        )
        serialized = json.dumps(
            tool_schemas.build_structured_tool_schemas(
                default_profile=DEFAULT_PROFILE,
                checkin_text_limits={},
                checkin_score_fields=(),
                training_change_limit=5,
                library_bulk_max_entries=5,
                training_plan_statuses=("active",),
            ),
            default=str,
        )
        for name in (
            FIRST_THRESHOLD_FIELD,
            FIRST_THRESHOLD_ORIGIN_FIELD,
            "first_threshold_hr",
            "adopt",
        ):
            self.assertNotIn(f'"{name}"', serialized, name)
        sources = "\n".join(
            path.read_text(encoding="utf-8")
            for path in Path(tool_schemas.__file__).parent.glob("*.py")
        )
        for forbidden in (
            "set_first_threshold",
            "FirstThresholdService",
            "first_threshold.adopt",
            "ORIGIN_ESTIMATED",
        ):
            self.assertNotIn(forbidden, sources, forbidden)


class RrNeverLeavesTheMapperTests(unittest.TestCase):
    manager: DatabaseManager
    counter: int

    def setUp(self) -> None:
        open_database(self)

    def test_the_rr_series_is_in_no_stored_set_export_or_coach_view(self) -> None:
        marker = 1234.0  # an interval no ramp beat has; found only if it leaked
        series = ramp(0)
        series[40] = marker
        detail = streams(fit_with_rr(series))
        found = detail.dfa_alpha1
        assert found is not None
        with self.manager.unit_of_work() as db:
            add_session(db, "act_1", "garmin", "a1", "2026-11-01")
            add_record(db, "act_1", "garmin", "a1", "2026-11-01", "run")
            replace_detail_set(
                db, detail, mapper_version=6, summary_sha256=None, now=STAMP
            )
        with self.manager.reader() as db:
            rows = [
                dict(row) for row in db.execute("SELECT * FROM activity_detail_sets")
            ]
            channels = [
                row["channel"]
                for row in db.execute("SELECT channel FROM activity_stream_channels")
            ]
            export = [dict(row) for row in activity_detail_store.stream_export_rows(db)]
        stored = json.loads(rows[0]["dfa_alpha1"])
        # Since method 3 (#3273) the window series is kept: per window only its
        # start, mean heart rate, alpha1 and artifact share, never a beat.
        self.assertEqual(
            set(stored),
            {
                "estimate_bpm",
                "windows",
                "artifact_share",
                "quality",
                "method",
                "series",
            },
        )
        self.assertEqual(len(stored["series"]), stored["windows"])
        self.assertTrue(all(len(window) == 4 for window in stored["series"]))
        self.assertEqual(sorted(channels), ["heart_rate_bpm", "time_s"])
        view = estimate_view(
            first_threshold_estimate(
                [SessionThreshold(date(2026, 11, 1), found.estimate_bpm, GOOD)] * 3,
                lthr_of(170.0),
                TODAY,
            ),
            170.0,
        )
        for text in (
            repr(detail),
            json.dumps(rows, default=str),
            json.dumps(export, default=str),
            json.dumps(view, default=str),
        ):
            self.assertIsNone(re.search(r"\b1234(\.0)?\b", text), text[:80])


if __name__ == "__main__":
    unittest.main()
