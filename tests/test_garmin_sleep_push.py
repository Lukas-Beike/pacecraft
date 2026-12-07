"""Garmin's sleep times follow the planned bedtime and the sleep target (#4802).

Garmin is a mocked SDK: no request leaves the test.
"""

import contextlib
import copy
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace

from support import temp_database

from backend.canonical.vocabulary import RemoteEntityKind, RemoteLinkState
from backend.db.remote_links import RemoteLinkRepository
from backend.sync.executor import GarminJobAdapter
from backend.sync.garmin_sleep_push import (
    GarminSleepPushService,
    push_state,
    summarize_sleep_push,
    wanted_times,
)

NOW = datetime(2026, 11, 16, 10, 0, tzinfo=UTC)
WEEKDAY = {"sleepWindowFrequency": "MONDAY", "startSleepTimeSecondsFromMidnight": 79200,
           "endSleepTimeSecondsFromMidnight": 23400}  # fmt: skip
WEEKEND = {"sleepWindowFrequency": "SATURDAY", "startSleepTimeSecondsFromMidnight": 82800,
           "endSleepTimeSecondsFromMidnight": 30600}  # fmt: skip
SETTINGS = {
    "id": 1,
    "userData": {"measurementSystem": "metric"},
    "userSleep": {
        "sleepTime": 79200,
        "defaultSleepTime": False,
        "wakeTime": 23400,
        "defaultWakeTime": False,
    },
    "userSleepWindows": [WEEKDAY, WEEKEND],
}


class FakeSdk:
    """Garmin's user settings, as the SDK reads and overlays them."""

    def __init__(self) -> None:
        self.settings = copy.deepcopy(SETTINGS)
        self.calls: list[tuple] = []
        self.fail: Exception | None = None

    def get_user_profile(self):
        self.calls.append(("read",))
        return copy.deepcopy(self.settings)

    def update_user_settings(self, changes):
        self.calls.append(("write", copy.deepcopy(changes)))
        if self.fail:
            raise self.fail
        self.settings.update(changes)

    def writes(self):
        return [call for call in self.calls if call[0] == "write"]


class FakeSyncState:
    def __init__(self) -> None:
        self.limited_at: datetime | None = None

    def last_rate_limit(self):
        return self.limited_at

    def capability_allowed(self, source):
        return True

    def record_capability_success(self, source):
        return None

    def record_capability_failure(self, source, error):
        if getattr(getattr(error, "response", None), "status_code", None) == 429:
            self.limited_at = NOW


