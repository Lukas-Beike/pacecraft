from __future__ import annotations

import io
import json
import unittest
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

from nutrition_service_support import build_nutrition_services
from support import dispatch_route, temp_database

from backend.db.repositories import nutrition_macro_totals
from backend.errors import AppError
from backend.http_api.handler import RequestHandler
from backend.http_api.nutrition import (
    NUTRITION_ENTRY_PATH,
    NUTRITION_PRODUCTS_PATH,
    NutritionGetRoutes,
    NutritionPostRoutes,
    NutritionPutRoutes,
)
from backend.http_api.route_table import Access

# server.py MAX_BODY_BYTES: the cap of every JSON route without its own.
GLOBAL_BODY_BYTES = 1_000_000


def json_route_handler(payload: Any, *, padding: int = 0) -> Any:
    """Return a bare handler whose read_json is the production body reader."""
    body = json.dumps(payload).encode() + b" " * padding
    handler: Any = RequestHandler.__new__(RequestHandler)
    handler.headers = {
        "Content-Type": "application/json",
        "Content-Length": str(len(body)),
    }
    handler._read_input = io.BytesIO(body).read
    handler.dependencies = SimpleNamespace(max_body_bytes=GLOBAL_BODY_BYTES)
    handler.send_json = Mock()
    return handler


class NutritionHttpApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = Mock()
        self.diary_service = Mock()
        # A day without drafts unless a test plans some (#5032 reads each one).
        self.diary_service.drafts.return_value = []
        self.meal_library_service = Mock()
        self.nutrition_refresh_service = Mock()
        self.local_now = lambda: datetime(2026, 9, 24, 12, 0, tzinfo=UTC)

        self.get_routes = NutritionGetRoutes(
            diary_service=lambda: self.diary_service,
            meal_library_service=lambda: self.meal_library_service,
            local_now=self.local_now,
        )
        self.post_routes = NutritionPostRoutes(
            diary_service=lambda: self.diary_service,
            meal_library_service=lambda: self.meal_library_service,
            nutrition_refresh_service=lambda: self.nutrition_refresh_service,
            local_now=self.local_now,
        )
        self.put_routes = NutritionPutRoutes(
            meal_library_service=lambda: self.meal_library_service,
        )

    def test_history_period_is_forwarded(self) -> None:
        self.diary_service.sync_status.get_week_summary.return_value = {"days": []}
        for count in (7, 28, 91, 182, 365):
            self.handler.path = f"/api/nutrition/week?days={count}"
            self.assertTrue(
                dispatch_route(self.get_routes, self.handler, "/api/nutrition/week")
            )
            self.diary_service.sync_status.get_week_summary.assert_called_with(count)
        self.handler.path = "/api/nutrition/week?days=invalid"
        with self.assertRaises(AppError):
            dispatch_route(self.get_routes, self.handler, "/api/nutrition/week")

    def test_get_day_route(self) -> None:
        self.handler.path = "/api/nutrition/day?date=2026-09-24"
        self.diary_service.sync_status.get_day_summary.return_value = {
            "date": "2026-09-24",
            "total_kcal": 2000,
            "entry_count": 3,
        }
        self.diary_service.drafts.return_value = []
        handled = dispatch_route(self.get_routes, self.handler, "/api/nutrition/day")
        self.assertTrue(handled)
        self.diary_service.sync_status.get_day_summary.assert_called_once_with(
            "2026-09-24"
        )
        self.diary_service.drafts.assert_called_once_with("2026-09-24")
        self.handler.send_json.assert_called_once_with(
            200,
            {
                "ok": True,
                "date": "2026-09-24",
                "total_kcal": 2000,
                "entry_count": 3,
                "drafts": [],
                "plan": None,
            },
        )

    def test_the_plan_groups_route_is_a_session_read_of_one_day(self) -> None:
        plan = Mock()
        found = {
            "floors": {},
            "saturated": {"g": 4.0, "known_fat_g": 12.0, "entries_without": 1},
            "new_foods": {"d1": ["Quark"]},
        }
        plan.draft_groups.return_value = found
        routes = NutritionGetRoutes(
            diary_service=lambda: self.diary_service,
            meal_library_service=lambda: self.meal_library_service,
            local_now=self.local_now,
            meal_plan=lambda: plan,
        )
        route = next(r for r in routes.routes() if r.path.endswith("/plan/groups"))
        self.assertEqual(Access.SESSION, route.access)
        self.handler.path = "/api/nutrition/plan/groups?date=2026-09-25"
        dispatch_route(routes, self.handler, "/api/nutrition/plan/groups")
        plan.draft_groups.assert_called_once_with(date(2026, 9, 25))
        self.handler.send_json.assert_called_once_with(200, {"ok": True, **found})
        # No date reads today, in the athlete's zone.
        self.handler.path = "/api/nutrition/plan/groups"
        dispatch_route(routes, self.handler, "/api/nutrition/plan/groups")
        plan.draft_groups.assert_called_with(date(2026, 9, 24))
        # A bad date is refused before any read.
        plan.draft_groups.reset_mock()
        self.handler.path = "/api/nutrition/plan/groups?date=morgen"
        with self.assertRaises(AppError) as refused:
            dispatch_route(routes, self.handler, "/api/nutrition/plan/groups")
        self.assertEqual(400, refused.exception.status)
        plan.draft_groups.assert_not_called()
        # Without a meal plan the route does not exist.
        bare = NutritionGetRoutes(
            diary_service=lambda: self.diary_service,
            meal_library_service=lambda: self.meal_library_service,
            local_now=self.local_now,
        )
        self.assertFalse([r for r in bare.routes() if r.path.endswith("/plan/groups")])

    def test_a_day_with_drafts_carries_the_plan_of_the_check_service(self) -> None:
        # #4978: the same service as check_meal_plan, only for a day with drafts.
        found = {
            "proposed": {"kcal": 400},
            "eaten": {"kcal": 520},
            "total": {"kcal": 920},
            "against_targets": {"kcal": {"status": "below"}},
            "protein_target": {"status": "below"},
            "targets": {"kcal": 2700},
            "sessions": [{"name": "left out"}],
        }
        plan = Mock()
        plan.draft_day.return_value = found
        routes = NutritionGetRoutes(
            diary_service=lambda: self.diary_service,
            meal_library_service=lambda: self.meal_library_service,
            local_now=self.local_now,
            meal_plan=lambda: plan,
        )
        self.handler.path = "/api/nutrition/day?date=2026-09-24"
        self.diary_service.sync_status.get_day_summary.return_value = {
            "date": "2026-09-24"
        }
        self.diary_service.drafts.return_value = [{"id": "d1"}]
        dispatch_route(routes, self.handler, "/api/nutrition/day")
        sent = self.handler.send_json.call_args.args[1]
        plan.draft_day.assert_called_once_with(date(2026, 9, 24))
        # The week's group read is its own request, never part of the day's (#4732).
        plan.draft_groups.assert_not_called()
        self.assertEqual(
            {
                "proposed",
                "eaten",
                "total",
                "against_targets",
                "protein_target",
                "targets",
            },
            set(sent["plan"]),
        )
        # #5032: at 12:00 today the 08:00 draft is missed, the 19:00 one ahead.
        self.assertFalse(sent["drafts"][0]["missed"])
        timed = {"meal_date": "2026-09-24", "logged_time_known": True}
        self.diary_service.drafts.return_value = [
            {"id": "d0", **timed, "logged_at": "2026-09-24T08:00"},
            {"id": "d1", **timed, "logged_at": "2026-09-24T19:00"},
        ]
        self.handler.send_json.reset_mock()
        dispatch_route(routes, self.handler, "/api/nutrition/day")
        self.assertEqual(
            [True, False],
            [d["missed"] for d in self.handler.send_json.call_args.args[1]["drafts"]],
        )
        self.diary_service.drafts.return_value = [{"id": "d1"}]
        # #4994: a target moved since planning reaches the diary's tiles.
        moved = {"planned_with": {"kcal": 2500}, "now": {"kcal": 2700}}
        plan.draft_day.return_value = {**found, "target_changed": moved}
        self.handler.send_json.reset_mock()
        dispatch_route(routes, self.handler, "/api/nutrition/day")
        self.assertEqual(
            moved, self.handler.send_json.call_args.args[1]["plan"]["target_changed"]
        )
        # #4997: the day's energy availability and planned deficit reach the tiles.
        energy = {
            "energy_availability": {"kcal_per_kg_ffm": 38, "status": "below_45"},
            "planned_deficit": {"kcal": 300, "protected": False},
            # #5060: the evening before a long or hard session.
            "evening_carbs": {"carbs_g": 84.0, "min_g": 107, "session": "Schwelle"},
        }
        plan.draft_day.return_value = {**found, **energy}
        self.handler.send_json.reset_mock()
        dispatch_route(routes, self.handler, "/api/nutrition/day")
        sent_plan = self.handler.send_json.call_args.args[1]["plan"]
        self.assertEqual(energy, {k: sent_plan[k] for k in energy})
        plan.draft_day.return_value = found
        # A failing check leaves the day readable without a plan.
        plan.draft_day.side_effect = AppError(503, "weg")
        self.handler.send_json.reset_mock()
        dispatch_route(routes, self.handler, "/api/nutrition/day")
        self.assertIsNone(self.handler.send_json.call_args.args[1]["plan"])
        self.assertEqual(
            [{"id": "d1", "missed": False}],
            self.handler.send_json.call_args.args[1]["drafts"],
        )

    def test_day_reference_uses_weight_and_logged_energy(self) -> None:
        self.handler.path = "/api/nutrition/day?date=2026-09-24"
        self.diary_service.sync_status.get_day_summary.return_value = {
            "date": "2026-09-24",
            "total_kcal": 2700,
        }
        routes = NutritionGetRoutes(
            lambda: self.diary_service,
            lambda: self.meal_library_service,
            self.local_now,
            lambda day: (90, None),
        )
        dispatch_route(routes, self.handler, "/api/nutrition/day")
        payload = self.handler.send_json.call_args.args[1]
        self.assertEqual(payload["macro_ranges"]["carbs_g"], (270, 450))
        self.assertEqual(payload["macro_ranges"]["protein_g"], (153, 207))
        self.assertEqual(payload["macro_ranges"]["fat_g"], (60, 90))
        # #3917: the profile's energy goal "lose" widens protein to 1.6-2.4 g/kg.
        routes = NutritionGetRoutes(
            lambda: self.diary_service,
            lambda: self.meal_library_service,
            self.local_now,
            lambda day: (90, None),
            energy_goal=lambda: "lose",
        )
        dispatch_route(routes, self.handler, "/api/nutrition/day")
        payload = self.handler.send_json.call_args.args[1]
        self.assertEqual(payload["macro_ranges"]["protein_g"], (144, 216))

    def test_day_reference_is_requested_for_the_requested_day_only(self) -> None:
        self.handler.path = "/api/nutrition/day?date=2026-09-24"
        self.diary_service.sync_status.get_day_summary.return_value = {
            "date": "2026-09-24"
        }
        context = Mock(return_value=(90, None))
        routes = NutritionGetRoutes(
            lambda: self.diary_service,
            lambda: self.meal_library_service,
            self.local_now,
            context,
        )
        dispatch_route(routes, self.handler, "/api/nutrition/day")
        context.assert_called_once_with("2026-09-24")

    def test_day_reference_failure_preserves_diary(self) -> None:
        self.handler.path = "/api/nutrition/day?date=2026-09-24"
        self.diary_service.sync_status.get_day_summary.return_value = {
            "date": "2026-09-24",
            "total_kcal": 2700,
        }

        def unavailable(day):
            raise RuntimeError("unavailable")

        routes = NutritionGetRoutes(
            lambda: self.diary_service,
            lambda: self.meal_library_service,
            self.local_now,
            unavailable,
        )
        with self.assertLogs("intervals_coach", level="WARNING"):
            dispatch_route(routes, self.handler, "/api/nutrition/day")
        payload = self.handler.send_json.call_args.args[1]
        self.assertEqual(payload["macro_ranges"], {"fat_g": (60, 90)})
        self.assertEqual(payload["date"], "2026-09-24")

    def test_week_route_returns_the_summary(self) -> None:
        self.handler.path = "/api/nutrition/week"
        self.diary_service.sync_status.get_week_summary.return_value = {
            "balance_days": 7
        }
        self.assertTrue(
            dispatch_route(self.get_routes, self.handler, "/api/nutrition/week")
        )
        self.handler.send_json.assert_called_once_with(
            200, {"ok": True, "balance_days": 7}
        )

    def test_removed_get_routes_are_not_handled(self) -> None:
        for path in (
            "/api/nutrition/fueling",
            "/api/nutrition/templates",
            "/api/nutrition/range",
        ):
            with self.subTest(path=path):
                self.handler.path = path
                self.assertFalse(dispatch_route(self.get_routes, self.handler, path))

    def test_post_entry_route(self) -> None:
        self.handler.read_json.return_value = {
            "meal_date": "2026-09-24",
            "description": "Porridge",
            "kcal": 350,
        }
        self.diary_service.log_meal.return_value = {
            "id": "entry-123",
            "description": "Porridge",
            "kcal": 350,
        }
        handled = dispatch_route(
            self.post_routes, self.handler, "/api/nutrition/entry", method="POST"
        )
        self.assertTrue(handled)
        self.diary_service.log_meal.assert_called_once()
        self.handler.send_json.assert_called_once_with(
            200,
            {
                "ok": True,
                "entry": {"id": "entry-123", "description": "Porridge", "kcal": 350},
            },
        )

    def test_post_delete_route(self) -> None:
        self.handler.read_json.return_value = {"id": "entry-123"}
        self.diary_service.delete_meal.return_value = {
            "status": "ok",
            "deleted_id": "entry-123",
        }
        handled = dispatch_route(
            self.post_routes, self.handler, "/api/nutrition/entry/delete", method="POST"
        )
        self.assertTrue(handled)
        self.diary_service.delete_meal.assert_called_once_with("entry-123")
        self.handler.send_json.assert_called_once_with(
            200, {"ok": True, "status": "ok", "deleted_id": "entry-123"}
        )

    def test_the_removed_sync_route_is_not_handled(self) -> None:
        self.assertFalse(
            dispatch_route(
                self.post_routes, self.handler, "/api/nutrition/sync", method="POST"
            )
        )
        self.handler.read_json.assert_not_called()
        self.handler.send_json.assert_not_called()

    def test_nutrition_refresh_diary_reads_local_meals_and_only_daily_energy(
        self,
    ) -> None:
        self.handler.read_json.return_value = {"area": "diary", "date": "2026-09-23"}
        self.diary_service.sync_status.get_day_summary.return_value = {
            "date": "2026-09-23",
            "entries": [],
        }
        self.nutrition_refresh_service.refresh_nutrition.return_value = {
            "status": "ok",
            "source": "Garmin Connect",
            "records": 1,
        }

        handled = dispatch_route(
            self.post_routes, self.handler, "/api/nutrition/refresh", method="POST"
        )

        self.assertTrue(handled)
        self.diary_service.sync_status.get_day_summary.assert_called_once_with(
            "2026-09-23"
        )
        self.nutrition_refresh_service.refresh_nutrition.assert_called_once_with(
            "daily_stats", date(2026, 9, 23), date(2026, 9, 23)
        )
        self.handler.send_json.assert_called_once_with(
            200,
            {
                "ok": True,
                "area": "diary",
                "status": "ok",
                "meal_status": "local",
                "summary": {"date": "2026-09-23", "entries": []},
                "expenditure_refresh": {
                    "status": "ok",
                    "source": "Garmin Connect",
                    "records": 1,
                },
            },
        )

    def test_nutrition_refresh_diary_exposes_partial_provider_status(self) -> None:
        self.handler.read_json.return_value = {"area": "diary", "date": "2026-09-23"}
        self.diary_service.sync_status.get_day_summary.return_value = {
            "date": "2026-09-23",
            "entries": [],
            "energy_expenditure": {"freshness": "stale"},
        }
        self.nutrition_refresh_service.refresh_nutrition.return_value = {
            "status": "partial",
            "reason": "provider_unavailable",
        }

        dispatch_route(
            self.post_routes, self.handler, "/api/nutrition/refresh", method="POST"
        )

        response = self.handler.send_json.call_args.args[1]
        self.assertEqual(response["status"], "partial")
        self.assertEqual(response["meal_status"], "local")
        self.assertEqual(
            response["summary"]["energy_expenditure"]["freshness"], "partial"
        )

    def test_nutrition_refresh_week_uses_requested_range(self) -> None:
        self.handler.read_json.return_value = {
            "area": "week",
            "days": 182,
            "date": "2026-09-23",
        }
        self.nutrition_refresh_service.refresh_nutrition.return_value = {
            "status": "partial"
        }

        dispatch_route(
            self.post_routes, self.handler, "/api/nutrition/refresh", method="POST"
        )

        self.nutrition_refresh_service.refresh_nutrition.assert_called_once_with(
            "daily_stats", date(2026, 3, 26), date(2026, 9, 23)
        )
        self.handler.send_json.assert_called_once_with(
            200, {"ok": True, "area": "week", "status": "partial"}
        )

    def test_nutrition_refresh_body_uses_bounded_weight_range(self) -> None:
        self.handler.read_json.return_value = {"area": "body"}
        self.nutrition_refresh_service.refresh_nutrition.return_value = {"status": "ok"}

        dispatch_route(
            self.post_routes, self.handler, "/api/nutrition/refresh", method="POST"
        )

        self.nutrition_refresh_service.refresh_nutrition.assert_called_once_with(
            "weight", date(2026, 7, 3), date(2026, 9, 24)
        )

    def test_nutrition_refresh_local_products_never_calls_provider(self) -> None:
        self.handler.read_json.return_value = {"area": "products"}
        self.meal_library_service.product_catalog.list_products.return_value = [
            {"id": "food-1"}
        ]

        dispatch_route(
            self.post_routes, self.handler, "/api/nutrition/refresh", method="POST"
        )

        self.nutrition_refresh_service.refresh_nutrition.assert_not_called()
        self.handler.send_json.assert_called_once_with(
            200,
            {
                "ok": True,
                "area": "products",
                "status": "local",
                "products": [{"id": "food-1"}],
            },
        )

    def test_nutrition_refresh_rejects_invalid_range(self) -> None:
        # The week takes Verlauf's 28, 91, 182 or 365 days (#3704, #3839), the body 14 or 84.
        for payload in (
            {"area": "week", "days": 15},
            {"area": "week", "days": 84},
            {"area": "week", "days": 364},
            {"area": "body", "days": 28},
        ):
            self.handler.read_json.return_value = payload
            with self.assertRaises(AppError):
                dispatch_route(
                    self.post_routes,
                    self.handler,
                    "/api/nutrition/refresh",
                    method="POST",
                )
        self.nutrition_refresh_service.refresh_nutrition.assert_not_called()

    def test_put_entry_route_is_removed(self) -> None:
        # Only the Coach correction changes an entry (#2137, F-018).
        self.handler.read_json.return_value = {"id": "entry-123", "kcal": 500}
        handled = dispatch_route(
            self.put_routes, self.handler, "/api/nutrition/entry", method="PUT"
        )
        self.assertFalse(handled)
        self.diary_service.update_meal.assert_not_called()
        self.handler.send_json.assert_not_called()


