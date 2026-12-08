"""The diary meals mirrored to Garmin Connect's food log on save (#4802).

Garmin is a mocked SDK: no request leaves the test.
"""

import contextlib
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock

from nutrition_service_support import build_nutrition_services
from support import temp_database

from backend.canonical.vocabulary import RemoteEntityKind, RemoteLinkState
from backend.db.remote_links import RemoteLinkRepository
from backend.providers.garmin_capability import capability_failure_class
from backend.sync.executor import GarminJobAdapter
from backend.sync.garmin_nutrition_push import (
    BACKFILL_KEY,
    GarminNutritionPushService,
    _key_tree,
    _Shape,
    push_state,
    quick_add,
    summarize_nutrition_push,
)

NOW = datetime(2026, 11, 16, 10, 0, tzinfo=UTC)
DAY = "2026-11-16"
MEALS = {
    "meals": [
        {"mealId": 11, "mealName": "Breakfast", "startTime": "04:00:00", "endTime": "11:00:00"},
        {"mealId": 12, "mealName": "Lunch", "startTime": "11:00:00", "endTime": "15:00:00"},
        {"mealId": 13, "mealName": "Dinner", "startTime": "18:00:00", "endTime": "23:00:00"},
        {"mealId": 14, "mealName": "Snacks", "startTime": "00:00:00", "endTime": "23:59:00"},
    ]
}  # fmt: skip


class FakeSdk:
    """Garmin's food log per day, as the SDK reads and writes it."""

    def __init__(self) -> None:
        self.days: dict[str, list[dict]] = {}
        self.calls: list[tuple] = []
        self.fail: Exception | None = None
        # Garmin keeps the add but the answer is lost (a timeout).
        self.fail_after_add: Exception | None = None
        self.answer_log_id = True
        self._next = 500

    def get_nutrition_daily_meals(self, cdate):
        self.calls.append(("meals", cdate))
        return MEALS

    def quick_add_food(self, cdate, meal_id, calories, name=None, carbs=None,
                       protein=None, fat=None, meal_time=None):  # fmt: skip
        self.calls.append(
            ("add", cdate, meal_id, calories, name, carbs, protein, fat, meal_time)
        )
        if self.fail:
            raise self.fail
        self._next += 1
        item = {"logId": str(self._next), "logCategory": "QUICK_ADD", "name": name,
                "mealTime": meal_time, "mealId": meal_id, "calories": calories}  # fmt: skip
        self.days.setdefault(cdate, []).append(item)
        if self.fail_after_add:
            raise self.fail_after_add
        return {"logId": item["logId"]} if self.answer_log_id else None

    def get_nutrition_daily_food_log(self, cdate):
        self.calls.append(("read", cdate))
        return {
            "meals": [
                {"loggedFoods": [dict(item) for item in self.days.get(cdate, [])]}
            ]
        }

    def delete_food_logs(self, cdate, log_ids):
        self.calls.append(("delete", cdate, log_ids))
        if self.fail:
            raise self.fail
        items = self.days.get(cdate, [])
        kept = [item for item in items if item["logId"] != log_ids]
        if len(kept) == len(items):
            raise ValueError("no logged food")
        self.days[cdate] = kept

    def writes(self):
        return [call for call in self.calls if call[0] in ("add", "delete")]


class FakeSyncState:
    def __init__(self) -> None:
        self.limited_at: datetime | None = None
        self.unsupported = 0

    def last_rate_limit(self):
        return self.limited_at

    def capability_allowed(self, source):
        return self.unsupported < 3  # the ladder's three in a row

    def record_capability_success(self, source):
        self.unsupported = 0

    def record_capability_failure(self, source, error):
        if capability_failure_class(error) == "unsupported":
            self.unsupported += 1
        if getattr(getattr(error, "response", None), "status_code", None) == 429:
            self.limited_at = NOW


def _limited() -> Exception:
    error = Exception("rate limited")
    error.response = SimpleNamespace(status_code=429)  # type: ignore[attr-defined]
    return error


