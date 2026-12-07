"""Body history read from canonical observations.

``body_history`` with canonical inputs must return the same output for the
observations the ledger projection makes as for the payload mapped directly, and
the Garmin values of the stored snapshot are never read. The cases cover the
recorded consumer inputs, the plausibility bounds, null days, athlete-record
exclusion, future days, the read window, unit-of-work order, and a populated
temporary database served through the real selector.
"""

from __future__ import annotations

import json
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any
from unittest.mock import Mock, patch

from canonical_consumer_cases import CASES, TODAY, _observations
from canonical_read_support import (
    CLOCK_AT,
    CanonicalReadFixture,
    make_selector,
    populate,
)
from canonical_recovery_support import NoActivityRows
from performance_day_support import (
    garmin_body_from_payload,
    garmin_metrics_from_payload,
)
from support import temp_database

from backend.athlete.profile import stored_profile_json
from backend.athlete.skinfolds import SkinfoldService
from backend.canonical.records import MetricValue, Observation, Provenance
from backend.canonical.vocabulary import (
    MetricKind,
    ProviderId,
    RecordingOrigin,
    SourceKind,
)
from backend.http_api.public_performance import PublicPerformanceStateService
from backend.performance.body import body_history
from backend.performance.canonical_body import (
    COMPOSITION_KINDS,
    EMPTY_BODY_INPUTS,
    CanonicalBodyInputs,
    read_body_inputs,
)
from backend.performance.canonical_inputs import CanonicalPerformanceSource
from backend.performance.freshness import GarminSyncStatus
from backend.runtime.ports import ObservationReader
from backend.sync.canonical_backfill import STATE_KEY as BACKFILL_STATE_KEY

PROFILE = {"timezone": "Europe/Berlin"}
DAY = TODAY - timedelta(days=1)


class BodyReader(ObservationReader):
    """Serves observations by kind and window, optionally ignoring the window."""

    def __init__(
        self,
        observations: tuple[Observation, ...] = (),
        *,
        events: list[str] | None = None,
        honour_window: bool = True,
    ) -> None:
        self._observations = observations
        self._events = events
        self._honour_window = honour_window
        self.calls: list[tuple[MetricKind, date | None, date | None]] = []

    def observations(
        self,
        db: Any,
        kind: MetricKind,
        *,
        start: date | None = None,
        end: date | None = None,
        sport: Any = None,
    ) -> tuple[Observation, ...]:
        self.calls.append((kind, start, end))
        if self._events is not None:
            self._events.append("read")
        if not self._honour_window:
            return tuple(o for o in self._observations if o.kind is kind)
        return tuple(
            observation
            for observation in self._observations
            if observation.kind is kind
            and (start is None or start <= observation.observed_on)
            and (end is None or observation.observed_on <= end)
        )


class SelectingReader:
    """Chooses one source inside a unit of work, as the canonical selector does."""

    def __init__(self, chosen: ObservationReader, events: list[str]) -> None:
        self._chosen = chosen
        self._events = events
        self.choices = 0

    def reader_for(self, db: Any) -> ObservationReader:
        self.choices += 1
        self._events.append("choose")
        return self._chosen

    def observations(
        self,
        db: Any,
        kind: MetricKind,
        *,
        start: date | None = None,
        end: date | None = None,
        sport: Any = None,
    ) -> tuple[Observation, ...]:
        raise AssertionError("a selecting reader must be resolved before reading")


class RecordingManager:
    """Records unit-of-work leases in the shared event list."""

    def __init__(self, events: list[str]) -> None:
        self._events = events

    @contextmanager
    def unit_of_work(self) -> Iterator[str]:
        self._events.append("enter")
        try:
            yield "db"
        finally:
            self._events.append("exit")

    @contextmanager
    def read_snapshot(self) -> Iterator[str]:
        """A read-only snapshot is recorded as the same lease."""
        with self.unit_of_work() as db:
            yield db


def _measure(
    kind: MetricKind,
    value: float,
    day: date,
    *,
    provider: ProviderId = ProviderId.INTERVALS,
    record: str | None = None,
    observed_at: datetime | None = None,
) -> Observation:
    return Observation(
        kind=kind,
        value=MetricValue(value=value, unit=kind.unit),
        observed_on=day,
        observed_at=observed_at,
        provenance=Provenance(
            provider=provider,
            source_kind=SourceKind.PROVIDER_REPORTED,
            source_record_id=day.isoformat() if record is None else record,
            recorded_by=RecordingOrigin.MANUAL,
            retrieved_at=None,
            label=None,
        ),
    )