class NutritionRouteBodyTests(unittest.TestCase):
    """Routes read real JSON bodies into the real diary on temporary storage."""

    def setUp(self) -> None:
        manager = temp_database(self, "nutrition.db", schema=True)
        self.diary, self.library = build_nutrition_services(
            manager,
            lambda: "2026-09-24T12:00:00+00:00",
            lambda: datetime(2026, 9, 24, 12, 0, tzinfo=UTC),
        )
        self.post_routes = NutritionPostRoutes(lambda: self.diary, lambda: self.library)
        self.put_routes = NutritionPutRoutes(lambda: self.library)

    def test_non_photo_json_routes_keep_the_global_body_cap(self) -> None:
        for method, routes, path in (
            ("POST", self.post_routes, NUTRITION_ENTRY_PATH),
            ("POST", self.post_routes, f"{NUTRITION_PRODUCTS_PATH}/lookup"),
            ("PUT", self.put_routes, NUTRITION_PRODUCTS_PATH),
        ):
            handler = json_route_handler(
                {"description": "Pasta", "kcal": 500}, padding=GLOBAL_BODY_BYTES
            )
            with (
                self.subTest(method=method, path=path),
                self.assertRaises(AppError) as raised,
            ):
                dispatch_route(routes, handler, path, method=method)
            self.assertEqual(raised.exception.status, 413)
        self.assertEqual(
            self.diary.sync_status.get_day_summary("2026-09-24")["entry_count"], 0
        )


class NutritionMacroTotalsTests(unittest.TestCase):
    def test_an_empty_day_has_unknown_totals(self) -> None:
        totals = nutrition_macro_totals([])

        for field in ("total_carbs_g", "total_protein_g", "total_fat_g"):
            self.assertIsNone(totals[field])
        self.assertEqual(
            totals["known_macro_totals"],
            {"carbs_g": None, "protein_g": None, "fat_g": None},
        )
        self.assertEqual(totals["entries_without_macros"], 0)


if __name__ == "__main__":
    unittest.main()