class GarminNutritionPushTests(unittest.TestCase):
    def setUp(self):
        self.manager = temp_database(self, schema=True)
        self.sdk = FakeSdk()
        self.state = FakeSyncState()
        self.ready = True
        # An SDK login is set up, whether or not it can write now.
        self.login = True

        @contextlib.contextmanager
        def session():
            yield self.sdk

        # A save's push runs in place here.
        self.push = GarminNutritionPushService(
            self.manager,
            session,
            self.state,
            lambda: self.ready,
            lambda: NOW,
            start=lambda run: run(),
            login_configured=lambda _db: self.login,
        )
        self.diary, _ = build_nutrition_services(
            self.manager, NOW.isoformat, lambda: NOW, on_change=self.push.changed
        )

    def log(self, **values):
        payload = {"meal_date": DAY, "meal_type": "lunch", "description": "Pasta",
                   "kcal": 650, "carbs_g": 90, "protein_g": 25, "fat_g": 12,
                   "meal_time": "12:10", **values}  # fmt: skip
        return self.diary.log_meal(payload)

    def link(self, entry_id):
        with self.manager.reader() as db:
            return RemoteLinkRepository().get(
                db, RemoteEntityKind.NUTRITION_ENTRY, entry_id, "garmin"
            )

    def counts(self):
        with self.manager.reader() as db:
            return summarize_nutrition_push(db)

    def test_a_saved_meal_is_one_quick_add_in_its_meal_at_its_time(self):
        entry = self.log()
        self.assertEqual(
            self.sdk.writes(),
            [("add", DAY, 12, 650, "Pasta", 90.0, 25.0, 12.0, "12:10:00")],
        )
        link = self.link(entry["id"])
        self.assertEqual(link.sync_state, RemoteLinkState.SYNCED)
        self.assertEqual(link.remote_id, "501")
        self.assertEqual(self.counts()["sent"], 1)
        # The save's receipt names its Garmin state, and the sync status how the
        # push ended (#4802); a removal's receipt too.
        self.assertEqual(entry["remote_garmin"], "running")
        with self.manager.reader() as db:
            state = push_state(db, NOW.date())
        self.assertEqual(state["outcomes"][entry["id"]], "sent")
        self.assertNotIn(entry["id"], state["running"])
        removed = self.diary.delete_meal(entry["id"])
        self.assertEqual(removed["remote_garmin"], "running")
        # A meal Garmin never gets shows no line (review).
        water = self.log(
            description="Wasser", kcal=0, carbs_g=None, protein_g=None, fat_g=None
        )
        self.assertNotIn("remote_garmin", water)
        # Without a Garmin login a receipt names nothing.
        self.login = False
        self.assertNotIn("remote_garmin", self.log(description="Brot"))
        # A pending meal older than the retry window is no longer listed.
        self.ready, self.login = False, True
        old = self.log(meal_date="2026-09-01", description="Alt")
        with self.manager.reader() as db:
            self.assertNotIn(old["id"], push_state(db, NOW.date())["pending"])

    def test_a_change_replaces_the_log_and_a_removal_deletes_it(self):
        entry = self.log()
        self.diary.update_meal(entry["id"], {"kcal": 700})
        self.assertEqual(self.sdk.writes()[1:], [
            ("delete", DAY, "501"),
            ("add", DAY, 12, 700, "Pasta", 90.0, 25.0, 12.0, "12:10:00"),
        ])  # fmt: skip
        self.diary.delete_meal(entry["id"])
        self.assertEqual(self.sdk.writes()[-1], ("delete", DAY, "502"))
        self.assertIsNone(self.link(entry["id"]))
        self.assertEqual(self.sdk.days[DAY], [])

    def test_an_unknown_time_takes_the_athletes_time_and_a_session_slot_is_a_snack(
        self,
    ):
        entry = {"meal_date": DAY, "meal_type": "dinner", "logged_time_known": 0,
                 "logged_at": f"{DAY}T12:00:00", "kcal": 500, "description": "x"}  # fmt: skip
        self.assertEqual(quick_add(entry).time, "18:30:00")
        slot = {**entry, "meal_type": "during_session"}
        self.assertEqual(
            (quick_add(slot).meal, quick_add(slot).time), ("snack", "15:30:00")
        )
        started = quick_add(slot, f"{DAY}T09:45:00")
        self.assertEqual(started.time, "09:45:00")

    def test_a_meal_without_kcal_or_macros_is_not_sent(self):
        entry = {"meal_date": DAY, "meal_type": "snack", "kcal": 0,
                 "description": "Wasser"}  # fmt: skip
        self.assertIsNone(quick_add(entry))
        self.log(kcal=0, carbs_g=None, protein_g=None, fat_g=None)
        self.assertEqual(self.sdk.writes(), [])

    def test_a_lost_answer_is_found_and_linked_never_sent_twice(self):
        self.sdk.answer_log_id = False
        self.sdk.fail_after_add = TimeoutError("lost")
        entry = self.log()
        self.assertEqual(self.link(entry["id"]).sync_state, RemoteLinkState.PENDING)
        self.sdk.fail_after_add = None
        self.assertEqual(self.push.retry_pending(), 1)
        adds = [call for call in self.sdk.writes() if call[0] == "add"]
        self.assertEqual(len(adds), 1)
        self.assertEqual(self.link(entry["id"]).remote_id, "501")

    def test_nothing_is_written_while_paused_or_without_a_write_login(self):
        # Without any SDK login a meal gets no link at all.
        self.login = False
        self.assertIsNone(self.link(self.log(description="Brot")["id"]))
        self.login = True
        # A login that cannot write now keeps the meal pending for later.
        self.ready = False
        entry = self.log()
        self.assertEqual(self.link(entry["id"]).sync_state, RemoteLinkState.PENDING)
        # The failure count names why (#4831): the write gate, not Garmin.
        self.assertEqual(
            (self.counts()["failed"], self.counts()["failed_not_ready"]), (1, 1)
        )
        # Its receipt line ends pending (retried), never blank (Gitar).
        with self.manager.reader() as db:
            self.assertEqual(
                push_state(db, NOW.date())["outcomes"][entry["id"]], "pending"
            )
        self.ready = True
        self.sdk.fail = _limited()
        second = self.log(description="Reis")
        self.assertEqual(self.link(second["id"]).sync_state, RemoteLinkState.PENDING)
        self.assertEqual(self.counts()["failed_write"], 1)
        # The class of the failure is counted, never its text.
        self.assertEqual(self.counts()["error_Exception"], 1)
        self.sdk.fail = None
        # The pause holds: the refresh writes nothing.
        self.assertEqual(self.push.retry_pending(), 0)
        self.assertEqual(len(self.sdk.writes()), 1)
        # Once it ends, the refresh sends both waiting meals, and the one-time
        # backfill the meal saved without a login.
        self.state.limited_at = None
        self.assertEqual(self.push.retry_pending(), 3)
        self.assertEqual(self.link(entry["id"]).sync_state, RemoteLinkState.SYNCED)

    def test_the_backfill_sends_the_last_days_once_and_skips_linked_entries(self):
        # Meals saved before the release have no link.
        self.login = False
        first = self.log()
        self.log(meal_date="2026-11-01", description="Alt")
        self.login = True
        self.assertEqual(self.push.retry_pending(), 1)
        self.assertEqual(self.link(first["id"]).sync_state, RemoteLinkState.SYNCED)
        # The next refresh finds none left and ends the backfill for good.
        self.assertEqual(self.push.retry_pending(), 0)
        with self.manager.reader() as db:
            self.assertTrue(self.counts()["backfill_done"])
            self.assertIsNotNone(self.push._key_values.get(db, BACKFILL_KEY))
        self.login = False
        self.log(description="Neu")
        self.login = True
        self.assertEqual(self.push.retry_pending(), 0)
        self.assertEqual(len(self.sdk.writes()), 1)

    def test_an_undo_reaches_garmin_with_the_next_refresh(self):
        entry = self.log()
        with self.manager.unit_of_work() as db:
            self.diary.restore_in_transaction(db, entry["id"], entry, None)
        # The undo itself writes nothing; the entry waits for the refresh.
        self.assertEqual(len(self.sdk.writes()), 1)
        self.assertEqual(self.link(entry["id"]).sync_state, RemoteLinkState.PENDING)
        self.assertEqual(self.push.retry_pending(), 1)
        self.assertEqual(self.sdk.writes()[-1], ("delete", DAY, "501"))
        self.assertIsNone(self.link(entry["id"]))

    def test_an_accepted_add_not_found_yet_is_never_left_behind(self):
        self.sdk.answer_log_id = False
        hidden = self.sdk.get_nutrition_daily_food_log
        self.sdk.get_nutrition_daily_food_log = lambda cdate: {}
        entry = self.log()
        # Changed and then removed before the add can be found: kept pending.
        self.diary.update_meal(entry["id"], {"kcal": 700})
        self.diary.delete_meal(entry["id"])
        self.assertEqual(self.link(entry["id"]).sync_state, RemoteLinkState.PENDING)
        self.assertEqual([call[0] for call in self.sdk.writes()], ["add"])
        # Once Garmin's log shows it, the refresh deletes exactly that log.
        self.sdk.get_nutrition_daily_food_log = hidden
        self.push.retry_pending()
        self.assertEqual(self.sdk.writes()[-1], ("delete", DAY, "501"))
        self.assertEqual(self.sdk.days[DAY], [])

    def test_a_log_the_app_did_not_write_is_never_linked_or_deleted(self):
        own = {"logId": "900", "logCategory": "QUICK_ADD", "name": "Eigener Eintrag",
               "mealTime": "12:10:00", "calories": 650}  # fmt: skip
        twin = {**own, "logId": "901", "name": "Pasta"}
        self.sdk.days[DAY] = [own, twin, {**twin, "logId": "902"}]
        self.sdk.answer_log_id = False
        self.sdk.fail_after_add = TimeoutError("lost")
        entry = self.log()
        self.sdk.fail_after_add = None
        self.push.retry_pending()
        # Three candidates share name, time and kcal: none is linked, and the
        # add whose answer was lost is never sent again (Gitar).
        self.assertIsNone(self.link(entry["id"]).remote_id)
        self.assertEqual([call[0] for call in self.sdk.writes()], ["add"])
        self.diary.delete_meal(entry["id"])
        self.assertEqual([call[0] for call in self.sdk.writes()], ["add"])
        self.assertIn(own, self.sdk.days[DAY])

    def test_a_refused_add_is_sent_again(self):
        error = Exception("bad request")
        error.response = SimpleNamespace(status_code=400)  # type: ignore[attr-defined]
        self.sdk.fail = error
        entry = self.log()
        self.assertIsNone(self.link(entry["id"]).remote_external_id)
        self.sdk.fail = None
        self.push.retry_pending()
        self.assertEqual([call[0] for call in self.sdk.writes()], ["add", "add"])
        self.assertEqual(self.link(entry["id"]).sync_state, RemoteLinkState.SYNCED)
        # A 408 may still be applied: only searched for, never sent again.
        error.response = SimpleNamespace(status_code=408)  # type: ignore[attr-defined]
        self.sdk.fail = error
        self.sdk.answer_log_id = False
        second = self.log(description="Reis")
        self.assertTrue(
            self.link(second["id"]).remote_external_id.startswith("accepted:")
        )

    def test_the_documented_meals_shape_and_odd_ids_find_the_meal(self):
        # garminconnect 0.3.22: a dict with a meals list; ids may be strings.
        odd = {"meals": [{"mealId": "21", "name": "Mittagessen", "enabled": True}],
               "dailyViewType": "x"}  # fmt: skip
        self.sdk.get_nutrition_daily_meals = lambda day: odd
        self.log()
        self.assertEqual(self.sdk.writes()[0][2], 21)
        # A bare list is read too; the answer's key tree (never a value) is kept.
        self.sdk.get_nutrition_daily_meals = lambda day: [{"id": 31.0}]
        self.log(description="Reis")
        self.assertEqual(self.sdk.writes()[1][2], 31)
        with self.manager.reader() as db:
            tree = summarize_nutrition_push(db)["meals_shape"]
        self.assertEqual(tree, {"[].id": "float"})
        # A key that is data (a date) never reaches the diagnostics.
        self.assertEqual(
            _key_tree({"2026-12-07": {"mealId": 1}}), {"<key>.mealId": "int"}
        )
        self.assertEqual(_key_tree({"Käsebrot": 1}), {"<key>": "int"})

    def test_a_day_without_meal_definitions_uses_the_range_then_today(self):
        # Production 2.3.2 (#4850): the day answered {"dailyViewType", "meals": []}.
        empty = {"dailyViewType": "DAILY", "meals": []}
        self.sdk.get_nutrition_daily_meals = lambda day: empty if day == DAY else MEALS
        # Range answer keyed by date: found without asking for today.
        self.sdk.get_nutrition_meals_range = lambda start, end: {
            DAY: [{"mealId": 77, "mealName": "Lunch"}]
        }
        self.log()
        self.assertEqual(self.sdk.writes()[0][2], 77)
        # An empty range falls back to the definitions in effect today.
        self.sdk.get_nutrition_daily_meals = lambda day: (
            empty if day == "2026-11-10" else MEALS
        )
        self.sdk.get_nutrition_meals_range = lambda start, end: []
        self.log(meal_date="2026-11-10", description="Reis")
        self.assertEqual(self.sdk.writes()[1][2], 12)
        with self.manager.reader() as db:
            tree = summarize_nutrition_push(db)["meals_shape"]
        self.assertEqual(tree["meals"], "list")
        self.assertEqual(tree["range.answer"], "list")
        self.assertEqual(tree["today.meals[].mealId"], "int")
        # Garmin refusing the add with today's meal on that day pauses the push.
        self.sdk.fail = RuntimeError("refused")
        with mock.patch(
            "backend.sync.garmin_nutrition_push.refused_write", return_value=True
        ):
            entry = self.log(meal_date="2026-11-10", description="Tee")
        self.assertEqual(self.counts()["error_shape_meals"], 1)
        self.assertEqual(self.link(entry["id"]).sync_state, RemoteLinkState.PENDING)

    def test_an_unusable_meals_answer_pauses_instead_of_retrying_forever(self):
        self.sdk.get_nutrition_daily_meals = lambda day: {"meals": [{"x": 1}]}
        entry = self.log()
        self.assertEqual(self.sdk.writes(), [])
        self.assertEqual(self.link(entry["id"]).sync_state, RemoteLinkState.PENDING)
        counts = self.counts()
        self.assertEqual((counts["error__Shape"], counts["error_shape_meals"]), (1, 1))
        self.assertEqual(counts["meals_shape"], {"meals[].x": "int"})
        # The ladder counts it as unsupported: three in a row pause the push, and
        # the next entry makes no Garmin call.
        self.assertEqual(capability_failure_class(_Shape("meals")), "unsupported")
        self.log(description="Suppe")
        self.log(description="Brot")
        self.assertFalse(self.state.capability_allowed("nutrition_push"))
        self.sdk.calls.clear()
        self.log(description="Tee")
        self.assertEqual(self.sdk.calls, [])
        # Values the SDK refuses before any request leave nothing sent and no
        # pause of their own.
        self.state.unsupported = 0
        self.sdk.get_nutrition_daily_meals = lambda day: MEALS
        self.sdk.fail = ValueError("name too long")
        second = self.log(description="Reis")
        self.assertIsNone(self.link(second["id"]).remote_external_id)
        self.assertEqual(self.counts()["error_shape_add"], 1)
        self.assertEqual(self.state.unsupported, 0)

    def test_the_refresh_job_retries_the_pending_meals(self):
        jobs = SimpleNamespace(execute=lambda job, payload, reason: {"status": "ok"})
        retried = []
        adapter = GarminJobAdapter(
            jobs=jobs,
            nutrition_push=SimpleNamespace(retry_pending=lambda: retried.append(1)),
        )
        adapter.execute({}, {}, "manual", job_type="refresh")
        self.assertEqual(retried, [1])


if __name__ == "__main__":
    unittest.main()
