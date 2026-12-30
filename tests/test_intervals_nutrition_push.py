"""A diary day's totals mirrored to the Intervals.icu wellness record (#4867).

Intervals.icu is a mocked client: no request leaves the test.
"""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch

from nutrition_service_support import build_nutrition_services
from support import temp_database

from backend.canonical.vocabulary import RemoteLinkState
from backend.coach.mcp_snapshots import McpSnapshotStore, capture, changed_rows
from backend.db.remote_links import RemoteLink, RemoteLinkRepository
from backend.db.repositories import KeyValueRepository
from backend.diagnostics.provider_sync import summarize_provider_sync
from backend.errors import AppError
from backend.sync.intervals_nutrition_push import (
    BACKFILL_KEY,
    COUNTS_KEY,
    INTERVALS,
    KIND,
    OK_KEY,
    PENDING,
    SENT,
    UNCHANGED,
    IntervalsNutritionPush,
    summarize_nutrition_push,
)

DAY = "2026-12-09"
OTHER = "2026-12-08"
SECRET = "fake-intervals-error-text-123"
# What Intervals.icu takes to empty the four fields (#5175).
CLEARED = {"kcalConsumed": -1, "carbohydrates": -1, "protein": -1, "fatTotal": -1}


def meal(day: str = DAY, kcal: int = 600, **values: Any) -> dict[str, Any]:
    return {
        "meal_date": day,
        "meal_type": "lunch",
        "description": "Rice bowl",
        "kcal": kcal,
        "carbs_g": 80,
        "protein_g": 20.3,
        "fat_g": 10,
        **values,
    }


class FakeClient:
    def __init__(self) -> None:
        self.puts: list[tuple[str, dict[str, Any]]] = []
        self.fail: Exception | None = None
        self.fail_days: dict[str, Exception] = {}
        self.tried: list[str] = []
        self.during: Any = None

    def put_nutrition_totals(self, day: str, fields: dict[str, Any]) -> None:
        if self.during is not None:
            self.during()
        self.tried.append(day)
        if error := self.fail or self.fail_days.get(day):
            raise error
        self.puts.append((day, dict(fields)))


class IntervalsNutritionPushTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, schema=True)
        self.now = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
        self.client = FakeClient()
        self.configured = True
        self.athlete_id = "a-1"
        self.deferred: list[Any] | None = None
        self.push = IntervalsNutritionPush(
            lambda: self.manager,
            lambda: self.client,
            lambda: self.configured,
            lambda: self.now,
            start=self.start,
            athlete_id=lambda: self.athlete_id,
        )
        self.diary, _ = build_nutrition_services(
            self.manager,
            lambda: self.now.isoformat(),
            lambda: self.now,
            on_change=self.push.changed,
        )

    def start(self, run: Any) -> None:
        if self.deferred is None:
            run()
        else:
            self.deferred.append(run)

    def read(self, work: Any) -> Any:
        with self.manager.reader() as db:
            return work(db)

    def link(self, day: str = DAY) -> Any:
        return self.read(
            lambda db: RemoteLinkRepository().get(db, KIND, day, INTERVALS)
        )

    def counts(self) -> dict[str, Any]:
        return self.read(summarize_nutrition_push)

    def test_a_meal_sends_the_days_totals_and_the_answer_carries_a_receipt(self):
        saved = self.diary.log_meal(meal())
        self.assertEqual("pending", saved["remote_intervals"])
        self.assertEqual(
            [
                (
                    DAY,
                    {
                        "kcalConsumed": 600,
                        "carbohydrates": 80.0,
                        "protein": 20.3,
                        "fatTotal": 10.0,
                    },
                )
            ],
            self.client.puts,
        )
        self.assertIs(RemoteLinkState.SYNCED, self.link().sync_state)
        self.assertEqual(1, self.counts()["sent"])

    def test_the_second_meal_overwrites_with_the_days_sum_and_a_resend_is_idempotent(
        self,
    ):
        self.diary.log_meal(meal())
        self.diary.log_meal(meal(kcal=400, description="Soup"))
        self.assertEqual(1000, self.client.puts[-1][1]["kcalConsumed"])
        before = len(self.client.puts)
        self.assertEqual(UNCHANGED, self.push.push(DAY))
        self.assertEqual(before, len(self.client.puts))

    def test_an_emptied_day_is_cleared_once(self):
        saved = self.diary.log_meal(meal())
        deleted = self.diary.delete_meal(saved["id"])
        self.assertEqual("pending", deleted["remote_intervals"])
        self.assertEqual((DAY, CLEARED), self.client.puts[-1])
        before = len(self.client.puts)
        self.assertEqual(UNCHANGED, self.push.push(DAY))
        self.push.retry_pending()
        self.assertEqual(before, len(self.client.puts))
        # A day with entries keeps a real 0 in a single field (#5175).
        self.diary.log_meal(meal(fat_g=0))
        self.assertEqual(
            {
                "kcalConsumed": 600,
                "carbohydrates": 80.0,
                "protein": 20.3,
                "fatTotal": 0.0,
            },
            self.client.puts[-1][1],
        )

    def test_a_day_whose_entries_add_up_to_nothing_is_cleared_too(self):
        # #5175: only a black coffee is left after totals were sent.
        saved = self.diary.log_meal(meal())
        nothing = {"kcal": 0, "carbs_g": 0, "protein_g": 0, "fat_g": 0}
        self.diary.correct_meal(saved["id"], nothing)
        self.assertEqual((DAY, CLEARED), self.client.puts[-1])
        self.assertIs(RemoteLinkState.SYNCED, self.link().sync_state)

    def test_an_emptied_day_pending_since_before_the_update_is_cleared_by_a_tick(self):
        # #5175: production's state, an empty diary day whose link still holds
        # the totals sent earlier; the first tick needs no manual step.
        self.push.retry_pending()
        with self.manager.unit_of_work() as db:
            RemoteLinkRepository().upsert(
                db,
                RemoteLink(
                    KIND,
                    OTHER,
                    INTERVALS,
                    RemoteLinkState.PENDING,
                    remote_id=OTHER,
                    baseline_hash="700|1.0|2.0|3.0",
                ),
            )
        self.push.retry_pending()
        self.assertEqual([(OTHER, CLEARED)], self.client.puts)
        self.assertIs(RemoteLinkState.SYNCED, self.link(OTHER).sync_state)
        self.assertEqual(0, self.counts()["pending_days"])

    def test_a_rejected_day_waits_a_day_and_never_blocks_the_others(self):
        # #5175: five rejected days, as many as a tick retries, before a sixth.
        self.push.retry_pending()
        rejected = [f"2026-12-0{number}" for number in range(3, 8)]
        self.client.fail = AppError(503, SECRET, upstream_status=503)
        for day in (*rejected, OTHER):
            self.diary.log_meal(meal(day))
        self.client.fail = None
        self.client.fail_days = {
            day: AppError(502, SECRET, upstream_status=status)
            for day, status in zip(rejected, (422, 400, 404, 409, 422), strict=True)
        }
        self.client.tried.clear()
        self.push.retry_pending()
        self.assertEqual(rejected, self.client.tried)
        # The rejected days take no place in the next ticks of the day.
        self.push.retry_pending()
        self.push.retry_pending()
        self.assertEqual([*rejected, OTHER], self.client.tried)
        self.assertIs(RemoteLinkState.SYNCED, self.link(OTHER).sync_state)
        # They stay pending, so the diagnostics and the freshness show them.
        self.assertEqual(5, self.counts()["pending_days"])
        fresh = self.read(summarize_provider_sync)[INTERVALS]["last_sync_at"]
        self.now += timedelta(hours=11)
        self.push.retry_pending()
        self.assertEqual(
            fresh, self.read(summarize_provider_sync)[INTERVALS]["last_sync_at"]
        )
        self.assertEqual(6, len(self.client.tried))
        # A diary change goes out at once; if the service fails then, the new
        # totals are retried the same day.
        self.client.fail_days[rejected[0]] = AppError(503, SECRET, upstream_status=503)
        self.diary.log_meal(meal(rejected[0], kcal=100))
        self.assertEqual(7, len(self.client.tried))
        del self.client.fail_days[rejected[0]]
        self.push.retry_pending()
        day, fields = self.client.puts[-1]
        self.assertEqual((rejected[0], 700), (day, fields["kcalConsumed"]))
        # The next local day tries the still rejected days once more.
        self.client.tried.clear()
        self.now += timedelta(hours=2)
        self.push.retry_pending()
        self.push.retry_pending()
        self.assertEqual(rejected[1:], self.client.tried)
        # A corrected athlete id does not wait: the next tick sends them.
        self.client.fail_days = {}
        self.athlete_id = "a-2"
        self.push.retry_pending()
        self.assertEqual(0, self.counts()["pending_days"])

    def test_a_draft_meal_is_never_sent_until_it_is_eaten(self):
        # #4932: a draft changes no total and marks nothing pending; editing
        # or deleting it neither. Confirmed, it is sent with the day's sum.
        self.diary.log_meal(meal())
        before = list(self.client.puts)
        draft = self.diary.log_meal(meal(kcal=900, description="Plan", planned=True))
        self.assertTrue(draft["planned"])
        self.assertNotIn("remote_intervals", draft)
        self.diary.correct_meal(draft["id"], {"kcal": 950})
        self.assertEqual(before, self.client.puts)
        self.assertEqual(UNCHANGED, self.push.push(DAY))
        self.assertEqual(600, self.client.puts[-1][1]["kcalConsumed"])
        eaten = self.diary.confirm_draft(draft["id"])
        self.assertFalse(eaten["planned"])
        self.assertEqual("pending", eaten["remote_intervals"])
        self.assertEqual(1550, self.client.puts[-1][1]["kcalConsumed"])
        other = self.diary.log_meal(meal(kcal=300, description="Snack", planned=True))
        self.diary.delete_meal(other["id"])
        self.assertEqual(1550, self.client.puts[-1][1]["kcalConsumed"])

    def test_a_day_never_sent_and_empty_sends_nothing(self):
        self.assertEqual(UNCHANGED, self.push.push("2026-01-01"))
        self.assertEqual([], self.client.puts)
        self.assertIsNone(self.link("2026-01-01"))

    def test_moving_a_meal_to_another_day_rewrites_both_days(self):
        saved = self.diary.log_meal(meal())
        self.diary.correct_meal(saved["id"], {"meal_date": OTHER})
        sent = {day: fields["kcalConsumed"] for day, fields in self.client.puts}
        self.assertEqual({DAY: -1, OTHER: 600}, sent)

    def test_an_undone_change_sends_the_restored_totals(self):
        saved = self.diary.log_meal(meal())
        with self.manager.unit_of_work() as db:
            self.diary.restore_in_transaction(db, saved["id"], saved, None)
        self.assertEqual(CLEARED, self.client.puts[-1][1])
        with self.manager.unit_of_work() as db:
            self.diary.restore_in_transaction(db, saved["id"], None, saved)
        self.assertEqual(600, self.client.puts[-1][1]["kcalConsumed"])

    def test_a_failed_push_stays_pending_counts_by_class_and_retries(self):
        self.client.fail = AppError(
            503,
            SECRET,
            reason="provider_http_error",
            upstream_status=503,
        )
        self.diary.log_meal(meal())
        self.assertIs(RemoteLinkState.PENDING, self.link().sync_state)
        counts = self.counts()
        self.assertEqual(
            (0, 1, {"upstream_unavailable": 1}),
            (counts["sent"], counts["pending_days"], counts["failed"]),
        )
        self.assertNotIn(SECRET, json.dumps(counts))
        # A failing service stops the tick after one request and is not fresh.
        self.assertEqual(1, self.push.retry_pending())
        self.assertIsNone(
            self.read(lambda db: summarize_provider_sync(db))[INTERVALS]["last_sync_at"]
        )
        self.client.fail = None
        self.assertEqual(1, self.push.retry_pending())
        counts = self.counts()
        self.assertEqual((1, 0), (counts["retried"], counts["pending_days"]))
        self.assertIs(RemoteLinkState.SYNCED, self.link().sync_state)

    def test_nothing_is_sent_without_an_intervals_connection(self):
        self.configured = False
        saved = self.diary.log_meal(meal())
        self.assertNotIn("remote_intervals", saved)
        self.assertEqual(([], None), (self.client.puts, self.link()))
        self.assertEqual(0, self.push.retry_pending())

    def test_the_one_time_backfill_sends_the_last_seven_days_with_entries(self):
        self.configured = False
        for day in ("2026-12-09", "2026-12-04", "2026-12-02"):
            self.diary.log_meal(meal(day))
        self.configured = True
        self.push.retry_pending()
        self.assertEqual(
            ["2026-12-04", "2026-12-09"], sorted(day for day, _ in self.client.puts)
        )
        self.assertIsNotNone(
            self.read(lambda db: KeyValueRepository(lambda: "").get(db, BACKFILL_KEY))
        )
        before = len(self.client.puts)
        self.push.retry_pending()
        self.assertEqual(before, len(self.client.puts))

    def test_a_day_without_diary_changes_stays_fresh_and_a_stuck_day_does_not(self):
        def freshness() -> str | None:
            return self.read(summarize_provider_sync)[INTERVALS]["last_sync_at"]

        self.push.retry_pending()
        first = freshness()
        self.assertEqual(self.now.isoformat(), first)
        # An idle tick within the hour writes nothing more.
        self.now += timedelta(minutes=5)
        self.push.retry_pending()
        self.assertEqual(first, freshness())
        # Later it refreshes, although no diary change happened.
        self.now += timedelta(hours=2)
        self.push.retry_pending()
        self.assertEqual(self.now.isoformat(), freshness())
        # A pending day that cannot be sent stops the mark.
        self.client.fail = AppError(502, SECRET, upstream_status=401)
        self.diary.log_meal(meal())
        stuck = freshness()
        self.now += timedelta(hours=40)
        self.push.retry_pending()
        self.assertEqual(stuck, freshness())
        self.assertEqual({"upstream_auth": 2}, self.counts()["failed"])

    def test_a_change_during_the_request_leaves_the_day_pending(self):
        self.deferred = []
        self.diary.log_meal(meal())
        first = self.deferred.pop()
        self.client.during = lambda: self.diary.log_meal(meal(kcal=100))
        first()
        # The request sent 600 while the diary already held 700: still pending.
        self.client.during = None
        self.assertEqual([600], [f["kcalConsumed"] for _, f in self.client.puts])
        self.assertIs(RemoteLinkState.PENDING, self.link().sync_state)
        self.deferred.pop()()
        self.assertEqual(700, self.client.puts[-1][1]["kcalConsumed"])
        self.assertIs(RemoteLinkState.SYNCED, self.link().sync_state)

    def test_an_undone_mcp_meal_delete_sends_the_restored_totals(self):
        # The turn undo restores the snapshot row with raw SQL, not through the
        # diary, so the snapshot store tells the push the day (#4867 review).
        saved = self.diary.log_meal(meal())
        store = McpSnapshotStore(
            KeyValueRepository(lambda: self.now.isoformat()), self.push.changed
        )
        with self.manager.unit_of_work() as db:
            before = capture(db, "delete_nutrition_entry", {"id": saved["id"]})
        self.diary.delete_meal(saved["id"])
        self.assertEqual(CLEARED, self.client.puts[-1][1])
        with self.manager.unit_of_work() as db:
            after = capture(db, "delete_nutrition_entry", {"id": saved["id"]})
            reference = store.store(
                db, "turn-1", changed_rows(before, after), "2026-01-01"
            )
            store.restore(db, reference)
        self.assertEqual(600, self.client.puts[-1][1]["kcalConsumed"])
        self.assertIs(RemoteLinkState.SYNCED, self.link().sync_state)

    def test_a_new_connection_backfills_again_and_reconciles_an_emptied_day(self):
        saved = self.diary.log_meal(meal())
        self.push.retry_pending()
        self.assertTrue(self.counts()["backfill_done"])
        self.configured = False
        self.push.retry_pending()
        self.assertFalse(self.counts()["backfill_done"])
        # Changed while not connected: nothing is marked, nothing is sent.
        self.diary.delete_meal(saved["id"])
        self.diary.log_meal(meal(OTHER, kcal=300))
        self.assertEqual(1, len(self.client.puts))
        self.configured = True
        self.push.retry_pending()
        sent = {day: fields["kcalConsumed"] for day, fields in self.client.puts[1:]}
        self.assertEqual({DAY: -1, OTHER: 300}, sent)

    def test_a_restore_resends_the_last_seven_days_of_the_restored_diary(self):
        old = "2026-12-01"
        self.diary.log_meal(meal(DAY))
        self.diary.log_meal(meal(OTHER, kcal=300))
        self.push.retry_pending()
        # The restored backup says a since-emptied day and an old day are synced.
        stale = RemoteLinkRepository()
        for day in ("2026-12-05", old):
            with self.manager.unit_of_work() as db:
                stale.upsert(
                    db,
                    RemoteLink(
                        KIND,
                        day,
                        INTERVALS,
                        RemoteLinkState.SYNCED,
                        remote_id=day,
                        baseline_hash="700|1.0|2.0|3.0",
                    ),
                )
        self.client.puts.clear()

        self.push.resend_after_restore()
        self.push.retry_pending()

        sent = {day: fields for day, fields in self.client.puts}
        self.assertEqual(3, len(self.client.puts))
        self.assertEqual(
            {DAY: 600, OTHER: 300, "2026-12-05": -1},
            {day: fields["kcalConsumed"] for day, fields in sent.items()},
        )
        for fields in sent.values():
            self.assertEqual(
                {"kcalConsumed", "carbohydrates", "protein", "fatTotal"}, set(fields)
            )
        self.assertIs(RemoteLinkState.SYNCED, self.link().sync_state)
        self.assertEqual(0, self.counts()["pending_days"])
        self.assertEqual("700|1.0|2.0|3.0", self.link(old).baseline_hash)
        # Settled: the next tick sends nothing more.
        self.client.puts.clear()
        self.push.retry_pending()
        self.assertEqual([], self.client.puts)

    def test_a_restore_also_corrects_a_day_only_the_replaced_diary_held(self):
        self.diary.log_meal(meal(DAY))
        self.diary.log_meal(meal(OTHER, kcal=300))
        replaced = self.push.days_before_restore()
        self.assertEqual([OTHER, DAY], replaced)
        # The restored backup never knew today: no entry, no link.
        with self.manager.unit_of_work() as db:
            db.execute("DELETE FROM nutrition_logs WHERE meal_date = ?", (DAY,))
            RemoteLinkRepository().delete(db, KIND, DAY, INTERVALS)
        self.client.puts.clear()

        self.push.resend_after_restore(replaced)
        self.push.retry_pending()

        self.assertEqual(
            {DAY: -1, OTHER: 300},
            {day: fields["kcalConsumed"] for day, fields in self.client.puts},
        )

    def test_an_unreadable_replaced_diary_is_logged_and_never_stops_a_restore(self):
        with (
            patch.object(self.manager, "reader", side_effect=OSError("secret")),
            self.assertLogs("intervals_coach", "WARNING") as logged,
        ):
            self.assertEqual([], self.push.days_before_restore())
        self.assertIn("OSError", str(logged.records[0].context))
        self.assertNotIn("secret", str(logged.records[0].__dict__))

    def test_a_restore_marks_nothing_without_an_intervals_connection(self):
        self.diary.log_meal(meal())
        self.configured = False
        self.push.resend_after_restore([DAY, OTHER])
        self.assertIsNone(self.link(OTHER))
        self.assertIs(RemoteLinkState.SYNCED, self.link().sync_state)

    def test_the_counts_hold_numbers_only(self):
        self.diary.log_meal(meal())
        stored = self.read(
            lambda db: KeyValueRepository(lambda: "").get(db, COUNTS_KEY)
        )
        self.assertEqual({"sent": 1}, json.loads(stored))
        self.assertEqual(
            {
                "sent",
                "retried",
                "failed",
                "synced_days",
                "pending_days",
                "backfill_done",
            },
            set(self.counts()),
        )
        self.assertEqual("sent", SENT)
        self.assertEqual("pending", PENDING)
        self.assertEqual("intervals_nutrition_push_ok_at", OK_KEY)


if __name__ == "__main__":
    unittest.main()