def _body(
    snapshot: dict[str, Any],
    garmin: dict[str, Any] | None,
    canonical: CanonicalBodyInputs,
) -> dict[str, Any]:
    return body_history(
        GarminSyncStatus.from_state(garmin),
        TODAY,
        canonical=canonical,
        garmin_ftp=garmin_metrics_from_payload(garmin or {}).performance_history.get(
            "cycling_ftp_watts", {}
        ),
    )


def _payload_body(case: Any) -> dict[str, Any]:
    """The body history of the payload mapped directly, without the ledger."""
    return _body(
        case.intervals, case.garmin, garmin_body_from_payload(case.garmin, TODAY)
    )


def _service(
    garmin: dict[str, Any],
    source: CanonicalPerformanceSource | None,
    *,
    events: list[str] | None = None,
) -> PublicPerformanceStateService:
    def capture_garmin(_db: Any) -> GarminSyncStatus:
        if events is not None:
            events.append("garmin")
        return GarminSyncStatus.from_state(garmin)

    # Canonical reads (#1416): only the Garmin sync status is read.
    garmin_payload = Mock()
    garmin_payload.sync_status_in.side_effect = capture_garmin
    garmin_payload.sync_status.return_value = GarminSyncStatus.from_state(garmin)
    if events is not None:
        # With an event log, any read outside the captured transaction fails.
        garmin_payload.sync_status.side_effect = AssertionError(
            "Garmin re-read outside the transaction"
        )
    profile = Mock()
    profile.get.return_value = PROFILE
    projection = Mock()
    projection.public_state.return_value = {}
    return PublicPerformanceStateService(
        garmin_payload,
        profile,
        projection,
        lambda: TODAY,
        source,
    )


class CanonicalBodyLedgerCaseTests(unittest.TestCase):
    def test_every_ledger_case_matches_the_directly_mapped_payload(self) -> None:
        for case in CASES:
            with self.subTest(case=case.name):
                inputs = read_body_inputs(BodyReader(_observations(case)), "db", TODAY)
                self.assertEqual(
                    _body(case.intervals, case.garmin, inputs), _payload_body(case)
                )

    def test_garmin_body_values_are_those_of_the_canonical_inputs(self) -> None:
        case = next(item for item in CASES if item.name == "complete")
        day = date(2026, 10, 11)
        inputs = read_body_inputs(BodyReader(_observations(case)), "db", TODAY)
        self.assertEqual({day: 80.1}, inputs.garmin_weight_kg)
        self.assertEqual({day: 15.2}, inputs.garmin_body_fat_pct)


