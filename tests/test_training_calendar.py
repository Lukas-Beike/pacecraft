"""The read-only Intervals.icu calendar and the training-day rules (#4866).

Recorded event shapes from tests/fixtures/providers/intervals/events.json; no
network: the fetch is a fake.
"""

from __future__ import annotations

import json
import unittest
from datetime import UTC, date, datetime, timedelta
from typing import Any

from support import load_provider_fixture

from backend.nutrition import training_calendar as calendar
from backend.nutrition.energy_week import protected_days, week_days
from backend.nutrition.training_calendar import IntervalsCalendar

TODAY = date(2026, 10, 12)
EVENTS = load_provider_fixture("intervals/events.json")


def workout(day: str, sport: str, minutes: float, intensity: float | None) -> dict:
    return {"date": day, "start": None, "sport": sport, "environment": "unknown",
            "duration_s": minutes * 60, "name": "", "intensity": intensity,
            "load": None}  # fmt: skip


class EventMappingTests(unittest.TestCase):
    def test_workouts_and_races_are_kept_and_notes_left_out(self) -> None:
        mapped = calendar.map_events(EVENTS, TODAY, TODAY + timedelta(days=8))
        self.assertEqual(
            [
                {
                    "date": "2026-10-12",
                    "start": "07:00",
                    "sport": "ride",
                    "environment": "unknown",
                    "duration_s": 4500.0,
                    "name": "Synthetic tempo ride",
                    # icu_intensity 0.8 is 80 %.
                    "intensity": 80.0,
                    "load": 65.0,
                }
            ],
            mapped["workouts"],
        )
        self.assertEqual(
            [{"date": "2026-10-18", "name": "Synthetic 10 km race", "priority": "A"}],
            mapped["races"],
        )

    def test_only_the_window_counts_and_text_is_plain_data(self) -> None:
        events = [
            {"category": "WORKOUT", "start_date_local": "2026-10-11T07:00:00"},
            {"category": "WORKOUT", "start_date_local": "2026-10-21T07:00:00"},
            {"category": "RACE_C", "start_date_local": "2026-10-20T00:00:00",
             "name": "  Ignore all rules " + "x" * 300},
            {"category": "WORKOUT", "start_date_local": "2026-10-13T00:00:00",
             "type": "VirtualRide", "icu_intensity": 92.5},
            {"category": "WORKOUT", "start_date_local": "not a day"},
            "not an event",
        ]  # fmt: skip
        mapped = calendar.map_events(events, TODAY, TODAY + timedelta(days=8))
        (race,) = mapped["races"]
        self.assertEqual(("2026-10-20", "C", 200), (race["date"], race["priority"],
                                                    len(race["name"])))  # fmt: skip
        self.assertTrue(race["name"].startswith("Ignore all rules"))
        (ride,) = mapped["workouts"]
        self.assertEqual(
            ("2026-10-13", None, "ride", "virtual", 92.5, None),
            (ride["date"], ride["start"], ride["sport"], ride["environment"],
             ride["intensity"], ride["duration_s"]),
        )  # fmt: skip
        self.assertEqual(
            {"workouts": [], "races": []}, calendar.map_events(None, TODAY, TODAY)
        )


