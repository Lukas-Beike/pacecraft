"""The frequent meals and their one-tap relog (#4915)."""

from __future__ import annotations

import json
import unittest
from datetime import UTC, datetime
from typing import Any

from nutrition_service_support import build_nutrition_services
from support import temp_database

from backend import change_history
from backend.db.repositories import NutritionRepository
from backend.errors import AppError
from backend.nutrition.frequent_meals import FrequentMealsService
from backend.nutrition.week_templates import KV_KEY, WeekTemplateService

NOW = datetime(2026, 9, 24, 8, 30, tzinfo=UTC)


class FrequentMealsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, schema=True)
        self.diary, self.library = build_nutrition_services(
            self.manager, lambda: NOW.isoformat(), lambda: NOW
        )
        self.changed: list[list[str]] = []
        # The drafts the service told its plan-target hook (#4994, #5004).
        self.drafted: list[str] = []

        def changed(_db: Any, days: Any) -> str:
            self.changed.append(list(days))
            return "sent"

        self.frequent = FrequentMealsService(
            self.manager,
            NutritionRepository(lambda: NOW.isoformat()),
            lambda: NOW,
            changed,
            on_draft=lambda _db, draft: self.drafted.append(draft["id"]),
        )

    def log(
        self, day: str, description: str, kcal: int, **fields: Any
    ) -> dict[str, Any]:
        return self.diary.log_meal(
            {
                "meal_date": day,
                "meal_type": fields.pop("meal_type", "breakfast"),
                "description": description,
                "kcal": kcal,
                **fields,
            }
        )

    def test_frequent_first_then_newest_for_the_asked_type_only(self) -> None:
        for day in ("2026-09-20", "2026-09-21", "2026-09-22"):
            self.log(day, "Haferflocken", 400)
        self.log("2026-09-23", "Brot mit Käse", 380)
        self.log("2026-09-19", "Müsli", 460)
        self.log("2026-09-18", "Skyr", 120)
        self.log("2026-09-22", "Pasta", 700, meal_type="lunch")
        found = self.frequent.read("breakfast")
        self.assertEqual(found["meal_type"], "breakfast")
        self.assertEqual(
            [(item["description"], item["count"]) for item in found["frequent"]],
            [("Haferflocken", 3), ("Brot mit Käse", 1), ("Müsli", 1)],
        )
        self.assertEqual(
            self.frequent.read("lunch")["frequent"][0]["description"], "Pasta"
        )

    def test_the_same_name_with_other_values_is_another_meal_and_old_days_do_not_count(
        self,
    ) -> None:
        self.log("2026-09-22", "haferflocken ", 400)
        self.log("2026-09-23", "Haferflocken", 400)
        self.log("2026-09-23", "Haferflocken", 450)
        self.log("2026-06-01", "Alt", 300)
        found = self.frequent.read("breakfast")["frequent"]
        self.assertEqual(
            [(item["kcal"], item["count"]) for item in found], [(400, 2), (450, 1)]
        )

    def test_previous_counts_the_day_before_the_asked_day(self) -> None:
        self.log("2026-09-23", "Haferflocken", 400)
        self.log("2026-09-23", "Banane", 90)
        self.assertEqual(
            self.frequent.read("breakfast")["previous"],
            {"date": "2026-09-23", "count": 2},
        )
        self.assertEqual(
            self.frequent.read("breakfast", "2026-09-22")["previous"],
            {"date": "2026-09-21", "count": 0},
        )

    def test_a_draft_meal_is_neither_ranked_counted_nor_copied(self) -> None:
        # #4932: a draft counts nowhere until it is eaten.
        self.log("2026-09-23", "Haferflocken", 400)
        self.log("2026-09-24", "Plan", 500, planned=True)
        self.log("2026-09-25", "Plan", 500, planned=True)
        found = self.frequent.read("breakfast")
        self.assertEqual(
            [i["description"] for i in found["frequent"]], ["Haferflocken"]
        )
        self.assertEqual(found["previous"], {"date": "2026-09-23", "count": 1})
        # Tomorrow's "previous" is today, which holds only a draft.
        self.assertEqual(
            self.frequent.read("breakfast", "2026-09-25")["previous"],
            {"date": "2026-09-24", "count": 0},
        )
        with self.assertRaises(AppError):
            self.frequent.relog({"meal_type": "breakfast", "from_date": "2026-09-24"})
        copied = self.frequent.relog(
            {"meal_type": "breakfast", "from_date": "2026-09-23"}
        )
        self.assertEqual(
            [e["description"] for e in copied["entries"]], ["Haferflocken"]
        )
        self.assertFalse(copied["entries"][0]["planned"])

    def test_a_bad_type_or_date_is_refused(self) -> None:
        with self.assertRaises(AppError):
            self.frequent.read("brunch")
        with self.assertRaises(AppError):
            self.frequent.read("breakfast", "gestern")

    def test_a_relog_copies_the_stored_entry_with_basis_and_flag_onto_today(
        self,
    ) -> None:
        product = self.library.product_catalog.save_product(
            {
                "name": "Skyr",
                "basis_amount": 100,
                "basis_unit": "g",
                "kcal": 60,
                "carbs_g": 4,
                "protein_g": 11,
                "fat_g": 0.2,
            }
        )
        source = self.diary.log_product(product["id"], 250, "g")
        self.diary.correct_meal(source["id"], {"estimate_uncertain": True})
        with change_history.collect_changes() as changes:
            result = self.frequent.relog({"id": source["id"], "meal_type": "snack"})
        (copy,) = result["entries"]
        self.assertNotEqual(copy["id"], source["id"])
        self.assertEqual(copy["meal_date"], "2026-09-24")
        self.assertEqual(copy["meal_type"], "snack")
        self.assertEqual(
            (
                copy["description"],
                copy["kcal"],
                copy["carbs_g"],
                copy["protein_g"],
                copy["fat_g"],
            ),
            (
                source["description"],
                source["kcal"],
                source["carbs_g"],
                source["protein_g"],
                source["fat_g"],
            ),
        )
        self.assertEqual(
            copy["nutrition_basis"],
            self.diary.get_meal(source["id"])["nutrition_basis"],
        )
        self.assertTrue(copy["estimate_uncertain"])
        self.assertEqual([item["entity_type"] for item in changes], ["nutrition_entry"])
        self.assertEqual(self.changed, [["2026-09-24"]])
        self.assertEqual(result["remote"], "sent")

    def test_a_day_of_one_type_is_copied_in_order_in_one_call(self) -> None:
        self.log("2026-09-23", "Haferflocken", 400, meal_time="07:30")
        self.log("2026-09-23", "Banane", 90, meal_time="08:00")
        self.log("2026-09-23", "Pasta", 700, meal_type="lunch")
        with change_history.collect_changes() as changes:
            result = self.frequent.relog(
                {"from_date": "2026-09-23", "meal_type": "breakfast"}
            )
        self.assertEqual(
            [item["description"] for item in result["entries"]],
            ["Haferflocken", "Banane"],
        )
        self.assertEqual(
            {item["meal_date"] for item in result["entries"]}, {"2026-09-24"}
        )
        self.assertEqual(len(changes), 2)
        self.assertEqual(self.changed, [["2026-09-24"]])

    def test_a_relog_names_its_refusals(self) -> None:
        for payload, status in (
            ({"id": "nope"}, 404),
            ({"from_date": "2026-09-01", "meal_type": "breakfast"}, 404),
            ({"from_date": "2026-09-23"}, 400),
            ({"id": "x", "meal_date": "morgen"}, 400),
            ("text", 400),
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.frequent.relog(payload)
            self.assertEqual(raised.exception.status, status)

    def test_chosen_meals_become_drafts_of_the_target_day_at_their_time_and_type(
        self,
    ) -> None:
        # #5004: the copy keeps the clock time (or its absence) and the meal type; a
        # draft changes no total, so nothing goes to Intervals.icu.
        first = self.log("2026-09-22", "Haferflocken", 400, meal_time="07:30")
        second = self.log(
            "2026-09-22", "Pasta", 700, meal_type="lunch", meal_time="12:45"
        )
        third = self.log(
            "2026-09-22",
            "Eis",
            200,
            meal_type="snack",
            logged_time_known=False,
            estimate_uncertain=True,
        )
        with change_history.collect_changes() as changes:
            result = self.frequent.relog(
                {
                    "ids": [second["id"], first["id"], third["id"], first["id"]],
                    "planned": True,
                    "meal_date": "2026-09-25",
                }
            )
        self.assertEqual(
            [
                (e["description"], e["meal_type"], e["logged_at"], e["kcal"])
                for e in result["entries"]
            ],
            [
                ("Pasta", "lunch", "2026-09-25T12:45", 700),
                ("Haferflocken", "breakfast", "2026-09-25T07:30", 400),
                ("Eis", "snack", "2026-09-25T12:00:00", 200),
            ],
        )
        self.assertEqual(
            [(e["planned"], e["logged_time_known"]) for e in result["entries"]],
            [(True, True), (True, True), (True, False)],
        )
        self.assertTrue(result["entries"][2]["estimate_uncertain"])
        self.assertEqual(len(changes), 3)
        # Each draft told the plan-target hook, as the diary's own drafts do.
        self.assertEqual(self.drafted, [e["id"] for e in result["entries"]])
        self.assertEqual(self.changed, [])
        # The sources stay as they were, eaten and on their own day.
        self.assertFalse(self.diary.get_meal(first["id"])["planned"])
        self.assertEqual(self.diary.get_meal(first["id"])["meal_date"], "2026-09-22")

    def test_a_copy_of_a_pots_portion_stays_one_of_that_pot(self) -> None:
        # #5000: the draft copy and the eaten relog both keep the pot's id.
        source = self.log("2026-09-22", "Chili", 700)
        with self.manager.unit_of_work() as db:
            db.execute(
                "UPDATE nutrition_logs SET template_id = 'pot-1' WHERE id = ?",
                (source["id"],),
            )
        draft = self.frequent.relog(
            {"ids": [source["id"]], "planned": True, "meal_date": "2026-09-25"}
        )
        eaten = self.frequent.relog({"id": source["id"]})
        self.assertEqual(
            ["pot-1", "pot-1"],
            [draft["entries"][0]["template_id"], eaten["entries"][0]["template_id"]],
        )

    def test_the_draft_copy_refuses_a_draft_source_a_day_outside_the_window_and_writes_nothing(
        self,
    ) -> None:
        eaten = self.log("2026-09-22", "Haferflocken", 400)
        draft = self.log("2026-09-25", "Plan", 500, planned=True)
        for payload, status, reason in (
            ({"ids": [eaten["id"], draft["id"]], "meal_date": "2026-09-26"}, 400, None),
            ({"ids": [eaten["id"]], "meal_date": "2026-09-26"}, 400, None),
            ({"ids": [eaten["id"], draft["id"]], "planned": True}, 400, None),
            ({"ids": [eaten["id"], "nope"], "planned": True}, 404, None),
            ({"ids": [], "planned": True}, 400, None),
            ({"ids": None, "planned": True}, 400, None),
            (
                {"ids": [eaten["id"]], "planned": True, "meal_date": "2026-10-02"},
                400,
                "draft_out_of_range",
            ),
            (
                {"ids": [eaten["id"]], "planned": True, "meal_date": "2026-09-23"},
                400,
                "draft_out_of_range",
            ),
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.frequent.relog(payload)
            self.assertEqual(
                (raised.exception.status, getattr(raised.exception, "reason", None)),
                (status, reason),
            )
        # With a limit (MCP, 30) more ids are refused before any write; the
        # app copies a day uncapped.
        with self.assertRaises(AppError) as capped:
            self.frequent.relog({"ids": [eaten["id"]] * 31, "planned": True}, limit=30)
        self.assertEqual("too_many_meals", capped.exception.reason)
        with self.manager.reader() as db:
            row = db.execute("SELECT COUNT(*) AS n FROM nutrition_logs").fetchone()
        self.assertEqual(row["n"], 2)
        copied = self.frequent.relog({"ids": [eaten["id"]] * 31, "planned": True})
        self.assertEqual(1, len(copied["entries"]))


class WeekTemplateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, schema=True)
        self.diary, _ = build_nutrition_services(
            self.manager, lambda: NOW.isoformat(), lambda: NOW
        )
        repository = NutritionRepository(lambda: NOW.isoformat())
        self.kv: dict[str, str] = {}
        self.drafted: list[str] = []
        self.templates = WeekTemplateService(
            self.manager,
            repository,
            FrequentMealsService(
                self.manager,
                repository,
                lambda: NOW,
                on_draft=lambda _db, draft: self.drafted.append(draft["id"]),
            ),
            lambda: NOW,
            lambda: self.kv.get(KV_KEY),
            lambda value: self.kv.__setitem__(KV_KEY, value),
        )

    def log(self, day: str, description: str, kcal: int, **fields: Any) -> None:
        self.diary.log_meal(
            {
                "meal_date": day,
                "meal_type": fields.pop("meal_type", "breakfast"),
                "description": description,
                "kcal": kcal,
                **fields,
            }
        )

    def past_draft(self) -> None:
        # A draft on a past day (it expires at the day's end) sits in the last 7 days.
        self.log("2026-09-24", "Entwurf", 333, planned=True)
        with self.manager.unit_of_work() as db:
            db.execute(
                "UPDATE nutrition_logs SET meal_date = '2026-09-22', "
                "logged_at = '2026-09-22T12:00:00' WHERE planned = 1"
            )

    def drafts(self, day: str) -> list[tuple[str, str]]:
        return [
            (entry["description"], entry["logged_at"][11:16])
            for entry in self.diary.drafts(day)
        ]

    def week(self) -> None:
        # The week of 17 to 23 September: three days with meals, one of them with two.
        self.log("2026-09-17", "Haferflocken", 500, meal_time="07:30")
        self.log("2026-09-17", "Reis", 700, meal_type="lunch", meal_time="12:30")
        self.log("2026-09-20", "Pasta", 900, meal_type="dinner", meal_time="19:00")
        self.log("2026-09-23", "Brot", 300)
        # Never part of it: today, a day older than 7 days, a draft.
        self.log("2026-09-24", "Heute", 111)
        self.log("2026-09-16", "Zu alt", 222)
        self.past_draft()

    def test_a_template_keeps_the_last_seven_eaten_days_by_day_of_the_week(
        self,
    ) -> None:
        self.week()
        saved = self.templates.save({"kind": "build"})
        self.assertEqual(
            saved["template"],
            {
                "kind": "build",
                "name": "Aufbau",
                "days": 7,
                "meals": 4,
                "avg_kcal": 800,
                "saved_at": NOW.isoformat(),
            },
        )
        days = json.loads(self.kv[KV_KEY])["build"]["days"]
        self.assertEqual(
            [[meal["description"] for meal in day] for day in days],
            [["Haferflocken", "Reis"], [], [], ["Pasta"], [], [], ["Brot"]],
        )
        self.assertEqual(days[0][1]["time"], "12:30")
        self.assertEqual(self.templates.read()["templates"], [saved["template"]])

    def test_a_week_without_meals_or_a_bad_kind_saves_nothing(self) -> None:
        self.past_draft()
        for payload, reason in (
            ({"kind": "build"}, "week_template_empty"),
            ({"kind": "feast"}, "invalid_week_template"),
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.templates.save(payload)
            self.assertEqual(raised.exception.reason, reason)
        self.assertEqual(self.kv, {})

    def test_a_saved_type_is_replaced_only_with_replace(self) -> None:
        self.week()
        self.templates.save({"kind": "taper"})
        self.log("2026-09-21", "Neu", 1000, meal_type="lunch")
        for payload in ({"kind": "taper"}, {"kind": "taper", "replace": "yes"}):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.templates.save(payload)
            self.assertEqual(
                (raised.exception.status, raised.exception.reason),
                (409, "week_template_exists"),
            )
        # The refused saves left the first template as it was; another type is free.
        self.assertEqual(self.templates.read()["templates"][0]["meals"], 4)
        self.templates.save({"kind": "recovery"})
        replaced = self.templates.save({"kind": "taper", "replace": True})
        self.assertEqual(
            (replaced["replaced"], replaced["template"]["meals"]), (True, 5)
        )
        self.assertEqual(
            [item["name"] for item in self.templates.read()["templates"]],
            ["Erholung", "Tapering"],
        )

    def test_applying_plans_each_day_from_the_start_inside_the_window(self) -> None:
        self.week()
        self.templates.save({"kind": "build"})
        # From the 27th: day 0 is the 27th, day 3 the 30th, day 6 3 October, after
        # the window that ends on 1 October (today + 7).
        result = self.templates.apply({"kind": "build", "start_date": "2026-09-27"})
        self.assertEqual(result["planned"], ["2026-09-27", "2026-09-30"])
        self.assertEqual(
            result["skipped"], [{"date": "2026-10-03", "reason": "outside_window"}]
        )
        self.assertEqual(
            result["message"],
            "„Aufbau“: 2 Tage geplant, 1 Tag liegt außerhalb des Entwurfszeitraums.",
        )
        self.assertEqual(
            self.drafts("2026-09-27"), [("Haferflocken", "07:30"), ("Reis", "12:30")]
        )
        self.assertEqual(self.drafts("2026-09-30"), [("Pasta", "19:00")])
        # Every planned draft told the plan-target hook, in the same transaction.
        self.assertEqual(self.drafted, [e["id"] for e in result["entries"]])
        self.assertEqual(len(result["entries"]), 3)
        # The source days stay as they were: six eaten meals, the planned ones are drafts.
        with self.manager.reader() as db:
            counts = db.execute(
                "SELECT planned, COUNT(*) AS n FROM nutrition_logs GROUP BY planned"
            ).fetchall()
        self.assertEqual({row["planned"]: row["n"] for row in counts}, {0: 6, 1: 4})

    def test_a_day_with_a_draft_is_left_alone_until_it_is_empty_again(self) -> None:
        self.week()
        self.templates.save({"kind": "build"})
        # From tomorrow: day 0 is the 25th, day 3 the 28th, day 6 1 October.
        self.diary.log_meal(
            {
                "meal_date": "2026-09-25",
                "meal_type": "snack",
                "description": "Eigener Entwurf",
                "kcal": 150,
                "planned": True,
            }
        )
        first = self.templates.apply({"kind": "build", "start_date": "2026-09-25"})
        self.assertEqual(first["planned"], ["2026-09-28", "2026-10-01"])
        self.assertEqual(
            first["skipped"], [{"date": "2026-09-25", "reason": "drafts_exist"}]
        )
        self.assertEqual(
            first["message"], "„Aufbau“: 2 Tage geplant, 1 Tag hatte schon Entwürfe."
        )
        self.assertEqual(len(first["entries"]), 2)
        self.assertEqual(self.drafts("2026-09-25"), [("Eigener Entwurf", "12:00")])
        # Once the athlete's draft is gone, the same call plans that day; the days
        # the first call planned have drafts now and stay as they are.
        (own,) = self.diary.drafts("2026-09-25")
        self.diary.delete_meal(own["id"])
        again = self.templates.apply({"kind": "build", "start_date": "2026-09-25"})
        self.assertEqual(again["planned"], ["2026-09-25"])
        self.assertEqual(
            [item["reason"] for item in again["skipped"]], ["drafts_exist"] * 2
        )
        self.assertEqual(
            self.drafts("2026-09-25"), [("Haferflocken", "07:30"), ("Reis", "12:30")]
        )

    def test_applying_names_a_missing_template_and_a_bad_start(self) -> None:
        for payload, status in (
            ({"kind": "taper"}, 404),
            ({"kind": "feast"}, 400),
            ({"kind": "taper", "start_date": "morgen"}, 400),
            ("text", 400),
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.templates.apply(payload)
            self.assertEqual(raised.exception.status, status)

    def test_a_malformed_kind_or_a_start_outside_the_window_is_refused(self) -> None:
        self.week()
        self.templates.save({"kind": "build"})
        # A list as the kind, and starts before today and after today + 3 (also one
        # no date arithmetic survives), each refused with 400 before anything is written.
        for call, payload, reason in (
            (self.templates.save, {"kind": []}, "invalid_week_template"),
            (self.templates.apply, {"kind": []}, "invalid_week_template"),
            (self.templates.apply, {"kind": {}}, "invalid_week_template"),
            (
                self.templates.apply,
                {"kind": "build", "start_date": "9999-12-30"},
                "draft_out_of_range",
            ),
            (
                self.templates.apply,
                {"kind": "build", "start_date": "2026-09-23"},
                "draft_out_of_range",
            ),
            (
                self.templates.apply,
                {"kind": "build", "start_date": "2026-10-02"},
                "draft_out_of_range",
            ),
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                call(payload)
            self.assertEqual(
                (raised.exception.status, raised.exception.reason), (400, reason)
            )
        self.assertEqual(self.drafts("2026-09-24"), [])
        # The last day of the window is a valid start.
        self.assertEqual(
            self.templates.apply({"kind": "build", "start_date": "2026-10-01"})[
                "planned"
            ],
            ["2026-10-01"],
        )

    def test_a_template_planned_draft_of_a_pot_stays_one_of_that_pot(self) -> None:
        self.week()
        with self.manager.unit_of_work() as db:
            db.execute(
                "UPDATE nutrition_logs SET template_id = 'pot-1' "
                "WHERE description = 'Pasta'"
            )
        self.templates.save({"kind": "build"})
        self.templates.apply({"kind": "build", "start_date": "2026-09-27"})
        pot = self.diary.drafts("2026-09-30")
        plain = self.diary.drafts("2026-09-27")
        self.assertEqual(
            (["pot-1"], [None, None]),
            ([d["template_id"] for d in pot], [d["template_id"] for d in plain]),
        )

    def test_a_limited_apply_is_refused_before_any_draft_is_written(self) -> None:
        self.week()
        self.templates.save({"kind": "build"})
        # The week holds 4 meals: a limit of 3 refuses, a limit of 4 plans them all.
        with self.assertRaises(AppError) as raised:
            self.templates.apply({"kind": "build"}, limit=3)
        self.assertEqual(
            (raised.exception.status, raised.exception.reason),
            (400, "too_many_drafts"),
        )
        for day in ("2026-09-24", "2026-09-27", "2026-09-30"):
            self.assertEqual(self.drafts(day), [])
        planned = self.templates.apply({"kind": "build"}, limit=4)
        self.assertEqual(len(planned["entries"]), 4)

    def test_days_plan_only_those_template_days_and_split_a_week_under_the_limit(
        self,
    ) -> None:
        self.week()
        self.templates.save({"kind": "build"})
        # The week has meals on days 1, 4 and 7; day 1 of the template is the start day.
        first = self.templates.apply({"kind": "build", "days": [1, 7]}, limit=3)
        self.assertEqual(first["planned"], ["2026-09-24", "2026-09-30"])
        second = self.templates.apply({"kind": "build", "days": [4]}, limit=3)
        self.assertEqual(second["planned"], ["2026-09-27"])
        self.assertEqual(self.drafts("2026-09-27"), [("Pasta", "19:00")])
        # All four meals at once are over a limit of 3; the refusal names days.
        with self.assertRaises(AppError) as raised:
            self.templates.apply({"kind": "build", "start_date": "2026-09-25"}, limit=3)
        self.assertEqual(raised.exception.reason, "too_many_drafts")
        self.assertIn("mit days einen Teil der Woche planen", str(raised.exception))
        for days in ([], [0], [8], ["1"], [True], "1", [1, 1.5]):
            with self.subTest(days=days), self.assertRaises(AppError) as raised:
                self.templates.apply({"kind": "build", "days": days})
            self.assertEqual(raised.exception.reason, "invalid_days")

    def test_the_pack_names_each_template_without_its_meals(self) -> None:
        self.assertEqual(self.templates.pack(), [])
        self.week()
        self.templates.save({"kind": "taper"})
        self.assertEqual(
            self.templates.pack(),
            [{"kind": "taper", "label": "Tapering", "meals": 4, "avg_kcal": 800}],
        )


class OncePerDayTests(unittest.TestCase):
    def test_a_bulk_copy_reads_each_days_target_once(self) -> None:
        from datetime import date

        from backend.nutrition.wiring import _once_per_day

        reads: list[date] = []

        def read(day: date) -> int:
            reads.append(day)
            return day.day

        target = _once_per_day(read)
        days = [date(2026, 12, 14), date(2026, 12, 14), date(2026, 12, 15)]
        self.assertEqual([14, 14, 15], [target(day) for day in days])
        self.assertEqual([date(2026, 12, 14), date(2026, 12, 15)], reads)


if __name__ == "__main__":
    unittest.main()