class CanonicalBodyInputTests(unittest.TestCase):
    def test_reads_weight_and_body_fat_for_their_windows_ending_today(self) -> None:
        reader = BodyReader()
        read_body_inputs(reader, "db", TODAY)
        # Weight looks back 7 extra days for the quotient; body fat covers the chart.
        self.assertEqual(
            [
                (MetricKind.WEIGHT, TODAY - timedelta(days=97), TODAY),
                (MetricKind.BODY_FAT, TODAY - timedelta(days=90), TODAY),
            ],
            reader.calls[:2],
        )
        # #4799: each composition kind reads the chart's window.
        self.assertEqual(
            [(kind, TODAY - timedelta(days=90), TODAY) for kind in COMPOSITION_KINDS],
            reader.calls[2:],
        )

    def test_the_newest_garmin_composition_values_reach_the_body_history(self) -> None:
        days = [TODAY - timedelta(days=offset) for offset in (3, 1)]
        observations = (
            _measure(MetricKind.MUSCLE_MASS, 60.0, days[0], provider=ProviderId.GARMIN),
            _measure(
                MetricKind.MUSCLE_MASS, 61.25, days[1], provider=ProviderId.GARMIN
            ),
            _measure(MetricKind.VISCERAL_FAT, 7, days[0], provider=ProviderId.GARMIN),
            _measure(MetricKind.BMI, 23.4, days[1]),
        )
        inputs = read_body_inputs(BodyReader(observations), "db", TODAY)
        self.assertEqual(
            {
                MetricKind.MUSCLE_MASS: (days[1], 61.25),
                MetricKind.VISCERAL_FAT: (days[0], 7.0),
            },
            dict(inputs.garmin_composition),
        )
        composition = _body({}, None, inputs)["composition"]
        self.assertEqual(
            {
                "muscle_mass": {
                    "value": 61.25,
                    "unit": "kg",
                    "date": days[1].isoformat(),
                    "source": "Garmin Connect",
                },
                "visceral_fat": {
                    "value": 7.0,
                    "unit": "rating",
                    "date": days[0].isoformat(),
                    "source": "Garmin Connect",
                },
            },
            composition,
        )

    def test_bounds_and_rounding_follow_the_plausibility_limits(self) -> None:
        # The bounds are checked before rounding, so 300.004 is out and 299.996
        # is in and rounds to 300.0.
        days = [TODAY - timedelta(days=offset) for offset in range(1, 6)]
        observations = (
            _measure(MetricKind.BODY_FAT, 1.99, days[0], provider=ProviderId.GARMIN),
            _measure(MetricKind.BODY_FAT, 2.0, days[1], provider=ProviderId.GARMIN),
            _measure(MetricKind.BODY_FAT, 69.996, days[2], provider=ProviderId.GARMIN),
            _measure(MetricKind.BODY_FAT, 70.01, days[3], provider=ProviderId.GARMIN),
            _measure(MetricKind.BODY_FAT, 14.456, days[4], provider=ProviderId.GARMIN),
            _measure(MetricKind.WEIGHT, 29.99, days[0], provider=ProviderId.GARMIN),
            _measure(MetricKind.WEIGHT, 30.0, days[1], provider=ProviderId.GARMIN),
            _measure(MetricKind.WEIGHT, 300.004, days[2], provider=ProviderId.GARMIN),
            _measure(MetricKind.WEIGHT, 299.996, days[3], provider=ProviderId.GARMIN),
        )
        inputs = read_body_inputs(BodyReader(observations), "db", TODAY)
        self.assertEqual(
            {days[1]: 2.0, days[2]: 70.0, days[4]: 14.46},
            inputs.garmin_body_fat_pct,
        )
        self.assertEqual(
            {days[1]: 30.0, days[3]: 300.0},
            inputs.garmin_weight_kg,
        )

    def test_last_in_bounds_observation_wins_per_day(self) -> None:
        morning = datetime(2026, 10, 11, 6, tzinfo=UTC)
        evening = datetime(2026, 10, 11, 20, tzinfo=UTC)
        observations = (
            _measure(
                MetricKind.BODY_FAT,
                12.0,
                DAY,
                provider=ProviderId.GARMIN,
                observed_at=morning,
            ),
            _measure(
                MetricKind.BODY_FAT,
                13.0,
                DAY,
                provider=ProviderId.GARMIN,
                observed_at=evening,
            ),
            _measure(
                MetricKind.BODY_FAT,
                71.0,
                DAY,
                provider=ProviderId.GARMIN,
                observed_at=evening + timedelta(hours=1),
            ),
            _measure(
                MetricKind.WEIGHT,
                80.0,
                DAY,
                provider=ProviderId.GARMIN,
                observed_at=morning,
            ),
            _measure(
                MetricKind.WEIGHT,
                350.0,
                DAY,
                provider=ProviderId.GARMIN,
                observed_at=evening,
            ),
        )
        inputs = read_body_inputs(BodyReader(observations), "db", TODAY)
        self.assertEqual({DAY: 13.0}, inputs.garmin_body_fat_pct)
        self.assertEqual({DAY: 80.0}, inputs.garmin_weight_kg)

    def test_garmin_same_day_order_compares_instants_across_offsets(self) -> None:
        # 23:30+02:00 is 21:30 UTC, which is earlier than 22:00+00:00. Text order
        # would pick the 23:30 reading, so the UTC instant must decide.
        plus_two = timezone(timedelta(hours=2))
        observations = (
            _measure(
                MetricKind.WEIGHT,
                81.0,
                DAY,
                provider=ProviderId.GARMIN,
                observed_at=datetime(2026, 10, 11, 22, 0, tzinfo=UTC),
            ),
            _measure(
                MetricKind.WEIGHT,
                80.0,
                DAY,
                provider=ProviderId.GARMIN,
                observed_at=datetime(2026, 10, 11, 23, 30, tzinfo=plus_two),
            ),
            _measure(
                MetricKind.BODY_FAT,
                13.0,
                DAY,
                provider=ProviderId.GARMIN,
                observed_at=datetime(2026, 10, 11, 23, 30, tzinfo=plus_two),
            ),
            _measure(
                MetricKind.BODY_FAT,
                12.0,
                DAY,
                provider=ProviderId.GARMIN,
                observed_at=datetime(2026, 10, 11, 22, 0, tzinfo=UTC),
            ),
        )
        inputs = read_body_inputs(BodyReader(observations), "db", TODAY)
        self.assertEqual({DAY: 81.0}, inputs.garmin_weight_kg)
        self.assertEqual({DAY: 12.0}, inputs.garmin_body_fat_pct)

    def test_timed_garmin_reading_beats_an_untimed_one_on_the_same_day(self) -> None:
        # The legacy reader ranks untimed readings below timed ones, whatever their
        # traversal order, so the timed 80.0 wins even when it comes first.
        observations = (
            _measure(
                MetricKind.WEIGHT,
                80.0,
                DAY,
                provider=ProviderId.GARMIN,
                observed_at=datetime(2026, 10, 11, 6, 0, tzinfo=UTC),
            ),
            _measure(MetricKind.WEIGHT, 79.0, DAY, provider=ProviderId.GARMIN),
        )
        inputs = read_body_inputs(BodyReader(observations), "db", TODAY)
        self.assertEqual({DAY: 80.0}, inputs.garmin_weight_kg)

    def test_weight_and_body_fat_are_one_series_where_an_entry_wins_its_day(
        self,
    ) -> None:
        # #3464: an entry is written to that day's Garmin entry (#3403), so the
        # athlete has one value per day; Garmin's value fills the other days.
        def entered(kind: MetricKind, value: float, day: date) -> Observation:
            return Observation(
                kind=kind,
                value=MetricValue(
                    value=value, unit="kg" if kind is MetricKind.WEIGHT else "%"
                ),
                observed_on=day,
                observed_at=None,
                provenance=Provenance(
                    provider=None,
                    source_kind=SourceKind.ATHLETE_ENTERED,
                    source_record_id=None,
                    recorded_by=RecordingOrigin.MANUAL,
                    retrieved_at=None,
                    label="Lokal",
                ),
            )

        linked, own, garmin_day, differs = (DAY - timedelta(days=n) for n in range(4))
        for kind, metric in (
            (MetricKind.WEIGHT, "weight_kg"),
            (MetricKind.BODY_FAT, "body_fat_pct"),
        ):
            with self.subTest(metric=metric):
                observations = (
                    # Entered and linked: Garmin read the same value back.
                    entered(kind, 30.5, linked),
                    _measure(kind, 30.5, linked, provider=ProviderId.GARMIN),
                    # #3557, #3559: Wahoo's profile value read back after the
                    # app pushed the entry never shows a second time.
                    _measure(kind, 30.5, linked, provider=ProviderId.WAHOO),
                    entered(kind, 31.0, own),  # entered only
                    _measure(kind, 32.0, garmin_day, provider=ProviderId.GARMIN),
                    # Both, different: another weigh-in that day does not show.
                    entered(kind, 33.0, differs),
                    _measure(kind, 34.0, differs, provider=ProviderId.GARMIN),
                )
                inputs = read_body_inputs(BodyReader(observations), "db", TODAY)
                series = _body({}, None, inputs)["windows"]["28d"]["metrics"][metric]
                self.assertEqual(
                    ["garmin"], [item["source_provider"] for item in series]
                )
                days = {
                    point["date"]: (point["value"], point.get("source_label"))
                    for point in series[0]["points"]
                    if point["value"] is not None
                }
                self.assertEqual(
                    {
                        linked.isoformat(): (30.5, "eingetragen"),
                        own.isoformat(): (31.0, "eingetragen"),
                        garmin_day.isoformat(): (32.0, "Garmin Connect"),
                        differs.isoformat(): (33.0, "eingetragen"),
                    },
                    days,
                )
        # Only entries, no Garmin value: still one series, the athlete's own.
        alone = read_body_inputs(
            BodyReader((entered(MetricKind.WEIGHT, 72.5, DAY),)), "db", TODAY
        )
        series = _body({}, None, alone)["windows"]["28d"]["metrics"]["weight_kg"]
        self.assertEqual(
            [("Lokal", None)], [(i["source"], i["source_provider"]) for i in series]
        )

    def test_a_profile_body_fat_shows_as_a_skinfold_once(self) -> None:
        # #3569: the profile's earlier body fat values are 3-site skinfolds
        # (#3557): labelled "Hautfalten", Garmin's copy of that day not shown
        # a second time, and an entry of that day keeps its own label.
        fold, entry = DAY - timedelta(days=1), DAY
        observations = (
            _measure(MetricKind.BODY_FAT, 16.0, fold, provider=ProviderId.GARMIN),
            replace(
                _measure(MetricKind.BODY_FAT, 15.5, entry),
                provenance=Provenance(
                    provider=None,
                    source_kind=SourceKind.ATHLETE_ENTERED,
                    source_record_id=None,
                    recorded_by=RecordingOrigin.MANUAL,
                    retrieved_at=None,
                    label="Lokal",
                ),
            ),
        )
        db = Mock(spec=["execute"])
        with (
            patch(
                "backend.performance.canonical_body.profile_body_fat_history",
                return_value={fold: 16.0, entry: 15.0},
            ),
            patch(
                "backend.performance.canonical_body.stored_profile_json",
                return_value=None,
            ),
            patch(
                "backend.performance.canonical_body.read_measurements", return_value=[]
            ),
        ):
            inputs = read_body_inputs(BodyReader(observations), db, TODAY)
        self.assertEqual({fold: 16.0}, dict(inputs.skinfold_body_fat_pct))
        series = _body({}, None, inputs)["windows"]["28d"]["metrics"]["body_fat_pct"]
        self.assertEqual(1, len(series))
        shown = {
            point["date"]: (point["value"], point["source_label"])
            for point in series[0]["points"]
            if point["value"] is not None
        }
        self.assertEqual(
            {
                fold.isoformat(): (16.0, "Hautfalten"),
                entry.isoformat(): (15.5, "eingetragen"),
            },
            shown,
        )

    def test_a_skinfold_measurement_wins_its_day_over_garmins_echo(self) -> None:
        # #4455: the chart read only the profile's old values, so a skinfold
        # measured in Körper showed as Garmin's echo of its push, while the
        # KFA row and the energy took the measurement itself.
        manager = temp_database(self, schema=True)
        older = DAY - timedelta(days=5)
        with manager.unit_of_work() as db:
            db.execute(
                "INSERT INTO kv (key, value, updated_at) VALUES ('profile', ?, ?)",
                (json.dumps({"birth_year": "1986"}), CLOCK_AT.isoformat()),
            )
        folds = SkinfoldService(
            manager, stored_profile_json, CLOCK_AT.isoformat, lambda: TODAY
        )
        for day, mm in ((older, (20, 24, 21)), (DAY, (16, 20, 17))):
            # Published example on DAY: 40-year-old man, 16/20/17 mm -> 17.1 % (Siri).
            sites = dict(zip(("chest", "abdomen", "thigh"), mm, strict=True))
            folds.save({"date": day.isoformat(), "folds_mm": sites})
        garmin = ProviderId.GARMIN
        echo = (
            _measure(MetricKind.BODY_FAT, 17.0, DAY, provider=garmin),
            _measure(MetricKind.BODY_FAT, 19.0, older, provider=garmin),
            _measure(
                MetricKind.BODY_FAT, 30.0, DAY - timedelta(days=2), provider=garmin
            ),
        )
        with manager.reader() as db:
            inputs = read_body_inputs(BodyReader(echo), db, TODAY)
        series = _body({}, None, inputs)["windows"]["28d"]["metrics"]["body_fat_pct"]
        shown = {
            point["date"]: (point["value"], point["source_label"])
            for point in series[0]["points"]
            if point["value"] is not None
        }
        self.assertEqual((17.1, "Hautfalten"), shown[DAY.isoformat()])
        self.assertEqual("Hautfalten", shown[older.isoformat()][1])
        self.assertNotEqual(19.0, shown[older.isoformat()][0])
        # A day without a measurement keeps Garmin's value.
        self.assertEqual(
            (30.0, "Garmin Connect"), shown[(DAY - timedelta(days=2)).isoformat()]
        )

    def test_intervals_values_are_not_body_inputs(self) -> None:
        # Intervals.icu body values reach body history through the wellness days.
        observations = (
            _measure(MetricKind.BODY_FAT, 12.0, DAY, record="athlete-42"),
            _measure(MetricKind.BODY_FAT, 14.0, DAY),
        )
        inputs = read_body_inputs(BodyReader(observations), "db", TODAY)
        self.assertEqual(EMPTY_BODY_INPUTS, inputs)

    def test_future_days_never_enter_the_inputs(self) -> None:
        tomorrow = TODAY + timedelta(days=1)
        observations = (
            _measure(MetricKind.BODY_FAT, 15.0, tomorrow),
            _measure(MetricKind.BODY_FAT, 16.0, tomorrow, provider=ProviderId.GARMIN),
            _measure(MetricKind.WEIGHT, 75.0, tomorrow),
            _measure(MetricKind.WEIGHT, 76.0, tomorrow, provider=ProviderId.GARMIN),
        )
        # The reader here ignores its window, so the module's own guard is tested.
        inputs = read_body_inputs(
            BodyReader(observations, honour_window=False), "db", TODAY
        )
        self.assertEqual(
            CanonicalBodyInputs(
                garmin_weight_kg={},
                garmin_body_fat_pct={},
            ),
            inputs,
        )