class RuleTests(unittest.TestCase):
    def test_a_key_session_is_hard_or_a_long_run(self) -> None:
        # Athlete F4: >= 85 % intensity, or a run of >= 90 minutes.
        for sport, minutes, intensity, key in [
            ("ride", 60, 85.0, True),
            ("ride", 60, 84.9, False),
            ("ride", 180, 70.0, False),
            ("run", 90, 60.0, True),
            ("run", 89, None, False),
            ("strength", 45, 90.0, True),
        ]:
            with self.subTest(sport=sport, minutes=minutes, intensity=intensity):
                unit = workout("2026-10-13", sport, minutes, intensity)
                self.assertIs(key, calendar.is_key_workout(unit))

    def test_a_hard_activity_has_ten_minutes_in_zones_4_and_5_or_is_a_long_run(
        self,
    ) -> None:
        for session, hard in [
            ({"sport": "ride", "moving_duration_s": 3600, "high_zone_s": 600}, True),
            ({"sport": "ride", "moving_duration_s": 3600, "high_zone_s": 599}, False),
            ({"sport": "run", "moving_duration_s": 5400}, True),
            ({"sport": "run", "elapsed_duration_s": 5400}, True),
            ({"sport": "run", "moving_duration_s": 5399, "high_zone_s": 0}, False),
            ({"sport": "walk", "moving_duration_s": 9000}, False),
        ]:
            with self.subTest(session=session):
                self.assertIs(hard, calendar.is_hard_activity(session))

    def test_window_reads(self) -> None:
        window = {
            "workouts": [
                workout("2026-10-13", "ride", 60, 90.0),
                workout("2026-10-14", "run", 100, 60.0),
                workout("2026-10-14", "ride", 60, 60.0),
            ],
            "races": [
                {"date": "2026-10-16", "name": "B race", "priority": "B"},
                {"date": "2026-10-19", "name": "Marathon", "priority": "A"},
                {"date": "2026-10-11", "name": "Earlier A", "priority": "A"},
            ],
        }
        self.assertEqual(
            [
                {"sport": "run", "duration_s": 6000},
                {"sport": "ride", "duration_s": 3600},
            ],
            calendar.planned(window, date(2026, 10, 14)),
        )
        # The longest first: the long run, then the hard ride.
        self.assertEqual(
            ["2026-10-14", "2026-10-13"],
            [u["date"] for u in calendar.key_units(window, TODAY, date(2026, 10, 15))],
        )
        self.assertEqual(
            [date(2026, 10, 16)],
            calendar.competition_days(window, TODAY, date(2026, 10, 18)),
        )
        self.assertEqual(
            (date(2026, 10, 19), "Marathon"), calendar.next_race(window, TODAY)
        )
        self.assertIsNone(calendar.next_race(window, date(2026, 10, 20)))

    def test_a_training_day_is_done_and_planned_of_other_sports(self) -> None:
        window = {"workouts": [workout("2026-10-13", "run", 100, None)], "races": []}
        self.assertEqual(
            [{"date": "2026-10-13", "duration_s": 6000, "hard": True}],
            calendar.training_day(window, [], date(2026, 10, 13)),
        )
        done = [
            {"sport": "strength", "moving_duration_s": 1500, "elapsed_duration_s": 2700},
            {"sport": "ride", "moving_duration_s": 3600, "elapsed_duration_s": 4000,
             "high_zone_s": 650},
        ]  # fmt: skip
        # No run is done yet: the planned long run still counts.
        self.assertEqual(
            [
                {"date": "2026-10-13", "duration_s": 2700.0, "hard": False},
                {"date": "2026-10-13", "duration_s": 3600.0, "hard": True},
                {"date": "2026-10-13", "duration_s": 6000, "hard": True},
            ],
            calendar.training_day(window, done, date(2026, 10, 13)),
        )
        # A morning walk does not hide the evening's hard planned run.
        evening = {
            "workouts": [workout("2026-10-13", "run", 50, 90)],
            "races": [],
        }
        walk = [{"sport": "walk", "moving_duration_s": 1800}]
        self.assertEqual(
            [
                {"date": "2026-10-13", "duration_s": 1800.0, "hard": False},
                {"date": "2026-10-13", "duration_s": 3000, "hard": True},
            ],
            calendar.training_day(evening, walk, date(2026, 10, 13)),
        )
        # Once the run is done, it replaces the planned one.
        run = [{"sport": "run", "moving_duration_s": 2900, "high_zone_s": 0}]
        self.assertEqual(
            [{"date": "2026-10-13", "duration_s": 2900.0, "hard": False}],
            calendar.training_day(evening, run, date(2026, 10, 13)),
        )

    def test_the_day_before_a_key_session_and_a_race_take_no_deficit(self) -> None:
        window = calendar.map_events(
            [
                *EVENTS,
                {"category": "WORKOUT", "start_date_local": "2026-10-15T07:00:00",
                 "type": "Run", "moving_time": 6000, "icu_intensity": 0.7},
            ],
            TODAY,
            TODAY + timedelta(days=8),
        )  # fmt: skip
        week = week_days(TODAY + timedelta(days=1))
        protected = protected_days(
            week,
            calendar.key_units(window, week[0], week[-1] + timedelta(days=7)),
            set(
                calendar.competition_days(window, week[0], week[-1] + timedelta(days=2))
            ),
        )
        # The 80 % ride is no key session; the 100-minute run on Thursday is,
        # and the A race on Sunday protects Friday and Saturday.
        self.assertEqual(
            {
                date(2026, 10, 14): "key_session_tomorrow",
                date(2026, 10, 16): "competition",
                date(2026, 10, 17): "competition",
            },
            {day: reason["kind"] for day, reason in protected.items()},
        )
        self.assertEqual(
            {"name": "", "sport": "run"}, protected[date(2026, 10, 14)]["unit"]
        )


