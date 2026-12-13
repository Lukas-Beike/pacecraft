"""The athlete's mark of a diary day for the energy model (#4922)."""

from __future__ import annotations

import threading
import unittest
from datetime import UTC, date, datetime
from typing import Any
from unittest.mock import Mock

from nutrition_service_support import build_nutrition_services
from support import dispatch_route, temp_database

from backend import change_history
from backend.db import diary_day_mark_store
from backend.db.manager import kept_until_change
from backend.db.repositories import NutritionRepository
from backend.errors import AppError
from backend.history.service import ChangeHistoryService
from backend.history.undo_service import HistoryUndoService
from backend.http_api.nutrition import NutritionPutRoutes
from backend.http_api.route_table import Access
from backend.nutrition.diary_day_marks import DiaryDayMarkService

TODAY = date(2026, 12, 6)
GEL: dict[str, Any] = {
    "meal_date": "2026-12-05",
    "logged_at": "2026-12-05T10:00:00",
    "meal_type": "snack",
    "description": "Gel",
    "kcal": 100,
    "carbs_g": 25,
}


class DiaryDayMarkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = temp_database(self, "day_marks.db", schema=True)
        self.stamps = iter(f"2026-12-06T12:00:0{n}+00:00" for n in range(10))
        self.service = DiaryDayMarkService(
            self.manager,
            lambda: next(self.stamps),
            lambda: TODAY,
            NutritionRepository.count_on,
        )
        diary, _ = build_nutrition_services(
            self.manager,
            lambda: "2026-12-06T12:00:00+00:00",
            lambda: datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
        )
        diary.log_meal(GEL)

    def stored(self, day: str = "2026-12-05") -> str | None:
        with self.manager.reader() as db:
            return diary_day_mark_store.get(db, day)

    def undo(self, write: Any) -> Any:
        """Undo the changes ``write`` records, as the history's undo does."""
        records: dict[str, Any] = {"diary_day_mark": self.service}
        with change_history.collect_changes() as changes:
            result = write()
        unused: Any = None
        undo = HistoryUndoService(
            self.manager,
            ChangeHistoryService(self.manager, unused, record_services=records),
            unused,
            record_services=records,
            profile_mutation_coordinator=threading.RLock(),
        )
        with self.manager.unit_of_work() as db:
            undo.apply_many(db, changes)
        return result

    def test_a_mark_is_set_changed_cleared_and_kept_when_identical(self) -> None:
        results = [
            self.service.save({"date": "2026-12-05", "mark": mark})
            for mark in ("exclude", "exclude", "complete", None, None)
        ]
        self.assertEqual(
            [(r["mark"], r["changed"]) for r in results],
            [
                ("exclude", True),
                ("exclude", False),
                ("complete", True),
                (None, True),
                (None, False),
            ],
        )
        self.assertEqual(results[0]["date"], "2026-12-05")
        self.assertIsNone(self.stored())

    def test_the_marks_of_a_span_are_read_by_day(self) -> None:
        self.service.save({"date": "2026-12-05", "mark": "complete"})
        self.service.save({"date": "2026-12-06", "mark": "exclude"})
        self.service.save({"date": "2026-12-01", "mark": "exclude"})
        with self.manager.reader() as db:
            found = diary_day_mark_store.in_range(
                db, date(2026, 12, 2), date(2026, 12, 6)
            )
        self.assertEqual(
            found, {date(2026, 12, 5): "complete", date(2026, 12, 6): "exclude"}
        )

    def test_a_future_day_a_bad_value_and_an_empty_complete_day_are_refused(
        self,
    ) -> None:
        for payload, reason in (
            ({"date": "2026-12-07", "mark": "exclude"}, "invalid_day_mark"),
            ({"date": "2026-12-05", "mark": "good"}, "invalid_day_mark"),
            ({"date": "2026-12-05", "mark": True}, "invalid_day_mark"),
            ({"date": "2026-12-05"}, "invalid_day_mark"),
            ({"mark": "exclude"}, "invalid_day_mark"),
            ({"date": "05.12.2026", "mark": "exclude"}, "invalid_day_mark"),
            ({"date": None, "mark": "exclude"}, "invalid_day_mark"),
            (
                {"date": "2026-12-05", "mark": "exclude", "note": "x"},
                "invalid_day_mark",
            ),
            ("2026-12-05", "invalid_day_mark"),
            ({"date": "2026-12-04", "mark": "complete"}, "day_mark_without_entries"),
        ):
            with self.subTest(payload=payload), self.assertRaises(AppError) as raised:
                self.service.save(payload)
            self.assertEqual(
                (400, reason), (raised.exception.status, raised.exception.reason)
            )
        self.assertIsNone(self.stored("2026-12-07"))
        self.assertIsNone(self.stored("2026-12-04"))
        # An exclude mark needs no entry, and today itself may be marked.
        self.assertTrue(
            self.service.save({"date": "2026-12-04", "mark": "exclude"})["changed"]
        )
        self.assertTrue(
            self.service.save({"date": "2026-12-06", "mark": "exclude"})["changed"]
        )

    def test_each_change_is_recorded_and_undo_restores_the_previous_mark(self) -> None:
        day = {"date": "2026-12-05"}
        with self.manager.reader() as db:
            self.assertEqual((None, None), self.service.current(db, "2026-12-05"))
        with change_history.collect_changes() as changes:
            self.service.save({**day, "mark": "exclude"})
            self.service.save({**day, "mark": "complete"})
            self.service.save({**day, "mark": None})
        self.assertEqual(
            ["diary_day_mark"] * 3, [change["entity_type"] for change in changes]
        )
        # An undone creation removes the mark; an undone change brings back the
        # earlier one; an undone clear brings the cleared one back.
        self.undo(lambda: self.service.save({**day, "mark": "exclude"}))
        self.assertIsNone(self.stored())
        self.service.save({**day, "mark": "exclude"})
        self.undo(lambda: self.service.save({**day, "mark": "complete"}))
        self.assertEqual("exclude", self.stored())
        self.undo(lambda: self.service.save({**day, "mark": None}))
        self.assertEqual("exclude", self.stored())

    def test_the_route_saves_with_csrf_and_names_the_change(self) -> None:
        routes = NutritionPutRoutes(Mock(), lambda: self.service)
        path = "/api/nutrition/day-mark"
        route = next(r for r in routes.routes() if r.path == path)
        self.assertEqual((Access.SESSION_CSRF, "PUT"), (route.access, route.method))
        handler = Mock()
        handler.read_json.return_value = {"date": "2026-12-05", "mark": "exclude"}
        dispatch_route(routes, handler, path, method="PUT")
        status, body = handler.send_json.call_args.args
        self.assertEqual(
            (200, True, "2026-12-05", "exclude"),
            (status, body["ok"], body["date"], body["mark"]),
        )
        self.assertEqual("diary_day_mark", body["change"]["entity_type"])
        # An identical call changes nothing and has no undo reference.
        dispatch_route(routes, handler, path, method="PUT")
        self.assertIsNone(handler.send_json.call_args.args[1]["change"])
        handler.read_json.return_value = {"date": "2026-12-05", "mark": "bad"}
        with self.assertRaises(AppError):
            dispatch_route(routes, handler, path, method="PUT")
        handler.read_json.return_value = ["not", "an", "object"]
        with self.assertRaises(AppError):
            dispatch_route(routes, handler, path, method="PUT")

    def test_a_kept_read_shows_the_mark_after_the_commit(self) -> None:
        # The energy and week reads are kept until a commit changes rows (#3017).
        def read() -> dict[date, str]:
            with self.manager.reader() as db:
                return diary_day_mark_store.in_range(db, TODAY.replace(day=1), TODAY)

        kept = kept_until_change(lambda: self.manager, read)
        self.assertEqual({}, kept())
        self.service.save({"date": "2026-12-05", "mark": "exclude"})
        self.assertEqual({date(2026, 12, 5): "exclude"}, kept())
        self.service.save({"date": "2026-12-05", "mark": None})
        self.assertEqual({}, kept())


if __name__ == "__main__":
    unittest.main()