class GarminSleepPushTests(unittest.TestCase):
    def setUp(self):
        self.manager = temp_database(self, schema=True)
        self.sdk = FakeSdk()
        self.state = FakeSyncState()
        self.ready = True
        self.login = True
        self.profile = {"planned_bedtime": "", "sleep_target_hours": "8"}

        @contextlib.contextmanager
        def session():
            yield self.sdk

        # A save's push runs in place here.
        self.push = GarminSleepPushService(
            self.manager,
            session,
            self.state,
            lambda: self.ready,
            lambda: NOW,
            lambda _db: self.profile,
            start=lambda run: run(),
            login_configured=lambda _db: self.login,
        )

    def save(self, push=True, **changes):
        before = dict(self.profile)
        self.profile = {**self.profile, **changes}
        with self.manager.unit_of_work() as db:
            return self.push.changed(db, before, self.profile, push)

    def link(self):
        with self.manager.reader() as db:
            return RemoteLinkRepository().get(
                db, RemoteEntityKind.SLEEP_SCHEDULE, "profile", "garmin"
            )

    def state_now(self):
        with self.manager.reader() as db:
            return push_state(db)

    def test_the_bedtime_and_target_set_sleep_and_default_day_windows(self):
        self.assertEqual(self.save(planned_bedtime="22:30"), "running")
        (write,) = self.sdk.writes()
        changes = write[1]
        self.assertEqual(
            (changes["userSleep"]["sleepTime"], changes["userSleep"]["wakeTime"]),
            (81000, 23400),
        )
        # The weekday window had the old default and follows; the weekend stays.
        windows = changes["userSleepWindows"]
        self.assertEqual(windows[0]["startSleepTimeSecondsFromMidnight"], 81000)
        self.assertEqual(windows[1], WEEKEND)
        self.assertEqual(self.state_now()["kept_days"], 1)
        self.assertEqual(self.state_now()["outcomes"], {"profile": "sent"})
        self.assertEqual(self.link().sync_state, RemoteLinkState.SYNCED)
        # A later target change moves the windows the app set, never the weekend.
        self.save(sleep_target_hours="7.5")
        changes = self.sdk.writes()[-1][1]
        self.assertEqual(changes["userSleep"]["wakeTime"], 21600)
        self.assertEqual(
            changes["userSleepWindows"][0]["endSleepTimeSecondsFromMidnight"], 21600
        )
        self.assertEqual(changes["userSleepWindows"][1], WEEKEND)

    def test_an_empty_bedtime_or_target_or_no_login_writes_nothing(self):
        self.assertIsNone(self.save(planned_bedtime=""))
        self.assertIsNone(self.save(planned_bedtime="22:30", sleep_target_hours=""))
        self.login = False
        self.assertIsNone(self.save(sleep_target_hours="8"))
        self.assertEqual(self.sdk.writes(), [])
        self.assertIsNone(wanted_times({"planned_bedtime": "22:30"}))
        self.assertEqual(
            wanted_times({"planned_bedtime": "22:30", "sleep_target_hours": "8"}),
            "81000|23400",
        )

    def test_an_answer_without_sleep_times_writes_nothing(self):
        del self.sdk.settings["userSleep"]
        self.save(planned_bedtime="22:30")
        self.assertEqual(self.sdk.writes(), [])
        self.assertEqual(self.state_now()["outcomes"], {"profile": "unsupported"})
        with self.manager.reader() as db:
            self.assertEqual(summarize_sleep_push(db)["unsupported"], 1)
        # Nothing waits: the refresh asks Garmin no more (review).
        self.assertIsNone(self.link())
        self.assertEqual(self.push.retry_pending(), 0)

    def test_an_undone_first_bedtime_puts_garmins_times_back(self):
        self.save(planned_bedtime="22:30")
        self.assertEqual(self.link().remote_external_id, "79200|23400")
        # A plain clear in the form writes nothing.
        self.assertIsNone(self.save(planned_bedtime=""))
        self.save(planned_bedtime="22:30")
        # The undo of the first bedtime: the refresh restores Garmin's own times,
        # in userSleep and in the windows that hold the app's, never the weekend.
        self.assertEqual(self.save(push=False, planned_bedtime=""), "pending")
        self.push.retry_pending()
        changes = self.sdk.writes()[-1][1]
        self.assertEqual(
            (changes["userSleep"]["sleepTime"], changes["userSleep"]["wakeTime"]),
            (79200, 23400),
        )
        self.assertEqual(changes["userSleepWindows"][0], WEEKDAY)
        self.assertEqual(changes["userSleepWindows"][1], WEEKEND)
        self.assertIsNone(self.link())

    def test_a_bedtime_from_before_the_login_goes_with_the_first_refresh(self):
        self.login = False
        self.assertIsNone(self.save(planned_bedtime="22:30"))
        self.login = True
        self.assertEqual(self.push.retry_pending(), 1)
        self.assertEqual(len(self.sdk.writes()), 1)
        # Only once: a later refresh asks Garmin no more.
        self.assertEqual(self.push.retry_pending(), 0)

    def test_times_garmin_holds_are_not_written_again(self):
        self.save(planned_bedtime="22:30")
        # A second save of the same times in one turn (profile and thresholds).
        with self.manager.unit_of_work() as db:
            self.push.changed(db, self.profile, self.profile)
        self.assertEqual(len(self.sdk.writes()), 1)

    def test_a_failure_or_undo_waits_for_the_refresh(self):
        self.sdk.fail = TimeoutError("lost")
        self.save(planned_bedtime="22:30")
        self.assertEqual(self.link().sync_state, RemoteLinkState.PENDING)
        self.sdk.fail = None
        self.assertEqual(self.push.retry_pending(), 1)
        self.assertEqual(self.link().sync_state, RemoteLinkState.SYNCED)
        # An undo marks the times pending; the refresh writes them.
        self.assertEqual(self.save(push=False, planned_bedtime="23:00"), "pending")
        self.assertEqual(len(self.sdk.writes()), 2)
        self.push.retry_pending()
        self.assertEqual(self.sdk.writes()[-1][1]["userSleep"]["sleepTime"], 82800)

    def test_the_refresh_job_retries_the_sleep_times(self):
        jobs = SimpleNamespace(execute=lambda job, payload, reason: {"status": "ok"})
        retried = []
        adapter = GarminJobAdapter(
            jobs=jobs,
            sleep_push=SimpleNamespace(retry_pending=lambda: retried.append(1)),
        )
        adapter.execute({}, {}, "manual", job_type="refresh")
        self.assertEqual(retried, [1])


if __name__ == "__main__":
    unittest.main()