# The body-history windows. Current-metric reads also read WEIGHT (U5) over other
# windows, so the window assertions check these exact body windows.
BODY_WEIGHT_WINDOW = (MetricKind.WEIGHT, TODAY - timedelta(days=97), TODAY)
BODY_FAT_WINDOW = (MetricKind.BODY_FAT, TODAY - timedelta(days=90), TODAY)


class CanonicalBodyPublicStateTests(unittest.TestCase):
    def assert_wellness_boundary(
        self, legacy: dict[str, Any], state: dict[str, Any]
    ) -> None:
        def weight_series(result):
            body = result["performance"]["history"]["body"]
            return body["windows"]["28d"]["metrics"]["weight_kg"]

        def garmin_values(result):
            return [
                point["value"]
                for item in weight_series(result)
                if item["source"] == "Garmin Connect"
                for point in item["points"]
                if point["value"] is not None
            ]

        for result in (legacy, state):
            self.assertEqual(
                ["Garmin Connect"], [item["source"] for item in weight_series(result)]
            )
        self.assertEqual(garmin_values(legacy), [])
        self.assertTrue(garmin_values(state))

    def test_body_history_reads_inside_the_unit_of_work(self) -> None:
        case = CASES[0]
        events: list[str] = []
        reader = BodyReader(_observations(case), events=events)
        source = CanonicalPerformanceSource(
            database_manager=lambda: RecordingManager(events),
            observation_reader=lambda: reader,
            activity_summaries=lambda: NoActivityRows(),
        )
        state = _service(case.garmin, source).performance_state()
        legacy = _service(case.garmin, None).from_inputs(None)
        self.assert_wellness_boundary(legacy, state)
        # Body reads happen inside the single lease.
        enter, exit_ = events.index("enter"), events.index("exit")
        self.assertEqual(1, events.count("enter"))
        self.assertEqual(1, events.count("exit"))
        self.assertTrue(
            all(enter < i < exit_ for i, e in enumerate(events) if e == "read")
        )
        kinds = {kind for kind, _s, _e in reader.calls}
        self.assertIn(MetricKind.BODY_FAT, kinds)
        self.assertIn(MetricKind.WEIGHT, kinds)

    def test_garmin_status_is_captured_once_inside_the_unit_of_work(self) -> None:
        case = CASES[0]
        events: list[str] = []
        reader = BodyReader(_observations(case), events=events)
        source = CanonicalPerformanceSource(
            database_manager=lambda: RecordingManager(events),
            observation_reader=lambda: reader,
            activity_summaries=lambda: NoActivityRows(),
        )
        # The Garmin re-read raises, so the projection must use the captured value.
        state = _service(case.garmin, source, events=events).performance_state()
        self.assertEqual(1, events.count("enter"))
        self.assertEqual(1, events.count("exit"))
        self.assertEqual(1, events.count("garmin"))
        self.assertLess(events.index("enter"), events.index("garmin"))
        self.assertLess(events.index("garmin"), events.index("exit"))
        legacy = _service(case.garmin, None).from_inputs(None)
        self.assert_wellness_boundary(legacy, state)

    def test_body_and_load_reads_share_one_selected_source(self) -> None:
        case = CASES[0]
        events: list[str] = []
        chosen = BodyReader(_observations(case), events=events)
        selector = SelectingReader(chosen, events)
        source = CanonicalPerformanceSource(
            database_manager=lambda: RecordingManager(events),
            observation_reader=lambda: selector,
            activity_summaries=lambda: NoActivityRows(),
        )
        _service(case.garmin, source).performance_state()
        # One choice per unit of work, made inside the lease and before any read.
        self.assertEqual(1, selector.choices)
        choose = events.index("choose")
        self.assertLess(events.index("enter"), choose)
        self.assertLess(choose, events.index("exit"))
        self.assertLess(choose, events.index("read"))
        kinds = {kind for kind, _start, _end in chosen.calls}
        self.assertTrue({MetricKind.WEIGHT, MetricKind.BODY_FAT} <= kinds)
        self.assertFalse({MetricKind.CTL, MetricKind.ATL} & kinds)

    def test_source_without_observations_shows_no_garmin_body_values(self) -> None:
        case = CASES[0]
        state = _service(case.garmin, None).from_inputs(None)
        body = state["performance"]["history"]["body"]
        for metric in ("weight_kg", "body_fat_pct"):
            for series in body["windows"]["91d"]["metrics"][metric]:
                if series["source"] == "Garmin Connect":
                    self.assertTrue(
                        all(point["value"] is None for point in series["points"])
                    )