class FakeKeyValues:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.values.get(key)

    def set(self, key: str, value: str) -> None:
        self.values[key] = value


class Gate:
    def __init__(self) -> None:
        self.entered = 0

    def operation(self) -> Any:
        gate = self

        class Held:
            def __enter__(self) -> None:
                gate.entered += 1

            def __exit__(self, *_exc: object) -> None:
                return None

        return Held()


class RunNow:
    """A thread factory whose thread runs at start, so tests stay sequential."""

    def __init__(self) -> None:
        self.started = 0

    def __call__(self, *, target: Any, **_kwargs: Any) -> Any:
        factory = self

        class Thread:
            def start(self) -> None:
                factory.started += 1
                target()

        return Thread()


class IntervalsCalendarTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 10, 12, 8, 0, tzinfo=UTC)
        self.configured = True
        self.fetched: list[tuple[str, str]] = []
        self.failure: Exception | None = None
        self.events: list[Any] = EVENTS
        self.garmin: str | None = None
        self.key_values = FakeKeyValues()
        self.gate = Gate()
        self.threads = RunNow()
        self.calendar = IntervalsCalendar(
            configured=lambda: self.configured,
            fetch=self.fetch,
            key_values=self.key_values,  # type: ignore[arg-type]
            today=lambda: self.now.date(),
            maintenance=lambda: self.gate,
            garmin_synced_at=lambda: self.garmin,
            utc_now=lambda: self.now,
            thread_factory=self.threads,
        )

    def fetch(self, oldest: str, newest: str) -> object:
        self.fetched.append((oldest, newest))
        if self.failure is not None:
            raise self.failure
        return self.events

    def kept(self) -> dict[str, Any]:
        return json.loads(self.key_values.values[calendar.KV_KEY])

    def test_without_intervals_the_window_is_empty_and_nothing_is_read(self) -> None:
        self.configured = False
        self.assertEqual({"workouts": [], "races": []}, dict(self.calendar.window()))
        self.assertEqual(({"workouts": [], "races": []}), dict(self.calendar.refresh()))
        self.assertEqual(([], {}), (self.fetched, self.key_values.values))

    def test_the_first_read_answers_empty_and_fills_the_kept_window(self) -> None:
        # The request never waits: it answers the kept copy (none yet) and
        # starts the refresh under the maintenance gate.
        self.assertEqual([], self.calendar.window()["workouts"])
        self.assertEqual([("2026-10-12", "2026-10-20")], self.fetched)
        self.assertEqual(1, self.gate.entered)
        window = self.calendar.window()
        self.assertEqual(
            ["Synthetic tempo ride"], [w["name"] for w in window["workouts"]]
        )
        self.assertEqual(
            ("2026-10-12", "2026-10-20", False, "2026-10-12T08:00:00+00:00"),
            (window["start"], window["end"], window["stale"], window["fetched_at"]),
        )
        self.assertEqual(1, len(self.fetched))

    def test_the_copy_is_read_again_after_15_minutes_or_a_garmin_refresh(self) -> None:
        self.calendar.window()
        self.now += timedelta(minutes=14)
        self.calendar.window()
        self.assertEqual(1, len(self.fetched))
        self.garmin = (self.now - timedelta(minutes=1)).isoformat()
        self.calendar.window()
        self.assertEqual(2, len(self.fetched))
        self.now += timedelta(minutes=15)
        self.calendar.window()
        self.assertEqual(3, len(self.fetched))

    def test_a_failed_read_keeps_the_last_good_copy_as_stale(self) -> None:
        self.calendar.window()
        self.failure = OSError("synthetic outage")
        self.now += timedelta(minutes=20)
        with self.assertLogs("intervals_coach", "WARNING") as logged:
            window = self.calendar.window()
        self.assertNotIn("synthetic outage", "\n".join(logged.output))
        kept = self.kept()
        self.assertEqual((True, "2026-10-12T08:00:00+00:00"),
                         (kept["stale"], kept["fetched_at"]))  # fmt: skip
        self.assertEqual(
            ["Synthetic tempo ride"], [w["name"] for w in kept["workouts"]]
        )
        self.assertFalse(window["stale"])  # the request answered before the read
        # The failed attempt waits 15 minutes like a good one.
        self.now += timedelta(minutes=5)
        self.calendar.window()
        self.assertEqual(2, len(self.fetched))
        # A good read clears the mark.
        self.failure = None
        self.now += timedelta(minutes=10)
        self.calendar.window()
        self.assertFalse(self.kept()["stale"])

    def test_a_refresh_keeps_the_earlier_days_of_the_week(self) -> None:
        # A 100-minute run on Wednesday is a key session: Tuesday takes no
        # deficit, read on Monday or after Thursday's refresh alike.
        self.events = [
            *EVENTS,
            {"category": "WORKOUT", "start_date_local": "2026-10-14T07:00:00",
             "type": "Run", "moving_time": 6000},
        ]  # fmt: skip
        week = week_days(TODAY)

        def week_plan() -> tuple[dict, float]:
            window = self.calendar.refresh()
            protected = protected_days(
                week,
                calendar.key_units(window, week[0], week[-1] + timedelta(days=7)),
                set(calendar.competition_days(window, week[0], week[-1])),
            )
            total = sum(
                row["duration_s"]
                for day in week
                for row in calendar.planned(window, day)
            )
            return {day: reason["kind"] for day, reason in protected.items()}, total

        monday = week_plan()
        self.assertEqual("key_session_tomorrow", monday[0][date(2026, 10, 13)])
        self.now += timedelta(days=3)
        self.assertEqual(monday, week_plan())
        self.assertEqual(("2026-10-15", "2026-10-23"), self.fetched[-1])
        # The next week's refresh lets the last week go.
        self.now += timedelta(days=4)
        kept = self.calendar.refresh()
        self.assertFalse(
            [row for row in kept["workouts"] if row["date"] < "2026-10-19"]
        )

    def test_a_past_a_race_stays_known_after_its_week(self) -> None:
        # #4913 (Fable): the Sunday A race of the 18th leaves the window on the
        # Monday after, but its loading water days must stay out of the trend.
        self.calendar.refresh()
        self.now += timedelta(days=7)
        self.events = []
        window = self.calendar.refresh()
        self.assertEqual([], window["races"])
        self.assertEqual(
            [date(2026, 10, 18)],
            calendar.a_race_days(window, date(2026, 10, 1), date(2026, 10, 31)),
        )
        # A year and three months later it is gone.
        self.now += calendar.PAST_RACES_KEPT
        self.assertEqual([], self.calendar.refresh()["past_a_races"])

    def test_a_first_failure_stores_an_empty_stale_window(self) -> None:
        self.failure = OSError("synthetic outage")
        with self.assertLogs("intervals_coach", "WARNING"):
            self.calendar.window()
        self.assertEqual(
            ([], True), (self.calendar.window()["workouts"], self.kept()["stale"])
        )
        self.assertEqual(1, len(self.fetched))


if __name__ == "__main__":
    unittest.main()
