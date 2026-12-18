"""Authenticated HTTP API routes for nutrition and calorie tracking."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from backend import change_history
from backend.errors import AppError
from backend.http_api.route_table import Access, Route, RouteRequest
from backend.nutrition.diary import NutritionDiaryService
from backend.nutrition.diary_day_marks import DiaryDayMarkService
from backend.nutrition.food_mirror import FOOD_ENTITY_TYPE
from backend.nutrition.macro_ranges import macro_ranges
from backend.nutrition.meal_library import NutritionMealLibraryService
from backend.nutrition.meal_plan import MealPlanService, past_draft
from backend.nutrition.models import validate_iso_date
from backend.nutrition.pot_cooks import PotCookService
from backend.nutrition.race_plan import RaceFuellingPlanService
from backend.nutrition.session_tolerance import SessionToleranceService
from backend.nutrition.shopping_list import ShoppingListService

NUTRITION_ENTRY_PATH = "/api/nutrition/entry"
NUTRITION_PRODUCTS_PATH = "/api/nutrition/products"
TEMPLATES_PATH = "/api/nutrition/templates"
DAY_MARK_PATH = "/api/nutrition/day-mark"
SHOPPING_PATH = "/api/nutrition/shopping"
POT_COOK_PATH = "/api/nutrition/pot-cook"
PLAN_GROUPS_PATH = "/api/nutrition/plan/groups"
REFRESH_ALL_PATH = f"{NUTRITION_PRODUCTS_PATH}/refresh-all"
CLEANUP_PATH = f"{NUTRITION_PRODUCTS_PATH}/cleanup"
REPRICE_PATH = f"{NUTRITION_PRODUCTS_PATH}/reprice"
PRODUCT_ENTITY = "nutrition_product"
INVALID_BODY = "Ungültiger Anfrageinhalt."
# The lengths a refresh takes per area: Verlauf's periods for `week` (#3704), the
# weight's for `body`; the first is the default.
REFRESH_PERIODS = {"week": (28, 91, 182, 365), "body": (84, 14)}
REFRESH_PERIOD_ERRORS = {
    "week": "Der Zeitraum muss 28, 91, 182 oder 365 Tage umfassen.",
    "body": "Der Zeitraum muss 14 oder 84 Tage umfassen.",
}


class NutritionGetRoutes:
    """Handle authenticated nutrition query routes."""

    def __init__(
        self,
        diary_service: Callable[[], NutritionDiaryService],
        meal_library_service: Callable[[], NutritionMealLibraryService],
        local_now: Callable[[], datetime],
        macro_context: Callable[[str], tuple[Any, Any]] | None = None,
        energy_goal: Callable[[], str] | None = None,
        session_fuelling: Callable[[], dict[str, Any]] | None = None,
        race_week: Callable[[], dict[str, Any]] | None = None,
        meal_plan: Callable[[], MealPlanService] | None = None,
        shopping: Callable[[], ShoppingListService] | None = None,
        pot_remainders: Callable[[str | None], dict[str, Any]] | None = None,
    ) -> None:
        self._pot_remainders = pot_remainders
        self._meal_plan = meal_plan
        self._shopping = shopping
        self._session_fuelling = session_fuelling
        self._race_week = race_week
        self._energy_goal = energy_goal
        self._diary_service = diary_service
        self._meal_library_service = meal_library_service
        self._local_now = local_now
        self._macro_context = macro_context

    def _day_summary(self, date_param: str) -> dict[str, Any]:
        diary = self._diary_service()
        summary = diary.sync_status.get_day_summary(date_param)
        # The day's draft meals, outside every total (#4932); today's past their
        # time are `missed` and count nowhere, not even in the plan (#5032).
        now = self._local_now()
        summary["drafts"] = [
            {**draft, "missed": past_draft(draft, now)}
            for draft in diary.drafts(str(summary["date"]))
        ]
        summary["plan"] = self._plan_of(summary)
        if self._macro_context is None:
            return summary
        try:
            weight, calendar = self._macro_context(date_param)
        except AppError, OSError, RuntimeError, ValueError:
            logging.getLogger("intervals_coach").warning(
                "Nutrition reference data unavailable"
            )
            weight, calendar = None, None
        summary["macro_ranges"] = macro_ranges(
            weight,
            calendar,
            date_param,
            summary.get("total_kcal"),
            self._energy_goal() if self._energy_goal else None,
        )
        return summary

    def _plan_of(self, summary: dict[str, Any]) -> dict[str, Any] | None:
        """A day with drafts: what the day holds and plans against its targets,
        from the service of the MCP tool ``check_meal_plan`` (#4978)."""
        if self._meal_plan is None or not summary["drafts"]:
            return None
        try:
            found = self._meal_plan().draft_day(date.fromisoformat(summary["date"]))
        except AppError, OSError, RuntimeError, ValueError:
            logging.getLogger("intervals_coach").warning(
                "Nutrition plan reference unavailable"
            )
            return None
        if found is None:
            return None
        keys = ("proposed", "eaten", "total", "against_targets", "protein_target")
        # The target the drafts were planned against, when it moved (#4994).
        changed = (
            {"target_changed": found["target_changed"]}
            if "target_changed" in found
            else {}
        )
        # Where known: the day's energy availability and planned deficit
        # (#4997), and the evening before a long or hard session (#5060).
        energy = {
            key: found[key]
            for key in ("energy_availability", "planned_deficit", "evening_carbs")
            if key in found
        }
        return (
            {key: found[key] for key in keys}
            | {"targets": found["targets"]}
            | energy
            | changed
        )

    def _products(self, query: dict[str, list[str]]) -> dict[str, Any]:
        meal_library = self._meal_library_service()
        barcode = query.get("barcode", [None])[0]
        term = query.get("q", [None])[0]
        if query.get("source", [None])[0] == "database":
            return {"ok": True, "foods": meal_library.list_database_foods(term)}
        if query.get("scope", [None])[0] == "all":
            catalog = meal_library.product_catalog
            listed = catalog.list_all_products(
                term, audit=query.get("audit", [None])[0] == "1"
            )
            # The food group chip is this list's only (#4993).
            return {"ok": True, "products": catalog.with_groups(listed)}
        if barcode:
            return meal_library.product_catalog.lookup_product({"barcode": barcode})
        return {
            "ok": True,
            "products": meal_library.product_catalog.list_products(
                query=term, favorites_first=True
            ),
        }

    def _components(self, handler: Any, request: RouteRequest) -> None:
        """The components of a logged meal, as the edit addresses them (#3948).

        Request: query `id`, the entry id.

        Response: 200 `{"ok": true, "id", "revision", "components"}`; `revision` is a
        fingerprint of the components that an edit must send back; each component has `index`
        (its position), `kind`, `name`, `amount`, `unit`, the nutrients (`kcal`,
        `carbs_g`, `protein_g`, `fat_g`, `sugar_g`, `fiber_g`, `salt_g`, unknown as
        null) and `nutrition_basis` (its origin). A meal without components is one
        component that keeps its values; a single product or a database meal is
        split into its product or foods.

        Errors: 400 "Ungültige Eintrags-ID."; 404 "Ernährungseintrag nicht gefunden."
        """
        entry_id = request.query.get("id", [""])[0]
        read = self._diary_service().meal_components(entry_id)
        handler.send_json(
            200,
            {
                "ok": True,
                "id": entry_id,
                "revision": read["revision"],
                "components": [
                    {"index": index, **component}
                    for index, component in enumerate(read["components"])
                ],
            },
        )

    def routes(self) -> list[Route]:
        routes = [
            Route("GET", "/api/nutrition/yazio/status", Access.SESSION, self._yazio),
            Route("GET", "/api/nutrition/day", Access.SESSION, self._day),
            Route("GET", "/api/nutrition/week", Access.SESSION, self._week),
            Route("GET", NUTRITION_PRODUCTS_PATH, Access.SESSION, self._product_list),
            Route(
                "GET",
                f"{NUTRITION_ENTRY_PATH}/components",
                Access.SESSION,
                self._components,
            ),
        ]
        if self._session_fuelling is not None:
            routes.append(
                Route(
                    "GET",
                    "/api/nutrition/session-fuelling",
                    Access.SESSION,
                    self._fuelling,
                )
            )
        if self._race_week is not None:
            routes.append(
                Route("GET", "/api/nutrition/race-week", Access.SESSION, self._race)
            )
        if self._meal_plan is not None:
            routes.append(
                Route("GET", PLAN_GROUPS_PATH, Access.SESSION, self._plan_groups)
            )
        if self._shopping is not None:
            routes.append(
                Route("GET", SHOPPING_PATH, Access.SESSION, self._shopping_list)
            )
        if self._pot_remainders is not None:
            routes.append(Route("GET", POT_COOK_PATH, Access.SESSION, self._pot))
        return routes

    def _pot(self, handler: Any, request: RouteRequest) -> None:
        """What is left of one cooked saved pot, for its log dialog (#5000).

        Request: query `id`, the saved meal's id.

        Response: 200 `{"ok": true, "pot", "note"}`; `pot` is `null` without a cook
        of the last 3 days or when nothing is left, else `name`, `template_id`,
        `cooked_on`, `cooked_weight_g`, `remaining_g` (the cooked weight minus the
        cooked grams eaten since the cook day), `planned_g` (its draft meals from
        today, never subtracted), `use_by` (the cook day + 3 days),
        `name_derived_g` (grams of entries read from the meal's name, logged before
        the link existed) and `unknown_entries` (entries whose grams could not be
        read). `note` says the rest holds only when every portion is logged.

        Errors: 400 `invalid_pot_cook` for a missing `id`.
        """
        if self._pot_remainders is None:
            return
        pot_id = request.query.get("id", [""])[0].strip()
        if not pot_id:
            raise AppError(400, "id ist erforderlich.", reason="invalid_pot_cook")
        found = self._pot_remainders(pot_id)
        handler.send_json(
            200,
            {"ok": True, "pot": next(iter(found["pots"]), None), "note": found["note"]},
        )

    def _plan_groups(self, handler: Any, request: RouteRequest) -> None:
        """The food groups of the plan week and the new foods of a day's drafts (#4993).
        The diary asks for it after it drew a day with drafts, so the day's own read
        (`GET /api/nutrition/day`) stays without the week's group read. Its cost is
        one read of the week's meals and hints plus one lookup of the foods of that
        day's drafts in the meal log, bounded by their number: only the meals that
        name those foods are parsed, not the whole diary's usage.

        Request: query `date` (`YYYY-MM-DD`, default today), the day whose drafts
        are named.

        Response: 200 `{"ok": true, "from", "to", "floors", "fat_sources",
        "saturated", "unknown", "new_foods"}`. `from` to `to` is today to today + 6: its eaten
        and planned meals (today's drafts past their time left out). `floors` has
        one row per weekly floor (`vegetables_fruit`, `nuts_seeds`, `plant_oil`,
        `legumes`, `fish`) with `floor_g`, `known_g` and `status` (`reached` or
        `open`); `fat_sources` has `g` and `share_of_fat_pct` (`null` unknown);
        `saturated` is the saturated fat of the components that state it (#5045; left
        out when none does): `g`, `known_fat_g` (the fat of those components),
        `share_of_known_fat_pct`, `share_of_energy_pct` (each left out without its
        base) and `entries_without` (meals with a component whose saturated fat is
        unknown, never counted as 0); `unknown` has `entries` and `kcal` of the meals whose group or grams are
        unknown, so a floor reads from its known grams only. `new_foods` maps the
        id of each draft of `date` that holds a food no confirmed meal ever used to
        the names of those foods. Reads only.

        Errors: 400 "Ungültiges Datumsformat '{value}'. Erwartet wird YYYY-MM-DD." for
        an invalid `date`.
        """
        day = validate_iso_date(
            request.query.get("date", [None])[0] or self._local_now().date().isoformat()
        )
        if self._meal_plan is None:
            return
        found = self._meal_plan().draft_groups(date.fromisoformat(day))
        handler.send_json(200, {"ok": True, **found})

    def _shopping_list(self, handler: Any, request: RouteRequest) -> None:
        """The shopping list of the draft meals of today to a chosen day (#4933, #5002).

        Request: optional query `until`, an ISO day of today to today + 7 (default
        today + 7).

        Response: 200 `{"ok": true, "start", "end", "items", "without_product",
        "leftovers", "open"}`. `items` has one row per saved product or database
        food and unit: `key`, `kind` (`product` or `food`), `name`, `amount` (the
        total of every draft's components) with `unit`, `packages` (whole packages,
        `null` unless the saved product's package size is known in that unit) with
        `package_size` (`amount`, `unit`), `meals` (the drafts it stands in),
        `bought` (the amount the athlete checked off, `null` if none),
        `open_amount` with `open_packages` (what is still to buy: all of `amount`
        until bought, the difference when more is planned than was bought) and
        `checked` (bought and nothing left to buy). `without_product` lists drafts
        and components without a product as `key`, `name`, `meals` and `checked`.
        `leftovers` lists per checked row with a known package size what its
        whole packages leave over (`key`, `name`, `amount`, `unit`). `open` counts
        the rows not checked. Reads only.

        Errors: 400 `invalid_shopping_range` for an `until` outside today to today + 7.
        """
        if self._shopping is not None:
            until = request.query.get("until", [None])[0]
            handler.send_json(200, self._shopping().read(until))

    def _race(self, handler: Any, _request: RouteRequest) -> None:
        """The next race's loading, pre-race meal and fuelling plan (#4913).

        Request: no query.

        Response: 200 `{"ok": true, "race"}` with `race` `null` when neither the
        Intervals.icu calendar window holds an A race nor a plan is stored from
        today on; else also `weight_kg` (the last weigh-in, or `null`),
        `loading` (the 2 days before: `date`, `g_per_kg` `[10, 12]`, `target_g`,
        `carbs_g` logged so far, `entries`, `entries_without_carbs`, `fiber_g`,
        `fat_g`), `loading_foods` (own products and saved meals of the last 12
        weeks with 20 g carbohydrate or more per portion and a known fibre value,
        best carbohydrate per gram fibre first, at most 10: `name`, `carbs_g`,
        `fiber_g`, `carbs_per_fiber_g`, `null` without fibre),
        `pre_race_meal` (`g_per_kg` `[1, 4]`, `hours_before` `[4, 1]`,
        `target_g` and the race-morning entries 4 to 1 h before the plan's
        start), `plan` (the stored plan or `null`), `plan_g_per_h`, `advised`
        (the carbohydrate step of the plan's duration) and `rehearsal`
        (`status` `rehearsed`, `not_rehearsed` or `no_target`: a run reached 90 %
        of the plan's g/h and was marked `good`; `best_g_per_h`, `best_date`,
        `best_tolerance` the mark of that best run or `null`, `needed_g_per_h`)
        and `caffeine` (`null` without a plan; else `steps` with `minute`, `product`,
        `mg` and `above_efsa_single`, `total_mg` of the known steps,
        `unknown_steps`, `mg_per_kg`, `above_max` and `reference` with
        `pre_mg_per_kg`, `pre_minutes_before`, `late_mg_per_kg`, `max_mg_per_kg`,
        `efsa_single_mg` and `efsa_day_mg`). Unknown values are `null`, never 0.

        Errors: none beyond the common ones.
        """
        read = self._race_week
        handler.send_json(200, {"ok": True, **(read() if read else {})})

    def _fuelling(self, handler: Any, _request: RouteRequest) -> None:
        """The long sessions of the last weeks with their fuelling (#4912).

        Request: no query.

        Response: 200 `{"ok": true, "weeks", "source", "sessions", "products"}`;
        `products` is the table per product eaten during the listed sessions
        (`name`, `sessions`, `max_g_per_h`, `good`: in how many sessions the
        athlete marked it `good`, #4925); `sessions` are
        the activities of at least 90 minutes, or with a linked entry, from the
        Garmin activity list of the last 8 weeks,
        newest first, each with `id` (the Garmin activity id), `sport`,
        `started_at_local`, `duration_s`, `advised` (the carbohydrate step:
        `step`, `low_g`, `high_g`, `established_max_g` above 2.5 h), `during`
        (`entries`, `carbs_g`, `carbs_g_per_h`, `volume_ml`, `ml_per_h`,
        `entries_without_volume`, `sodium_mg_per_h` from logged salt,
        `sweat_loss_ml_per_h` from Garmin), `before` (`entries`, `carbs_g`,
        `carbs_g_per_kg`, `minutes_before`) and `entries` (`id`, `side`,
        `description`, `carbs_g`, `volume_ml`, `linked`, `products`: each product
        or database food of the entry as `key` and `name`) and `tolerance`
        (`mark` `good`, `mild` or `stopped` and `symptoms`, or `null` unmarked).
        Unknown values are `null`, never 0.

        Errors: none beyond the common ones.
        """
        read = self._session_fuelling
        handler.send_json(200, {"ok": True, **(read() if read else {})})

    def _yazio(self, handler: Any, _request: RouteRequest) -> None:
        """Last local Yazio authentication check, without contacting Yazio.

        Request: no body.

        Response: 200 `{"status", "checked_at"}`. `status` is `not_configured`
        (`checked_at` `null`), `unchecked` before the first check, else the result of
        the last check (`success`, `auth_failed`, `rate_limited`, `unavailable`) with
        its `checked_at`.

        Errors: none beyond the common ones.
        """
        handler.send_json(
            200, self._meal_library_service().food_database.yazio_connection_status()
        )

    def _week(self, handler: Any, request: RouteRequest) -> None:
        """Nutrition week summary of the closed days before today.

        Request: query `days` (integer, default `7`; `7`, `28`, `91`, `182` or `365`).

        Response: 200 `{"ok": true, "start_date", "end_date", "days", "averages",
        "balance_kcal", "balance_days", "counted_days", "anomalies",
        "expenditure_source"}`. Each item of `days`
        has `date`, `intake_kcal`, `expenditure_kcal` (the day's "Aus deinen Daten"
        total, `expenditure_source` "own", #3600), `balance_kcal`,
        `energy_expenditure` (the wearable's day), the macro totals, the intake
        fields and `day_status` (`counted`, `reason`, `mark`, `entries`,
        `min_entries`, `min_kcal`; `mark` is the athlete's `complete` or
        `exclude` or `null`, `reason` then `marked_complete` or `marked_exclude`;
        `null` for a day the energy model does not read, #4922);
        unknown values are `null`. `averages` gives `{"value", "days"}` per
        field; `counted_days` counts the counted days and `anomalies` lists the
        period's likely logging mistakes, newest first.

        Errors: 400 "Ungültiger Zeitraum." for a non-integer `days`; 400 "Zeitraum muss
        7, 28, 91, 182 oder 365 Tage umfassen." for another number.
        """
        try:
            days = int(request.query.get("days", ["7"])[0])
        except ValueError:
            raise AppError(400, "Ungültiger Zeitraum.") from None
        handler.send_json(
            200,
            {"ok": True, **self._diary_service().sync_status.get_week_summary(days)},
        )

    def _product_list(self, handler: Any, request: RouteRequest) -> None:
        """Product search, barcode lookup or food database entries.

        Request: query `q` (search text, optional), `source`, `scope` and `barcode`,
        checked in this order. `source=database` lists the stored food database entries
        (at most 50, newest first without `q`). `scope=all` lists own products and
        stored database foods matching `q`, each with `usage_count` (the logged meals
        that used it): the best name matches of `q` first, then the most used, then by
        name (#3435). With `audit=1` each product also has `audit` (#4923), the
        findings of the read-only product audit, empty when none: `{"kind":
        "kcal_mismatch", "stored", "computed"}`, `{"kind": "off_drift", "fields":
        [{"field", "stored", "current"}]}` (from the last "Alle aktualisieren" run),
        `{"kind": "uncertain_label", "confidence"}` and `{"kind": "duplicate",
        "with": {"id", "name", "brand", "origin"}}`. The checks run in memory over
        the whole catalog, with no network call; only the Produkte list asks for
        them. A `barcode` looks the product up, local
        first, then the food databases. Otherwise the active own products matching `q`,
        favorites first, at most 50.

        Response: 200. `source=database`: `{"ok": true, "foods"}`, each food with
        `missing_fields`. `scope=all` and the plain list: `{"ok": true, "products"}`;
        an own product has `food_group` while the athlete set one (#4993), and each
        product of `scope=all` has `group` when its food group is known (that tag,
        else the BLS code's or stored categories').
        Barcode: `{"ok": true, "foods", "product", "local", "source"}` with `source`
        `local`, `yazio` or `open_food_facts`, plus a `notice` for a database hit.

        Errors: none beyond the common ones.
        """
        handler.send_json(200, self._products(request.query))

    def _day(self, handler: Any, request: RouteRequest) -> None:
        """Nutrition day summary with macro ranges.

        Request: query `date` (`YYYY-MM-DD`, default today).

        Response: 200 `{"ok": true, ...}` with the day of `get_day_summary`: `date`,
        `total_kcal`, `total_carbs_g`, `total_protein_g`, `total_fat_g`,
        `total_sugar_g`, `total_fiber_g`, `total_salt_g`, `total_saturated_fat_g`,
        `known_macro_totals`,
        `known_intake_totals`, `entries_without_macros`, `entry_count`, `entries` and
        `energy_expenditure`, `sessions` (the day's Garmin activities: `id`, `sport`,
        `started_at_local`, `elapsed_duration_s`; each `pre_session` or `during_session`
        entry also has `session`, its chosen link or else the one its time falls around,
        those fields plus `automatic`, or null) and, when Garmin reports any, `hydration` (`intake_ml`,
        `goal_ml`, `sweat_loss_ml`, `activity_intake_ml`, `source`); a
        macro total is `null` unless every entry reports it. `macro_ranges` maps
        `protein_g`, `carbs_g` and `fat_g` to `[low, high]` where weight and training
        calendar allow it. `drafts` lists the day's draft meals of a meal plan (#4932),
        entries with `planned` true that no total, range or sync counts; a past day
        has none. `plan` (a day with drafts from today to today + 7, else null)
        holds `proposed` (the drafts' sums), `eaten`, `total` (both together),
        `against_targets` (kcal, carbs_g, protein_g and fat_g, each `value`,
        `target`, `status` below, within, above or unknown), `protein_target` and
        `targets`, as the MCP tool `check_meal_plan` returns them for the same day,
        `energy_availability` (`kcal_per_kg_ffm`, `training_kcal_estimate`, `status`
        below_30, below_45 or null) when the fat-free mass and the day's training
        estimate are known, `planned_deficit` (`kcal`, `protected` where true,
        `reason`) with the goal "lose" (#4997), `evening_carbs` (`carbs_g`, `min_g`,
        `reason`, `session`, as `check_meal_plan`) the evening before a long or hard session
        (#5060), and `target_changed` (`planned_with`, `now`,
        `fields`) when the target moved since the day's drafts were saved (#4994).

        Errors: 400 "Ungültiges Datumsformat '{value}'. Erwartet wird YYYY-MM-DD." for
        an invalid `date`.
        """
        date_param = (
            request.query.get("date", [None])[0] or self._local_now().date().isoformat()
        )
        handler.send_json(200, {"ok": True, **self._day_summary(date_param)})


class NutritionPostRoutes:
    """Handle authenticated nutrition mutations and synchronization."""

    def __init__(
        self,
        diary_service: Callable[[], NutritionDiaryService],
        meal_library_service: Callable[[], NutritionMealLibraryService],
        nutrition_refresh_service: Callable[[], Any] | None = None,
        local_now: Callable[[], datetime] | None = None,
        product_refresh: Any = None,
        product_cleanup: Callable[[], Any] | None = None,
        race_plan: Callable[[], RaceFuellingPlanService] | None = None,
        product_reprice: Callable[[], Any] | None = None,
        session_tolerance: Callable[[], SessionToleranceService] | None = None,
        pot_cook: Callable[[], PotCookService] | None = None,
    ) -> None:
        self._pot_cook = pot_cook
        self._session_tolerance = session_tolerance
        self._race_plan = race_plan
        self._product_cleanup = product_cleanup
        self._product_reprice = product_reprice
        self._product_refresh = product_refresh
        self._diary_service = diary_service
        self._meal_library_service = meal_library_service
        self._nutrition_refresh_service = nutrition_refresh_service
        self._local_now = local_now or datetime.now

    def routes(self) -> list[Route]:
        return (
            [
                Route(
                    "POST",
                    path,
                    Access.SESSION_CSRF,
                    handle,
                    replayable=path in (NUTRITION_ENTRY_PATH, f"{TEMPLATES_PATH}/log"),
                )
                for path, handle in (
                    ("/api/nutrition/yazio/check", self._check_yazio),
                    (NUTRITION_ENTRY_PATH, self._create),
                    (f"{NUTRITION_ENTRY_PATH}/delete", self._delete),
                    (f"{NUTRITION_ENTRY_PATH}/confirm", self._confirm),
                    (f"{NUTRITION_ENTRY_PATH}/add-product", self._add_product),
                    (f"{NUTRITION_ENTRY_PATH}/components", self._edit_components),
                    (f"{NUTRITION_ENTRY_PATH}/estimate", self._set_estimate),
                    (f"{NUTRITION_ENTRY_PATH}/session", self._set_session),
                    ("/api/nutrition/refresh", self._refresh),
                    (TEMPLATES_PATH, self._save_template),
                    (f"{TEMPLATES_PATH}/from-entry", self._template_from_entry),
                    (f"{TEMPLATES_PATH}/delete", self._delete_template),
                    (f"{TEMPLATES_PATH}/favorite", self._favorite_template),
                    (f"{TEMPLATES_PATH}/not-suggest", self._not_suggest_template),
                    (f"{TEMPLATES_PATH}/log", self._log_template),
                    (NUTRITION_PRODUCTS_PATH, self._save_product),
                    (f"{NUTRITION_PRODUCTS_PATH}/lookup", self._lookup_product),
                    (f"{NUTRITION_PRODUCTS_PATH}/archive", self._archive_product),
                    (f"{NUTRITION_PRODUCTS_PATH}/favorite", self._favorite_product),
                    (
                        f"{NUTRITION_PRODUCTS_PATH}/not-suggest",
                        self._not_suggest_product,
                    ),
                    (
                        f"{NUTRITION_PRODUCTS_PATH}/database/delete",
                        self._forget_database_food,
                    ),
                    (
                        f"{NUTRITION_PRODUCTS_PATH}/database/refresh",
                        self._refresh_database_food,
                    ),
                )
            ]
            + (
                [
                    Route(
                        "POST", REFRESH_ALL_PATH, Access.SESSION_CSRF, self._refresh_all
                    ),
                    Route(
                        "GET", REFRESH_ALL_PATH, Access.SESSION, self._refresh_all_state
                    ),
                ]
                if self._product_refresh is not None
                else []
            )
            + [Route("GET", TEMPLATES_PATH, Access.SESSION, self._list_templates)]
            + (
                [
                    Route(
                        "POST",
                        "/api/nutrition/race-plan",
                        Access.SESSION_CSRF,
                        self._save_race_plan,
                    ),
                    Route(
                        "POST",
                        "/api/nutrition/race-plan/delete",
                        Access.SESSION_CSRF,
                        self._delete_race_plan,
                    ),
                ]
                if self._race_plan is not None
                else []
            )
            + (
                [
                    Route(
                        "POST",
                        "/api/nutrition/session-tolerance",
                        Access.SESSION_CSRF,
                        self._save_session_tolerance,
                    )
                ]
                if self._session_tolerance is not None
                else []
            )
            + (
                [Route("POST", POT_COOK_PATH, Access.SESSION_CSRF, self._save_pot_cook)]
                if self._pot_cook is not None
                else []
            )
            + (
                [
                    Route("GET", CLEANUP_PATH, Access.SESSION, self._cleanup_preview),
                    Route("POST", CLEANUP_PATH, Access.SESSION_CSRF, self._cleanup),
                ]
                if self._product_cleanup is not None
                else []
            )
            + (
                [
                    Route("GET", REPRICE_PATH, Access.SESSION, self._reprice_preview),
                    Route("POST", REPRICE_PATH, Access.SESSION_CSRF, self._reprice),
                ]
                if self._product_reprice is not None
                else []
            )
        )

    def _save_race_plan(self, handler: Any, _request: RouteRequest) -> None:
        """Store the fuelling plan of one race day, replacing that day's plan (#4913).

        Request: JSON body `{"race_date": "YYYY-MM-DD", "race_name": string,
        "start_time": "HH:MM" or null, "duration_s": number or null,
        "target_carbs_g_per_h": number or null, "items": [{"minute": integer,
        "product": string, "carbs_g", "volume_ml", "sodium_mg"}]}`; the amounts are
        optional. The same plan the MCP tool `save_race_fuelling_plan` stores.

        Response: 200 `{"ok": true, "plan", "change"}` with the stored plan and the
        undo reference; `change` is `null` when the plan was already stored as sent.

        Errors: 400 `invalid_race_plan` for unknown fields, a race day in the past,
        a bad time or number, or more than 60 steps.
        """
        if self._race_plan is None:
            return
        payload = _read_object(handler)
        with change_history.collect_changes() as changes:
            saved = self._race_plan().save(payload)
        change = _change(changes, "race_fuelling_plan").get("change")
        handler.send_json(200, {"ok": True, "plan": saved["plan"], "change": change})

    def _delete_race_plan(self, handler: Any, _request: RouteRequest) -> None:
        """Remove the fuelling plan of one race day, in the app only (#4913).

        Request: JSON body `{"race_date": "YYYY-MM-DD"}`. No MCP tool deletes a plan.

        Response: 200 `{"ok": true, "deleted", "change"}` with the removed plan and
        the undo reference that puts it back.

        Errors: 400 `invalid_race_plan` for a bad date; 404 `race_plan_not_found`.
        """
        if self._race_plan is None:
            return
        payload = _read_object(handler)
        with change_history.collect_changes() as changes:
            deleted = self._race_plan().delete(payload.get("race_date"))
        change = _change(changes, "race_fuelling_plan").get("change")
        handler.send_json(200, {"ok": True, "deleted": deleted, "change": change})

    def _save_session_tolerance(self, handler: Any, _request: RouteRequest) -> None:
        """Store the gut tolerance of one fuelled session, replacing its mark (#4925).

        Request: JSON body `{"garmin_activity_id": string, "mark": "good" | "mild" |
        "stopped", "symptoms": [...]}`; `symptoms` is optional, a list of
        `nausea`, `stitch`, `bloating`, `diarrhoea` and `reflux`. The same mark the
        MCP tool `save_session_tolerance` stores; a mark can be changed, never
        removed.

        Response: 200 `{"ok": true, "tolerance", "change"}` with the stored mark
        (`garmin_activity_id`, `mark`, `symptoms`, `updated_at`) and the undo
        reference; `change` is `null` when it was already stored as sent.

        Errors: 400 `invalid_tolerance` for an unknown field, mark or symptom,
        400 `session_not_found` for an activity not in the Garmin activity list.
        """
        if self._session_tolerance is None:
            return
        payload = _read_object(handler)
        with change_history.collect_changes() as changes:
            saved = self._session_tolerance().save(payload)
        change = _change(changes, "session_tolerance").get("change")
        handler.send_json(
            200, {"ok": True, "tolerance": saved["tolerance"], "change": change}
        )

    def _save_pot_cook(self, handler: Any, _request: RouteRequest) -> None:
        """Store that a saved pot was cooked today, replacing its earlier cook (#5000).

        Request: JSON body `{"id": string, "cooked_weight_g": number}`; `id` is a
        saved meal with a `cooked_weight_g`; `cooked_weight_g` (above 0 up to 50000)
        is the weight of this cook and defaults to the saved meal's own. The cook
        day is the local today. The same cook the MCP tool `save_pot_cook` stores.

        Response: 200 `{"ok": true, "pot_cook", "change"}` with the cook (`name`,
        `cooked_on`, `cooked_weight_g`) and the undo reference; `change` is `null`
        when the same cook was already stored today.

        Errors: 400 `invalid_pot_cook` for an unknown field, a bad `id` or a weight
        outside the range; 400 `not_a_pot` for a saved meal without a cooked
        weight; 404 "Gespeicherte Mahlzeit nicht gefunden.".
        """
        if self._pot_cook is None:
            return
        payload = _read_object(handler)
        with change_history.collect_changes() as changes:
            saved = self._pot_cook().save(payload)
        handler.send_json(
            200,
            {
                "ok": True,
                "pot_cook": saved["pot_cook"],
                "change": _change(changes, "pot_cook").get("change"),
            },
        )

    def _refresh_all(self, handler: Any, _request: RouteRequest) -> None:
        """Re-check every product in the background; gaps fill, known values stay.

        Request: JSON object; its content is ignored. A run already in progress
        is not started again.

        Response: 200 as `GET /api/nutrition/products/refresh-all`.

        Errors: none beyond the common ones.
        """
        handler.read_json()
        handler.send_json(200, self._product_refresh.start())

    def _cleanup_preview(self, handler: Any, request: RouteRequest) -> None:
        """The products a cleanup with `days` would remove (#3444).

        Request: query `days`, one of 30, 90, 180 or 365.

        Response: 200 `{"days", "count", "products"}`, each product `id`, `name`,
        `brand`, `last_used` (newest meal day or null) and `created_at`; newest
        use first. Favorites and products a saved meal or template uses are
        never listed.

        Errors: 400 `invalid_days` "Bitte 30, 90, 180 oder 365 Tage wählen.".
        """
        if self._product_cleanup is not None:
            days = request.query.get("days", [None])[0]
            handler.send_json(200, self._product_cleanup().preview(days))

    def _cleanup(self, handler: Any, _request: RouteRequest) -> None:
        """Remove the products not used for `days`, as one undoable run (#3444).

        Request: JSON body `{"days": 30 | 90 | 180 | 365, "confirmed": true}`. The
        server finds the products itself, as the preview does: own products are
        archived, stored database foods removed.

        Response: 200 `{"ok": true, "count", "change"}`; `change` undoes the whole
        run through `POST /api/change-history/undo` (null when nothing was removed).

        Errors: 400 `confirmation_required` "Das Aufräumen muss ausdrücklich
        bestätigt werden."; 400 `invalid_days` "Bitte 30, 90, 180 oder 365 Tage
        wählen.".
        """
        if self._product_cleanup is not None:
            payload = _read_object(handler)
            handler.send_json(200, self._product_cleanup().run(payload))

    def _reprice_preview(self, handler: Any, request: RouteRequest) -> None:
        """The past meals a correction of one product would change (#4926).

        Request: query `id`, the product or stored database food. Nothing is written.

        Response: 200 `{"product": {"id", "name"}, "count", "days", "entries",
        "totals"}`; each entry `id`, `meal_date`, `meal_type`, `kcal_before` and
        `kcal_after`, newest first; `totals` the signed change of `kcal`, `carbs_g`,
        `protein_g` and `fat_g`. Only meals that hold other values than the product
        has now are listed; an archived product lists none.

        Errors: 400 `invalid_product_id` "Produkt-ID fehlt."; 404
        `nutrition_product_not_found` "Produkt nicht gefunden.".
        """
        if self._product_reprice is not None:
            product_id = request.query.get("id", [None])[0]
            handler.send_json(200, self._product_reprice().preview(product_id))

    def _reprice(self, handler: Any, _request: RouteRequest) -> None:
        """Correct the past meals of a product with its current values (#4926).

        Request: JSON body `{"id": string, "confirmed": true}`. The server finds the
        meals itself, as the preview does, and keeps each component's amount and unit.
        This rewrites past snapshots on the athlete's explicit request. Every changed
        day is marked for the Intervals.icu nutrition totals like any edit of an old meal.

        Response: 200 `{"ok": true, "count", "change"}`, plus `remote_intervals` when
        Intervals.icu is set up; `change` undoes the whole run through
        `POST /api/change-history/undo` (null when no meal changed).

        Errors: 400 `confirmation_required` "Die Korrektur muss ausdrücklich bestätigt
        werden."; 400 `invalid_product_id` "Produkt-ID fehlt."; 404
        `nutrition_product_not_found` "Produkt nicht gefunden."; 400
        `change_history_limit` "Die Korrektur ist zu groß, um sie rückgängig machen zu
        können.".
        """
        if self._product_reprice is not None:
            payload = _read_object(handler)
            handler.send_json(200, self._product_reprice().run(payload))

    def _refresh_all_state(self, handler: Any, _request: RouteRequest) -> None:
        """The progress of the current or last run re-checking every product.

        Request: no query, no body.

        Response: 200 `{"running": bool}`, after a start also `total`, `done`,
        `filled`, `unchanged`, `skipped` (own products without an EAN),
        `failed`, `drifting` (own products whose values differ from the Open Food
        Facts values fetched in the run, #4923), `unchecked` (own products with an
        EAN not compared because the newest stored entry of the EAN is no Open Food
        Facts entry fetched in the run), `started_at` and, once ended,
        `finished_at`.

        Errors: none beyond the common ones.
        """
        handler.send_json(200, self._product_refresh.state())

    def _check_yazio(self, handler: Any, _request: RouteRequest) -> None:
        """Explicitly check Yazio authentication; the result is kept in memory.

        Request: JSON object; its content is ignored.

        Response: 200 `{"status", "checked_at"}`: `not_configured` (`checked_at` `null`)
        without Yazio credentials, else `success`, `auth_failed`, `rate_limited` or
        `unavailable` with the check time.

        Errors: none beyond the common ones.
        """
        handler.read_json()
        handler.send_json(
            200, self._meal_library_service().food_database.check_yazio_connection()
        )

    def _create(self, handler: Any, _request: RouteRequest) -> None:
        """Log a meal; returns a `change` undo reference.

        Request: JSON body, either `components` alone or one meal. Meal fields:
        `description` (cut to 500 characters; required unless `product_id` supplies it),
        `kcal` (0 to 10000, or `calories`; required unless `product_id`,
        `food_ingredients` or `components` supply it), optional `carbs_g`, `protein_g`,
        `fat_g` (0 to 1000, or `carbs`, `carbohydrates`, `protein`, `fat`), `meal_date`
        (or `date`, default today), `meal_time` (or `logged_at`; a time or an ISO
        timestamp; without one `breakfast`, `lunch` and `dinner` take 09:00, 12:00
        and 18:00, other types today the current time, else no known time),
        `logged_time_known` (boolean; `false` needs `meal_type`),
        `estimate_uncertain` (boolean, default false: the amounts were estimated),
        `meal_type` (`breakfast`, `lunch`, `dinner`, `snack`, `pre_session`,
        `during_session`; default derived from the time, never a session slot),
        `volume_ml` (drink volume above 0 up to 10000, absent when not stated),
        `source` (`manual`, `voice`, `photo`, `coach`; anything else is
        `manual`), `planned` (`true` saves a draft meal for today to today + 7 that
        counts nowhere until it is taken over, #4932; else 400 `draft_out_of_range`),
        `packaging_label` (`true` marks label values), `food_ingredients`
        (list of `{food_id, amount, unit}`) or `product_id` with `amount` and `unit`
        (nutrients calculated from the saved product). `components` is a list of 1 to 20
        items `{kind, amount, unit}` plus `product_id` (`local_product`), `food_id`
        (`database`) or `name`, `kcal`, `carbs_g`, `protein_g`, `fat_g` (`manual`,
        `estimate`, `packaging_label`); `unit` is `g`, `ml` or `portion`. It excludes
        `product_id`, `food_ingredients`, `nutrition_basis` and every nutrient field.

        Response: 200 `{"ok": true, "entry", "change"}`; `entry` is the stored entry
        (`id`, `meal_date`, `logged_at`, `meal_type`, `description`, `kcal`, the macros,
        `source`, `nutrition_basis`, `sync_state`, `logged_time_known`,
        `estimate_uncertain`), `change` the
        undo reference. A repeated `Idempotency-Key` header (UUID) answers the stored
        result and writes nothing; the same key on another path answers 409.

        Errors: 400 "Beschreibung der Mahlzeit ist erforderlich."; 400 "Kalorienangabe
        (kcal) ist erforderlich."; 400 "Kalorien müssen zwischen 0 und 10000 liegen.";
        400 "Ungültiges Datumsformat '{value}'. Erwartet wird YYYY-MM-DD."; 400
        "Ungültige Uhrzeit '{value}'."; 400 "Bei unbekannter Uhrzeit ist der Mahlzeittyp
        erforderlich."; 400 "Ungültiger Mahlzeittyp '{value}'. Erlaubt sind: breakfast,
        lunch, dinner, snack, pre_session, during_session."; 400 "Volumen muss größer als 0
        sein."; 400 `session_not_found` "Einheit nicht gefunden."; 400 "Komponenten dürfen nicht mit Einzelzutaten,
        Summenwerten oder clientseitiger Herkunft kombiniert werden."; 400 "1 bis 20
        Mahlzeitenkomponenten sind erforderlich."; 400 "Ungültige Mahlzeitenkomponente."
        and 400 "Einheit muss g, ml oder portion sein." for a malformed component; 404
        `nutrition_product_not_found` "Produkt nicht gefunden." and 409
        `nutrition_product_archived` "Archivierte Produkte können nicht erfasst werden."
        for an unknown or archived product; 400 `food_unit_mismatch` when `unit` differs
        from the basis unit of the product; 400 `food_energy_missing` for a component
        without calorie value.
        """
        with change_history.collect_changes() as changes:
            entry = self._diary_service().log_meal(handler.read_json())
        handler.send_json(200, {"ok": True, "entry": entry, **_change(changes)})

    def _list_templates(self, handler: Any, _request: RouteRequest) -> None:
        """The saved meals, each for one portion.

        Request: no query, no body.

        Response: 200 `{"templates"}`; each template has `id`, `name`,
        `description`, `meal_type`, `kcal`, `carbs_g`, `protein_g`, `fat_g`,
        `source`, `nutrition_basis` and `updated_at`; a batch meal also has
        `cooked_weight_g`, and its values are the whole pot's; `favorite` and
        `not_suggest` are true while set and absent otherwise (#4993).

        Errors: none beyond the common ones.
        """
        handler.send_json(
            200, {"templates": self._meal_library_service().list_templates()}
        )

    def _save_template(self, handler: Any, _request: RouteRequest) -> None:
        """Create or change a saved meal, with the server's nutrient values.

        Request: JSON body of the Coach tool `save_nutrition_template`: `name` (1 to 120
        characters, unique), optional `id` (changes that saved meal), `description`,
        `meal_type` and either `components` (1 to 20 items as in `POST
        /api/nutrition/entry`, calculated by the server) or `food_ingredients`, or
        the values `kcal`, `carbs_g`, `protein_g`, `fat_g`. Optional
        `cooked_weight_g` (above 0 up to 50000) marks a batch meal: its values are
        the whole pot's (up to 50000 kcal and 5000 g per nutrient, instead of
        10000 kcal and 1000 g) and this is the pot's weighed cooked total in grams;
        an update without it keeps it, `null` clears it. A saved meal never
        changes diary entries already logged.

        Response: 200 `{"ok": true, "template", "change"}`; `change` is the undo
        reference of the saved meal.

        Errors: 400 "Mahlzeitname muss 1 bis 120 Zeichen enthalten."; 409 "Dieser
        Mahlzeitname ist bereits vergeben. Lies die Vorlage und ändere sie
        gezielt."; 400 "Das gegarte Gesamtgewicht muss eine Zahl größer als 0 und
        höchstens 50000 g sein."; 400 "Maximal 200 gespeicherte Mahlzeiten sind möglich."; 404
        "Gespeicherte Mahlzeit nicht gefunden." for an unknown `id`; the component
        errors of `POST /api/nutrition/entry`.
        """
        with change_history.collect_changes() as changes:
            template = self._meal_library_service().save_template(_read_object(handler))
        handler.send_json(
            200,
            {
                "ok": True,
                "template": template,
                **_change(changes, "nutrition_template"),
            },
        )

    def _template_from_entry(self, handler: Any, _request: RouteRequest) -> None:
        """Keep a logged meal as a saved meal.

        Request: JSON body `{"id": string, "name": string}`; `id` is the diary
        entry, `name` the saved meal's name (1 to 120 characters, unique). The
        entry's values and basis are copied as stored for one portion; a meal in a
        session slot becomes a snack.

        Response: 200 `{"ok": true, "template", "change"}`.

        Errors: 404 "Ernährungseintrag nicht gefunden." for an unknown entry; the
        name errors of `POST /api/nutrition/templates`.
        """
        payload = _read_object(handler)
        entry = self._diary_service().get_meal(str(payload.get("id") or ""))
        with change_history.collect_changes() as changes:
            template = self._meal_library_service().save_template_from_meal(
                entry, payload.get("name")
            )
        handler.send_json(
            200,
            {
                "ok": True,
                "template": template,
                **_change(changes, "nutrition_template"),
            },
        )

    def _delete_template(self, handler: Any, _request: RouteRequest) -> None:
        """Delete a saved meal; logged diary entries stay as they are.

        Request: JSON body `{"id": string, "confirmed": true}`.

        Response: 200 `{"ok": true, "deleted_id", "change"}`.

        Errors: 409 "Das Löschen muss bestätigt werden." without `confirmed: true`;
        404 "Gespeicherte Mahlzeit nicht gefunden.".
        """
        payload = _read_object(handler)
        if payload.get("confirmed") is not True:
            raise AppError(409, "Das Löschen muss bestätigt werden.")
        result = self._meal_library_service().delete_template(
            str(payload.get("id") or "")
        )
        handler.send_json(200, {"ok": True, **result})

    def _favorite_template(self, handler: Any, _request: RouteRequest) -> None:
        """Mark or unmark a saved meal as favorite (#4993).

        Request: JSON body `{"id": string, "value": boolean}`.

        Response: 200 `{"ok": true, "template", "change"}`; `template.favorite` is
        true while set and absent otherwise; `change` is the undo reference
        and absent when nothing changed.

        Errors: 400 "favorite muss true oder false sein."; 404 "Gespeicherte
        Mahlzeit nicht gefunden."
        """
        self._flag_template(handler, "favorite")

    def _not_suggest_template(self, handler: Any, _request: RouteRequest) -> None:
        """Set or clear "nicht vorschlagen" of a saved meal: meal plans never
        propose it (#4993).

        Request: JSON body `{"id": string, "value": boolean}`.

        Response: 200 `{"ok": true, "template", "change"}`; `template.not_suggest`
        is true while set and absent otherwise; `change` is the undo
        reference and absent when nothing changed.

        Errors: 400 "not_suggest muss true oder false sein."; 404 "Gespeicherte
        Mahlzeit nicht gefunden."
        """
        self._flag_template(handler, "not_suggest")

    def _flag_template(self, handler: Any, flag: str) -> None:
        payload = _read_object(handler)
        with change_history.collect_changes() as changes:
            template = self._meal_library_service().set_template_flag(
                str(payload.get("id") or ""), flag, payload.get("value")
            )
        handler.send_json(
            200,
            {
                "ok": True,
                "template": template,
                **_change(changes, "nutrition_template"),
            },
        )

    def _log_template(self, handler: Any, _request: RouteRequest) -> None:
        """Log a saved meal on a day, for a number of portions or cooked grams.

        Request: JSON body `{"id": string, "portions": number, "cooked_g": number,
        "meal_date": string, "meal_time": string, "meal_type": string,
        "volume_ml": number, "planned": boolean}`; `planned` true saves a draft meal
        for today to today + 7 (#4932, #4978); `portions` is above 0 up to 20 (default 1; for a
        batch meal with `cooked_weight_g` the share of the whole pot, 0.25 is a
        quarter, and one of `portions` or `cooked_g` is required). `cooked_g` is the weighed amount eaten of a batch meal, above 0 up
        to 20 times its `cooked_weight_g`; the entry is `cooked_g / cooked_weight_g`
        of the saved values and its description names "350 g von 1850 g". The other
        fields are optional and as in `POST /api/nutrition/entry`. The values are
        the saved meal's, scaled by the server. A repeated `Idempotency-Key` header
        (UUID) answers the stored result and writes nothing; the same key on another
        path answers 409.

        Response: 200 `{"ok": true, "entry", "change"}`.

        Errors: 404 "Gespeicherte Mahlzeit nicht gefunden."; 400 "Ungültige
        Portionsanzahl." or "Portionsanzahl muss größer als 0 und höchstens 20
        sein."; 400 for `cooked_g` with `portions`, for `cooked_g` on a meal without
        `cooked_weight_g`, and for `cooked_g` that is not above 0 or above 20 times
        the cooked weight; the date, time and type errors of `POST
        /api/nutrition/entry`.
        """
        payload = _read_object(handler)
        with change_history.collect_changes() as changes:
            entry = self._diary_service().log_template(
                str(payload.get("id") or ""),
                payload.get("portions"),
                cooked_g=payload.get("cooked_g"),
                meal_date=payload.get("meal_date"),
                meal_time=payload.get("meal_time"),
                meal_type=payload.get("meal_type"),
                volume_ml=payload.get("volume_ml"),
                planned=payload.get("planned"),
            )
        handler.send_json(200, {"ok": True, "entry": entry, **_change(changes)})

    def _add_product(self, handler: Any, _request: RouteRequest) -> None:
        """Add a saved product to a logged meal as one more component.

        Request: JSON body `{"id": string, "product_id": string, "amount": number,
        "unit": string}`; `id` is the entry id, `amount` is above 0 up to 10000, `unit`
        must be the basis unit of the product (`g`, `ml` or `portion`). The entry
        becomes a composite of at most 20 components and its description gains " +
        {product name}".

        Response: 200 `{"ok": true, "entry", "change"}` with the updated entry and the
        undo reference.

        Errors: 400 "Ungültige Eintrags-ID." for a missing `id`; 404 "Ernährungseintrag
        nicht gefunden."; 404 `nutrition_product_not_found` "Produkt nicht gefunden.";
        409 `nutrition_product_archived` "Archivierte Produkte können nicht erfasst
        werden."; 400 "Komponentenreferenz muss eine Zeichenkette sein." for a missing
        `product_id`; 400 "Ungültige Komponentenmenge." or 400 "Komponentenmenge muss
        größer als 0 sein."; 400 "Einheit muss g, ml oder portion sein."; 400
        `food_unit_mismatch` "Komponenteneinheit stimmt nicht mit dem Produkt überein.";
        400 `food_energy_missing` "Für dieses Produkt fehlt der Kalorienwert."; 400
        "Eine Mahlzeit kann höchstens 20 Komponenten enthalten."
        """
        payload = _read_object(handler)
        with change_history.collect_changes() as changes:
            entry = self._diary_service().add_product_to_meal(
                str(payload.get("id") or ""),
                str(payload.get("product_id") or ""),
                payload.get("amount"),
                str(payload.get("unit") or ""),
            )
        handler.send_json(200, {"ok": True, "entry": entry, **_change(changes)})

    def _edit_components(self, handler: Any, _request: RouteRequest) -> None:
        """Remove, resize, swap or add components of a logged meal, and change its day,
        type or time (#3948, #3985, #4270).

        Request: JSON body `{"id": string, "revision": string, "edits": [...], "meal": {...}}`;
        `edits` and `meal` are each optional, one is required. `meal` changes the meal
        itself: `meal_date` (YYYY-MM-DD), `meal_type` (a new type moves a default time to the type's
        default), and `meal_time` (HH:MM) or `logged_time_known: false` (the time is
        unknown, only the type stays); a `meal` without `edits` leaves the components and
        the origin as stored. `id` is the
        entry id, `revision` the one `GET /api/nutrition/entry/components` returned, and
        each edit names a component by its `index` (see
        `GET /api/nutrition/entry/components`) and is one of `{"index", "remove": true}`,
        `{"index", "amount"}` (above 0 up to 10000, the same unit) or a swap
        `{"index", "food_id"}` / `{"index", "product_id"}` with optional `amount` and
        `unit` (default: the component's own, so the amount stays). An add
        `{"add": {"food_id" | "product_id", "amount", "unit"}}` names no index and
        appends one component, at most 20 in all. Every index at
        most once, other components stay as stored. The server scales the nutrients from
        the stored snapshot or calculates them from the food or product and the amount;
        the client sends none. The meal becomes a composite; a description that starts
        with an amount in g, ml, portions or packages is rebuilt from the components ("166 g Brötchen, 14 g Salami"),
        any other name stays; templates and saved meals are not changed.

        Response: 200 `{"ok": true, "entry", "change"}` with the updated entry and the
        undo reference.

        Errors: 400 "Ungültige Eintrags-ID."; 404 "Ernährungseintrag nicht gefunden.";
        409 `meal_changed` "Die Mahlzeit hat sich geändert. Bitte erneut öffnen." when the
        components differ from the `revision`; 400 "Ungültige Änderung der
        Mahlzeitenkomponenten." for a malformed edit; 400
        `last_component` when nothing would remain; 400 "Eine Mahlzeit kann höchstens 20
        Komponenten enthalten."; 400 "Ungültige Komponentenmenge." or
        "Komponentenmenge muss größer als 0 sein."; 404 `food_not_found`, 404
        `nutrition_product_not_found`, 409 `nutrition_product_archived`, 400
        `food_unit_mismatch` and 400 `food_energy_missing` for a swap or add target.
        """
        payload = _read_object(handler)
        with change_history.collect_changes() as changes:
            entry = self._diary_service().edit_components(
                str(payload.get("id") or ""),
                payload.get("edits"),
                payload.get("revision"),
                payload.get("meal"),
            )
        handler.send_json(200, {"ok": True, "entry": entry, **_change(changes)})

    def _set_estimate(self, handler: Any, _request: RouteRequest) -> None:
        """Mark a meal's amounts as estimated (restaurant, friends), or clear the mark.

        Request: JSON body `{"id": string, "estimate_uncertain": boolean}`.

        Response: 200 `{"ok": true, "entry", "change"}` with the updated entry and the
        undo reference. The logged values are never changed (#3100).

        Errors: 400 "Ungültige Eintrags-ID."; 404 "Ernährungseintrag nicht gefunden.";
        400 "estimate_uncertain muss true oder false sein."
        """
        payload = _read_object(handler)
        flag = payload.get("estimate_uncertain")
        if not isinstance(flag, bool):
            raise AppError(400, "estimate_uncertain muss true oder false sein.")
        with change_history.collect_changes() as changes:
            entry = self._diary_service().correct_meal(
                str(payload.get("id") or ""), {"estimate_uncertain": flag}
            )
        handler.send_json(200, {"ok": True, "entry": entry, **_change(changes)})

    def _set_session(self, handler: Any, _request: RouteRequest) -> None:
        """Link a "Vor/Während der Einheit" entry to a Garmin activity, or to none.

        Request: JSON body `{"id": string, "session_id": string or null}`; `id` is the
        entry id, `session_id` a Garmin activity id, `null` for "no session". The
        choice is kept and wins over the entry's time (#4912).

        Response: 200 `{"ok": true, "entry", "change"}` with the updated entry and the
        undo reference.

        Errors: 400 "Ungültige Eintrags-ID."; 404 "Ernährungseintrag nicht gefunden.";
        400 `session_not_found` "Einheit nicht gefunden."; 400 "Eine Einheit kann nur bei
        „Vor/Während der Einheit“ gesetzt werden." for another meal type; 400
        "session_id ist erforderlich." without the key.
        """
        payload = _read_object(handler)
        if "session_id" not in payload:
            raise AppError(400, "session_id ist erforderlich.")
        with change_history.collect_changes() as changes:
            entry = self._diary_service().correct_meal(
                str(payload.get("id") or ""), {"session_id": payload["session_id"]}
            )
        handler.send_json(200, {"ok": True, "entry": entry, **_change(changes)})

    def _delete(self, handler: Any, _request: RouteRequest) -> None:
        """Delete a logged meal.

        Request: JSON body `{"id": string}` (or `entry_id`), the entry id.

        Response: 200 `{"ok": true, "status": "ok", "deleted_id", "change"}`; `change`
        is the undo reference.

        Errors: 400 "id ist erforderlich zum Löschen." for a missing id; 404
        "Ernährungseintrag nicht gefunden."
        """
        payload = _read_object(handler)
        entry_id = payload.get("id") or payload.get("entry_id")
        if not entry_id:
            raise AppError(400, "id ist erforderlich zum Löschen.")
        with change_history.collect_changes() as changes:
            result = self._diary_service().delete_meal(str(entry_id))
        handler.send_json(200, {"ok": True, **result, **_change(changes)})

    def _confirm(self, handler: Any, _request: RouteRequest) -> None:
        """Take a draft meal of a meal plan over as eaten (#4932).

        Request: JSON body `{"id": string}`, the draft's entry id.

        Response: 200 `{"ok": true, "entry", "change"}`; the entry now counts
        everywhere at the time of the tap, with `remote_intervals` when its day's
        totals go to Intervals.icu; `change` is the undo reference.

        Errors: 400 "Ungültige Eintrags-ID."; 404 "Ernährungseintrag nicht
        gefunden."; 409 `not_a_draft` "Die Mahlzeit ist schon erfasst."; 409
        `draft_in_future` "Ein Entwurf eines späteren Tages kann noch nicht gegessen
        sein."
        """
        payload = _read_object(handler)
        with change_history.collect_changes() as changes:
            entry = self._diary_service().confirm_draft(str(payload.get("id") or ""))
        handler.send_json(200, {"ok": True, "entry": entry, **_change(changes)})

    def _refresh(self, handler: Any, _request: RouteRequest) -> None:
        """Run a targeted nutrition refresh.

        Request: JSON body `{"area": string, "date": "YYYY-MM-DD", "days": integer}` and
        no other key. `area` is `diary`, `week`, `body` or `products`. `date` is
        optional: today for `diary` and `body`, yesterday for `week`; for `week` and
        `body` it must not lie in the future. `days` is `28`, `91`, `182` or `365` for `week`
        (default `28`) and `14` or `84` for `body` (default `84`), and ends at `date`. `diary` refreshes the Garmin energy
        expenditure of that day, `week` the Garmin daily totals, `body` the Garmin
        weight; `products` only reads the local products and ignores `date` and `days`.

        Response: 200 `{"ok": true, "area", ...}`. `diary`: `status`, `meal_status`
        (`local`), `summary` (the day as in `GET /api/nutrition/day`) and
        `expenditure_refresh`. `products`: `status` `local` and `products` (active own
        products). `week` and `body`: the Garmin result, `status` (`ok` or `partial`),
        `source`, `data_source`, `start`, `end`, `records`, `synced_at`, or `status`
        `partial` with `reason` (`not_configured`, `not_supported`,
        `library_unavailable`, `provider_unavailable`) when Garmin cannot be read.

        Errors: 400 "Ungültiger Ernährungsbereich." for another `area`; 400 "Ungültiger
        Anfrageinhalt." for another key; 400 "Ungültiges Datumsformat '{value}'.
        Erwartet wird YYYY-MM-DD." for an invalid `date`; 400 "Der Zeitraum muss 28, 91, 182
        oder 365 Tage umfassen." (`week`) or "... 14 oder 84 Tage ..." (`body`); 400 "Das Datum darf nicht in der Zukunft liegen."; 503
        `provider_busy` "Garmin wird bereits aktualisiert."
        """
        payload = _read_object(handler)
        area = payload.get("area")
        if area not in {"diary", "week", "body", "products"}:
            raise AppError(400, "Ungültiger Ernährungsbereich.")
        if set(payload) - {"area", "date", "days"}:
            raise AppError(400, INVALID_BODY)

        if area == "diary":
            meal_date = validate_iso_date(
                payload.get("date") or self._local_now().date().isoformat()
            )
            expenditure = self._refresh_provider("daily_stats", meal_date, meal_date)
            summary = self._diary_service().sync_status.get_day_summary(meal_date)
            if expenditure.get("status") != "ok":
                summary["energy_expenditure"]["freshness"] = "partial"
            handler.send_json(
                200,
                {
                    "ok": True,
                    "area": area,
                    "status": expenditure.get("status", "partial"),
                    "meal_status": "local",
                    "summary": summary,
                    "expenditure_refresh": expenditure,
                },
            )
            return
        if area == "products":
            products = self._meal_library_service().product_catalog.list_products()
            handler.send_json(
                200,
                {"ok": True, "area": area, "status": "local", "products": products},
            )
            return

        days = payload.get("days", REFRESH_PERIODS[area][0])
        if type(days) is not int or days not in REFRESH_PERIODS[area]:
            raise AppError(400, REFRESH_PERIOD_ERRORS[area])
        default_end = self._local_now().date()
        if area == "week" and "date" not in payload:
            default_end -= timedelta(days=1)
        end = validate_iso_date(payload.get("date") or default_end.isoformat())
        end_date = date.fromisoformat(end)
        today = self._local_now().date()
        if end_date > today:
            raise AppError(400, "Das Datum darf nicht in der Zukunft liegen.")
        start = end_date - timedelta(days=days - 1)
        source = "daily_stats" if area == "week" else "weight"
        result = self._refresh_provider(source, start.isoformat(), end)
        handler.send_json(200, {"ok": True, "area": area, **result})

    def _refresh_provider(self, source: str, start: str, end: str) -> dict[str, Any]:
        if self._nutrition_refresh_service is None:
            return {"status": "partial", "reason": "not_configured"}
        try:
            return self._nutrition_refresh_service().refresh_nutrition(
                source,
                date.fromisoformat(start),
                date.fromisoformat(end),
            )
        except AppError as exc:
            if exc.reason not in {
                "not_configured",
                "not_supported",
                "library_unavailable",
            }:
                raise
            return {"status": "partial", "reason": exc.reason}

    def _save_product(self, handler: Any, _request: RouteRequest) -> None:
        """Save a confirmed product.

        Request: JSON body `{"confirmed": true, "product": {...}}`, or the product
        fields next to `confirmed`. Product fields: `name` (required, at most 200
        characters), `brand` (cut to 120), `barcode` (8, 12, 13 or 14 digits, else
        dropped), `basis_amount` (above 0 up to 10000) and `basis_unit` (`g`, `ml`,
        `portion`), both required, `kcal`, `carbs_g`, `protein_g`, `fat_g`, `sugar_g`,
        `fiber_g`, `salt_g`, `saturated_fat_g` (0 to 10000, empty is unknown), `caffeine_mg` (0 to 1000
        per basis, empty is unknown), `food_group` (an own product's food group: one of
        `vegetables`, `fruit`, `juice`, `legumes`, `nuts_seeds`, `plant_oil`,
        `plant_spread`, `butter`, `whole_grain`, `grain`, `potatoes`, `dairy`, `fish`,
        `meat`, `sausage`, `egg`; empty is automatic, #4993), `confidence` (clamped to 0
        to 1), `source` (`packaging_label` default, `manual`, `open_food_facts`,
        `yazio`, `bls`, `fddb_export`), `source_url` (cut to 500), `external_id` (cut to
        200), `id` (saves over that product) and `status` (`active` or `archived`).
        Saving a new product with a barcode fills its empty fields from the stored
        database foods of that barcode.

        Response: 200 `{"ok": true, "product", "change"}` with the stored product and
        the undo reference.

        Errors: 400 `confirmation_required` "Das Produkt muss ausdrücklich bestätigt
        werden."; 400 `invalid_food_extraction` "Ein Produktname ist erforderlich.",
        "Ungültiger Wert für {field}." (also an unknown `food_group`), "Ungültige Bezugsmenge.", "Bezugsmenge muss
        zwischen 0 und 10000 liegen." or "Bezugsmenge und Einheit sind erforderlich.";
        400 "Ungültige Produktquelle."; 409 `nutrition_product_barcode_conflict` "Diese
        EAN ist bereits einem lokalen Produkt zugeordnet."
        """
        payload = _read_object(handler)
        confirmed = payload.pop("confirmed", None)
        product = payload.pop("product", payload)
        if confirmed is not True:
            raise AppError(
                400,
                "Das Produkt muss ausdrücklich bestätigt werden.",
                reason="confirmation_required",
            )
        with change_history.collect_changes() as changes:
            saved = self._meal_library_service().product_catalog.save_product(product)
        handler.send_json(
            200, {"ok": True, "product": saved, **_change(changes, PRODUCT_ENTITY)}
        )

    def _lookup_product(self, handler: Any, _request: RouteRequest) -> None:
        """Look a product up by barcode, or search own products or the food databases.

        Request: JSON body `{"barcode": string}` (own product first, then the databases)
        or `{"query": string}` (alias `q`, at least 2 characters). A name query without
        `online` asks no provider and answers with the own products only. With `"online":
        true` it skips the own products and searches Open Food Facts, BLS and, when
        configured, Yazio for the term (#4951); the athlete asks for this with "Online
        suchen", never per keystroke. A `source` field is ignored: an online search always
        asks every source.

        Response: 200 `{"ok": true, "foods", "product", "local", "notice"}`; `product` is
        the first hit or `null`. The `source` key exists only on own-product answers
        (`local: true`, `source: "local"`) and barcode answers. An online answer has
        `local: false`, `failed_sources` (the sources `open_food_facts`, `bls`, `yazio`
        that failed; the others' hits stay), `failed_reasons` (their error reasons by
        source) and `hints`, the notices for the status line (partial BLS hits, Yazio
        login or version problem); each online hit has `group` when its food group is
        known (#4993).

        Errors: 400 "Suchbegriff muss mindestens 2 Zeichen enthalten." without a barcode
        and a query of fewer than 2 characters; 400 "Suchbegriff muss 2 bis 120 Zeichen
        enthalten." for a longer online query; 400 "online muss true oder false sein."
        for another `online` value.
        """
        payload = _read_object(handler)
        online = payload.get("online", False)
        if not isinstance(online, bool):
            raise AppError(400, "online muss true oder false sein.")
        handler.send_json(
            200,
            self._meal_library_service().product_catalog.lookup_product(
                payload, online_fallback=False, online=online
            ),
        )

    def _refresh_database_food(self, handler: Any, _request: RouteRequest) -> None:
        """Re-check one food database entry or own product online now; gaps fill.

        Request: JSON body `{"id": string}`, an own product id or a stored database food
        id (`off:...` or `yazio:...`). Only empty fields are filled; known values stay.
        An own product without EAN fills from the BLS food its name names (#5099).

        Response: 200 for an own product: `{"ok": true, "product", "notice", "change"}`
        (`change` only when fields were filled); for a database food: `{"ok": true,
        "food"}` with `missing_fields` and a `notice` when a source was skipped. Both
        carry `saturated_filled`, the past meals given its saturated fat, and
        `saturated_change`, that fill's undo reference or null (#5093).

        Errors: 409 `nutrition_product_archived` "Archivierte Produkte werden nicht
        aktualisiert."; 400 `nutrition_product_barcode_missing` "Keine EAN und kein
        eindeutiger BLS-Name. EAN unter Bearbeiten eintragen."; 404
        `food_not_found` "Datenbankeintrag nicht gefunden."; 409 `not_configured` "Yazio
        ist nicht eingerichtet." for a Yazio food without credentials; 502
        `food_database_unavailable` "Der Datenbankeintrag konnte nicht aktualisiert
        werden."
        """
        payload = _read_object(handler)
        product_id = str(payload.get("id") or "")
        with change_history.collect_changes() as changes:
            result = self._meal_library_service().refresh_database_food(product_id)
        if self._product_reprice is not None:
            # Its saturated fat into the past meals, with its own undo (#5093).
            fill = self._product_reprice().fill_saturated_fat(product_id)
            result |= {
                "saturated_filled": len(fill["saturated_entries"]),
                "saturated_change": fill["saturated_change"],
            }
        # The drift of #4923 belongs to the refresh-all run, not to this route.
        result = {key: value for key, value in result.items() if key != "drift"}
        handler.send_json(200, {**result, **_change(changes, PRODUCT_ENTITY)})

    def _forget_database_food(self, handler: Any, _request: RouteRequest) -> None:
        """Forget a food database entry.

        Request: JSON body `{"id": string, "confirmed": true}`.

        Response: 200 `{"ok": true, "id", "status": "removed"}`.

        Errors: 400 `confirmation_required` "Das Entfernen muss ausdrücklich bestätigt
        werden."; 404 `food_not_found` "Datenbankeintrag nicht gefunden."
        """
        payload = _read_object(handler)
        if payload.get("confirmed") is not True:
            raise AppError(
                400,
                "Das Entfernen muss ausdrücklich bestätigt werden.",
                reason="confirmation_required",
            )
        handler.send_json(
            200,
            self._meal_library_service().forget_database_food(
                str(payload.get("id") or "")
            ),
        )

    def _favorite_product(self, handler: Any, _request: RouteRequest) -> None:
        """Mark or unmark a product as favorite.

        Request: JSON body `{"id": string, "favorite": boolean}`; `id` may also be
        the id of a database food a search returned (`bls:...`, `off:...`,
        `yazio:...`) that is not stored yet: it is stored first, then marked.

        Response: 200 `{"ok": true, "product"}` with the updated product.

        Errors: 400 "favorite muss true oder false sein."; 404
        `nutrition_product_not_found` "Produkt nicht gefunden."; 404
        `food_not_found` "Lebensmittel nicht gefunden." for an unknown database id.
        """
        payload = _read_object(handler)
        product = self._meal_library_service().product_catalog.set_favorite(
            str(payload.get("id") or ""),
            payload.get("favorite"),
            keep_search_hit=True,
        )
        handler.send_json(200, {"ok": True, "product": product})

    def _not_suggest_product(self, handler: Any, _request: RouteRequest) -> None:
        """Set or clear "nicht vorschlagen" of a product or stored database food:
        meal plans never propose it (#4993).

        Request: JSON body `{"id": string, "not_suggest": boolean}`.

        Response: 200 `{"ok": true, "product", "change"}`; `product.not_suggest` is
        true while set and absent otherwise; `change` is the undo reference
        and absent when nothing changed.

        Errors: 400 "not_suggest muss true oder false sein."; 404
        `nutrition_product_not_found` "Produkt nicht gefunden."
        """
        payload = _read_object(handler)
        with change_history.collect_changes() as changes:
            product = self._meal_library_service().product_catalog.set_not_suggest(
                str(payload.get("id") or ""), payload.get("not_suggest")
            )
        handler.send_json(
            200,
            {
                "ok": True,
                "product": product,
                **(
                    _change(changes, PRODUCT_ENTITY)
                    or _change(changes, FOOD_ENTITY_TYPE)
                ),
            },
        )

    def _archive_product(self, handler: Any, _request: RouteRequest) -> None:
        """Archive a product.

        Request: JSON body `{"id": string, "confirmed": true}`.

        Response: 200 `{"ok": true, "product", "change"}` with the archived product and
        the undo reference.

        Errors: 400 `confirmation_required` "Das Archivieren muss ausdrücklich bestätigt
        werden."; 404 `nutrition_product_not_found` "Produkt nicht gefunden."
        """
        payload = _read_object(handler)
        if payload.get("confirmed") is not True:
            raise AppError(
                400,
                "Das Archivieren muss ausdrücklich bestätigt werden.",
                reason="confirmation_required",
            )
        with change_history.collect_changes() as changes:
            archived = self._meal_library_service().product_catalog.archive_product(
                str(payload.get("id") or "")
            )
        handler.send_json(
            200, {"ok": True, "product": archived, **_change(changes, PRODUCT_ENTITY)}
        )


class NutritionPutRoutes:
    """Handle authenticated product updates.

    Diary entries change only through the Coach correction or the component edit
    (``POST /api/nutrition/entry/components``, #3948), which enforce the field
    whitelist, the nutrient recalculation and the undo reference; the old
    ``PUT /api/nutrition/entry`` skipped all three (#2137, F-018).
    """

    def __init__(
        self,
        meal_library_service: Callable[[], NutritionMealLibraryService],
        day_marks: Callable[[], DiaryDayMarkService] | None = None,
        shopping: Callable[[], ShoppingListService] | None = None,
    ) -> None:
        self._meal_library_service = meal_library_service
        self._day_marks = day_marks
        self._shopping = shopping

    def routes(self) -> list[Route]:
        routes = [
            Route(
                "PUT",
                NUTRITION_PRODUCTS_PATH,
                Access.SESSION_CSRF,
                self._update_product,
            )
        ]
        if self._day_marks is not None:
            routes.append(
                Route("PUT", DAY_MARK_PATH, Access.SESSION_CSRF, self._set_day_mark)
            )
        if self._shopping is not None:
            routes.append(
                Route(
                    "PUT",
                    f"{SHOPPING_PATH}/check",
                    Access.SESSION_CSRF,
                    self._check_shopping,
                    replayable=True,
                )
            )
        return routes

    def _check_shopping(self, handler: Any, _request: RouteRequest) -> None:
        """Mark a row of the shopping list bought or open (#4933, #5002).

        Request: JSON body `{"key": string, "checked": boolean, "until"?: day}`;
        `key` is a row's `key` of `GET /api/nutrition/shopping`, `until` the day
        the list was read to (default today + 7). Checking stores the row's
        total as the amount bought; unchecking clears it. The mark goes with the
        row. The same call again changes nothing.

        Response: 200 the list as `GET /api/nutrition/shopping` with that `until`.

        Errors: 400 `invalid_shopping` "key und checked sind erforderlich."; 400
        `invalid_shopping_range` for an `until` outside today to today + 7; 404
        `unknown_shopping_item` "Der Posten steht nicht mehr auf der Liste.".
        """
        payload = _read_object(handler)
        if self._shopping is not None:
            handler.send_json(
                200,
                self._shopping().check(
                    payload.get("key"), payload.get("checked"), payload.get("until")
                ),
            )

    def _set_day_mark(self, handler: Any, _request: RouteRequest) -> None:
        """Set or clear the athlete's mark of a diary day for the energy model (#4922).

        Request: JSON body `{"date": "JJJJ-MM-TT", "mark": "complete" | "exclude" |
        null}`. `complete` makes the day count with at least one entry, whatever
        its entries and intake; `exclude` keeps it out of every figure built on
        complete days, its weigh-in stays; `null` clears the mark, so the
        completeness rule decides again. Only today and past days. The same mark the
        MCP tool `set_diary_day_mark` stores.

        Response: 200 `{"ok": true, "date", "mark", "change"}` with the mark after
        the call and the undo reference; `change` is `null` when nothing changed.

        Errors: 400 `invalid_day_mark` for an unknown field or mark, a bad date or a
        day after today; 400 `day_mark_without_entries` for `complete` on a day
        without entries.
        """
        if self._day_marks is None:
            return
        payload = _read_object(handler)
        with change_history.collect_changes() as changes:
            saved = self._day_marks().save(payload)
        handler.send_json(
            200,
            {
                "ok": True,
                "date": saved["date"],
                "mark": saved["mark"],
                "change": _change(changes, "diary_day_mark").get("change"),
            },
        )

    def _update_product(self, handler: Any, _request: RouteRequest) -> None:
        """Update a confirmed saved product.

        Request: JSON body `{"id": string, "confirmed": true, ...}` with the fields to
        change, as for the product save; they are merged into the stored product. For a
        stored database food only the nutrient values (`kcal`, `carbs_g`, `protein_g`,
        `fat_g`, `sugar_g`, `fiber_g`, `salt_g`, `saturated_fat_g`) and the sizes (`portion_amount`,
        `portion_unit`, `package_amount`, `package_unit`) can change; a changed size is
        the athlete's own and wins over the database's.

        Response: 200 `{"ok": true, "product", "change"}` with the updated product and
        the undo reference.

        Errors: 400 `confirmation_required` "Das Produkt muss ausdrücklich bestätigt
        werden."; 400 "id ist erforderlich zum Aktualisieren."; 404
        `nutrition_product_not_found` "Produkt nicht gefunden."; 404 `food_not_found`
        "Datenbankeintrag nicht gefunden."; 400 `food_database_field_fixed` "Bei einem
        Datenbankeintrag sind nur Nährwerte, Portion und Packung änderbar."; the validation errors of the
        product save.
        """
        payload = _read_object(handler)
        if payload.pop("confirmed", None) is not True:
            raise AppError(
                400,
                "Das Produkt muss ausdrücklich bestätigt werden.",
                reason="confirmation_required",
            )
        product_id = str(payload.get("id") or "").strip()
        if not product_id:
            raise AppError(400, "id ist erforderlich zum Aktualisieren.")
        with change_history.collect_changes() as changes:
            updated = self._meal_library_service().product_catalog.update_product(
                product_id, payload
            )
        handler.send_json(
            200,
            {
                "ok": True,
                "product": updated,
                **(
                    _change(changes, PRODUCT_ENTITY)
                    or _change(changes, FOOD_ENTITY_TYPE)
                ),
            },
        )


def _change(
    changes: list[dict[str, str]], entity_type: str = "nutrition_entry"
) -> dict[str, Any]:
    """The undo reference of the last change of one entity type, as ``{"change": ...}``."""
    matching = [item for item in changes if item["entity_type"] == entity_type]
    return {"change": matching[-1]} if matching else {}


def _read_object(handler: Any) -> dict[str, Any]:
    payload = handler.read_json()
    if not isinstance(payload, dict):
        raise AppError(400, INVALID_BODY)
    return payload