class CanonicalBodyFallbackTests(unittest.TestCase):
    """Garmin values come from the canonical inputs only."""

    @staticmethod
    def _values(output: dict[str, Any], metric: str) -> list[Any]:
        series = output["windows"]["28d"]["metrics"][metric]
        return [point.get("value") for entry in series for point in entry["points"]]

    def test_snapshot_garmin_values_are_ignored_without_canonical_values(self) -> None:
        garmin = {"weight": [{"calendarDate": DAY.isoformat(), "weight": 80.4}]}
        output = _body({}, garmin, EMPTY_BODY_INPUTS)
        self.assertEqual(
            [], [v for v in self._values(output, "weight_kg") if v is not None]
        )


class CanonicalBodyPopulatedDatabaseTests(CanonicalReadFixture):
    """The populated temporary database, read through the real selector."""

    def test_served_tables_match_the_directly_mapped_payload(self) -> None:
        populate(self)
        selector = make_selector(self)
        # The shared wellness rows are dated 2026-10-08..10, after the fixture clock
        # (CLOCK_AT), so read as of the last recorded day to include them.
        today = date(2026, 10, 10)
        with self.manager.reader() as db:
            inputs = read_body_inputs(selector, db, today)
        self.assertEqual(
            body_history(
                GarminSyncStatus.from_state(self.garmin),
                today,
                canonical=garmin_body_from_payload(self.garmin, today),
                garmin_ftp={},
            ),
            body_history(
                GarminSyncStatus.from_state(self.garmin),
                today,
                canonical=inputs,
                garmin_ftp={},
            ),
        )

    def test_never_completed_backfill_reads_the_projected_snapshot(self) -> None:
        populate(self)
        selector = make_selector(self)
        today = CLOCK_AT.date()
        with self.manager.reader() as db:
            served = read_body_inputs(selector, db, today)
        with self.manager.unit_of_work() as db:
            state = json.loads(self.key_values.get(db, BACKFILL_STATE_KEY) or "{}")
            self.key_values.set(
                db,
                BACKFILL_STATE_KEY,
                json.dumps({**state, "status": "running", "completed_once": False}),
            )
        selector = make_selector(self)
        with self.manager.reader() as db:
            self.assertEqual(served, read_body_inputs(selector, db, today))
