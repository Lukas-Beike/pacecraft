"""The check-in illness mirrored to Garmin Connect's lifestyle log (#4802).

Garmin is a mocked SDK: no request leaves the test.
"""

import contextlib
import unittest
from datetime import UTC, date, datetime
from types import SimpleNamespace

from support import temp_database

from backend.athlete.checkins import CheckinService
from backend.canonical.vocabulary import RemoteEntityKind, RemoteLinkState
from backend.db.remote_links import RemoteLinkRepository
from backend.db.repositories import CheckinRepository
from backend.sync.executor import GarminJobAdapter
from backend.sync.garmin_illness_push import (
    GarminIllnessPushService,
    summarize_illness_push,
)

NOW = datetime(2026, 11, 16, 10, 0, tzinfo=UTC)
DAY = "2026-11-16"
BEHAVIOURS = [
    {"behaviourId": 7, "name": "Alcohol", "category": "ALCOHOL", "tracked": True},
    {"behaviourId": 9, "name": "Illness", "category": "ILLNESS", "tracked": True},
]


class FakeSdk:
    """Garmin's lifestyle log per behaviour and day, as the SDK writes it."""

    def __init__(self) -> None:
        self.behaviours = [dict(item) for item in BEHAVIOURS]
        self.log: dict[tuple[int, str], str] = {}
        self.calls: list[tuple] = []
        self.fail: Exception | None = None

    def get_lifestyle_behaviors(self, cdate):
        self.calls.append(("read", cdate))
        return [dict(item) for item in self.behaviours]

    def log_lifestyle_behavior(self, behavior_id, cdate, logged=True):
        self.calls.append(("log", behavior_id, cdate, logged))
        if self.fail:
            raise self.fail
        self.log[(behavior_id, cdate)] = "YES" if logged else "NO"

    def clear_lifestyle_behavior_log(self, behavior_id, cdate):
        self.calls.append(("clear", behavior_id, cdate))
        self.log.pop((behavior_id, cdate), None)

    def writes(self):
        return [call for call in self.calls if call[0] != "read"]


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


class GarminIllnessPushTests(unittest.TestCase):
    def setUp(self):
        self.manager = temp_database(self, schema=True)
        self.sdk = FakeSdk()
        self.state = FakeSyncState()
        self.ready = True
        self.login = True
        holder: dict[str, CheckinService] = {}

        @contextlib.contextmanager
        def session():
            yield self.sdk

        # A save's push runs in place here.
        self.push = GarminIllnessPushService(
            self.manager,
            session,
            self.state,
            lambda: self.ready,
            lambda: NOW,
            lambda db, day: holder["checkins"].reports_illness(db, day),
            start=lambda run: run(),
            login_configured=lambda _db: self.login,
        )
        self.checkins = CheckinService(
            self.manager,
            CheckinRepository(lambda: NOW.isoformat()),
            lambda: date(2026, 11, 16),
            on_change=self.push.changed,
        )
        holder["checkins"] = self.checkins

    def link(self, day=DAY):
        with self.manager.reader() as db:
            return RemoteLinkRepository().get(
                db, RemoteEntityKind.LIFESTYLE_ILLNESS, day, "garmin"
            )

    def counts(self):
        with self.manager.reader() as db:
            return summarize_illness_push(db)

    def test_an_illness_logs_yes_and_its_removal_clears_the_day(self):
        self.checkins.save({"checkin_date": DAY, "illness": "Erkältung"})
        self.assertEqual(self.sdk.writes(), [("log", 9, DAY, True)])
        link = self.link()
        self.assertEqual(
            (link.sync_state, link.remote_id), (RemoteLinkState.SYNCED, f"9:{DAY}")
        )
        # Another save of the same day writes the same entry, harmlessly.
        self.checkins.save({"checkin_date": DAY, "illness": "Erkältung", "stress": 3})
        self.checkins.save({"checkin_date": DAY, "illness": "keine"})
        self.assertEqual(self.sdk.writes()[-1], ("clear", 9, DAY))
        self.assertIsNone(self.link())
        self.assertEqual(self.counts()["cleared"], 1)

    def test_a_day_without_illness_or_without_login_writes_nothing(self):
        self.checkins.save({"checkin_date": DAY, "stress": 2})
        self.login = False
        self.checkins.save({"checkin_date": DAY, "illness": "Fieber"})
        self.assertEqual(self.sdk.writes(), [])
        self.assertIsNone(self.link())

    def test_an_untracked_illness_behaviour_is_never_written_or_tracked(self):
        self.sdk.behaviours[1]["tracked"] = False
        self.checkins.save({"checkin_date": DAY, "illness": "Fieber"})
        self.assertEqual(self.sdk.writes(), [])
        self.assertIsNone(self.link())
        self.assertEqual(self.counts()["not_tracked"], 1)

    def test_a_failure_or_pause_waits_for_the_refresh(self):
        error = Exception("rate limited")
        error.response = SimpleNamespace(status_code=429)  # type: ignore[attr-defined]
        self.sdk.fail = error
        self.checkins.save({"checkin_date": DAY, "illness": "Fieber"})
        self.assertEqual(self.link().sync_state, RemoteLinkState.PENDING)
        self.sdk.fail = None
        self.assertEqual(self.push.retry_pending(), 0)  # the pause holds
        self.state.limited_at = None
        self.assertEqual(self.push.retry_pending(), 1)
        self.assertEqual(self.link().sync_state, RemoteLinkState.SYNCED)

    def test_an_undo_reaches_garmin_with_the_next_refresh(self):
        saved = self.checkins.save({"checkin_date": DAY, "illness": "Fieber"})
        with self.manager.unit_of_work() as db:
            self.checkins.restore_in_transaction(db, DAY, saved["checkin"], None)
        self.assertEqual(len(self.sdk.writes()), 1)
        self.assertEqual(self.link().sync_state, RemoteLinkState.PENDING)
        self.push.retry_pending()
        self.assertEqual(self.sdk.writes()[-1], ("clear", 9, DAY))

    def test_two_ill_days_both_settle_and_each_clears_alone(self):
        # The behaviour is the same on every day: each day's link stays unique.
        self.checkins.save({"checkin_date": "2026-11-15", "illness": "Fieber"})
        self.checkins.save({"checkin_date": DAY, "illness": "Fieber"})
        self.assertEqual(self.link(DAY).sync_state, RemoteLinkState.SYNCED)
        self.checkins.save({"checkin_date": DAY, "illness": "keine"})
        self.assertEqual(self.sdk.writes()[-1], ("clear", 9, DAY))
        self.assertEqual(self.link("2026-11-15").sync_state, RemoteLinkState.SYNCED)
        self.assertIn((9, "2026-11-15"), self.sdk.log)

    def test_an_undo_during_the_push_keeps_the_day_pending(self):
        log = self.sdk.log_lifestyle_behavior

        def undone_meanwhile(behavior_id, cdate, logged=True):
            log(behavior_id, cdate, logged)
            with self.manager.unit_of_work() as db:
                self.checkins.restore_in_transaction(db, DAY, None, None)

        self.sdk.log_lifestyle_behavior = undone_meanwhile
        self.checkins.save({"checkin_date": DAY, "illness": "Fieber"})
        # Garmin holds the log, the check-in no illness: the refresh clears it.
        self.assertEqual(self.link().sync_state, RemoteLinkState.PENDING)
        self.sdk.log_lifestyle_behavior = log
        self.push.retry_pending()
        self.assertEqual(self.sdk.writes()[-1], ("clear", 9, DAY))
        self.assertIsNone(self.link())

    def test_a_lost_log_is_cleared_when_the_illness_goes_before_the_retry(self):
        self.sdk.fail = TimeoutError("lost")
        self.checkins.save({"checkin_date": DAY, "illness": "Fieber"})
        self.assertEqual(self.link().baseline_hash, "sending")
        self.sdk.fail = None
        self.checkins.save({"checkin_date": DAY, "illness": "keine"})
        self.assertEqual(self.sdk.writes()[-1], ("clear", 9, DAY))
        self.assertIsNone(self.link())

    def test_the_refresh_job_retries_the_pending_days(self):
        jobs = SimpleNamespace(execute=lambda job, payload, reason: {"status": "ok"})
        retried = []
        adapter = GarminJobAdapter(
            jobs=jobs,
            illness_push=SimpleNamespace(retry_pending=lambda: retried.append(1)),
        )
        adapter.execute({}, {}, "manual", job_type="refresh")
        self.assertEqual(retried, [1])


if __name__ == "__main__":
    unittest.main()
