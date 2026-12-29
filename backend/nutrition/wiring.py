"""Build the local nutrition services."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import partial
from typing import Any, Protocol

from backend import change_history
from backend.app.context import AppContext
from backend.athlete.body_records import (
    RESTING_LOOKBACK_DAYS,
    current_weight,
    device_body_fats,
    latest_value,
    read_current_body,
    skinfold_body_fats,
    weighin_counts,
    weighin_sources,
    weighins,
)
from backend.athlete.profile import (
    meal_drafts_on,
    profile_body_fat_history,
    profile_weight_history,
)
from backend.canonical.vocabulary import GARMIN_ID, MetricKind
from backend.db import diary_day_mark_store, garmin_activity_store, race_plan_store
from backend.db.key_value import KeyValueService
from backend.db.manager import kept_until_change
from backend.db.repositories import (
    NutritionProductRepository,
    NutritionRepository,
    NutritionTemplateRepository,
)
from backend.errors import AppError
from backend.nutrition import training_calendar as calendar_rules
from backend.nutrition.catalog import ProductCatalogService
from backend.nutrition.diary import ENTITY_TYPE, NutritionDiaryService
from backend.nutrition.diary_day_marks import DiaryDayMarkService
from backend.nutrition.energy_balance import EnergyInputs, day_status, history_start
from backend.nutrition.energy_inputs import (
    EnergySources,
    energy_basis,
    garmin_day_steps,
    own_resting,
    recent_fat_pct,
)
from backend.nutrition.energy_view import (
    FIT_PERIODS,
    LONG_PERIODS,
    OwnHistory,
    own_history,
    read_energy_goal_check,
    read_energy_view,
    read_fit_inputs,
    selected_day,
)
from backend.nutrition.energy_view import own_day_totals as own_totals
from backend.nutrition.food_database import FoodDatabaseService
from backend.nutrition.food_mirror import FoodDatabaseMirror
from backend.nutrition.frequent_meals import FrequentMealsService
from backend.nutrition.macro_ranges import macro_ranges
from backend.nutrition.meal_library import NutritionMealLibraryService
from backend.nutrition.meal_plan import (
    PLAN_TARGETS_KEY,
    MealPlanService,
    PlanReads,
    snapshots_with,
)
from backend.nutrition.pot_cooks import PotCookService, read_pot_remainders
from backend.nutrition.product_cleanup import ProductCleanupService
from backend.nutrition.product_refresh import ProductRefreshRunner
from backend.nutrition.product_reprice import ProductRepriceService
from backend.nutrition.race_plan import (
    LOADING_REACH,
    RaceFuellingPlanService,
    loading_water_days,
    read_race_week,
)
from backend.nutrition.session_tolerance import (
    SessionToleranceService,
    read_proven_meals,
    read_session_fuelling,
)
from backend.nutrition.shopping_list import KV_KEY as SHOPPING_KEY
from backend.nutrition.shopping_list import ShoppingListService
from backend.nutrition.training_calendar import IntervalsCalendar
from backend.nutrition.week_templates import KV_KEY as WEEK_TEMPLATES_KEY
from backend.nutrition.week_templates import WeekTemplateService
from backend.nutrition.weekly_review import availability_weeks
from backend.performance.daily_health import read_daily_health_by_date
from backend.providers.open_food_facts import OpenFoodFactsClient
from backend.providers.yazio import YazioClient
from backend.runtime import clock as runtime_clock
from backend.sync.intervals_nutrition_push import IntervalsNutritionPush
from backend.sync.state import last_sync_key


class EnergyView(Protocol):
    """The diary day's expenditure read: a day (`None`: yesterday) and the long period."""

    def __call__(
        self, day_text: str | None = None, period: str | None = None
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class ActivityFeed:
    """The completed sessions the energy model prices (M11), per local day range:
    the Garmin activity list's thin feed (``garmin_activities``, #4866)."""

    sessions: Callable[[Any, date, date], Sequence[Mapping[str, Any]]] = field(
        default=garmin_activity_store.read_sessions
    )


@dataclass(frozen=True)
class PlannedCalendar:
    """The planned sessions and races the energy model and macro ranges read.

    Built over the read-only Intervals.icu calendar (``training_calendar``);
    empty by default. The shapes are EnergySources': ``planned`` a day's
    ``{"sport", "duration_s"}``, ``key_units`` the key sessions of a range,
    ``competition_days`` the race days, ``next_race`` the next A race's day and
    name; ``training_day`` is a day's ``{"date", "duration_s", "hard"}`` entries
    for the macro ranges (``macro_ranges``).
    """

    planned: Callable[[Any, date], Sequence[Mapping[str, Any]]] = field(
        default=lambda _db, _day: ()
    )
    key_units: Callable[[Any, date, date], Sequence[Mapping[str, Any]]] = field(
        default=lambda _db, _start, _end: ()
    )
    competition_days: Callable[[Any, date, date], Collection[date]] = field(
        default=lambda _db, _start, _end: ()
    )
    next_race: Callable[[Any, date], tuple[date, str] | None] = field(
        default=lambda _db, _day: None
    )
    # The A race days of a range, for the loading water (#4913).
    a_race_days: Callable[[date, date], Collection[date]] = field(
        default=lambda _start, _end: ()
    )
    training_day: Callable[[date], Sequence[Mapping[str, Any]]] = field(
        default=lambda _day: ()
    )
    # A day's planned workouts as the window keeps them, start and name too (#4932).
    workouts: Callable[[date], Sequence[Mapping[str, Any]]] = field(
        default=lambda _day: ()
    )


def intervals_configured(ctx: AppContext) -> bool:
    config = ctx.config()
    return bool(config.intervals_api_key and config.intervals_athlete_id)


def intervals_calendar(ctx: AppContext) -> IntervalsCalendar:
    """The cached read-only Intervals.icu calendar of the configured athlete."""

    def configured() -> bool:
        return intervals_configured(ctx)

    def fetch(oldest: str, newest: str) -> object:
        client = ctx.provider_transport.intervals_client()
        return client.list_events_window(
            oldest=oldest, newest=newest, category=None, collection="events"
        )

    return IntervalsCalendar(
        configured=configured,
        fetch=fetch,
        key_values=KeyValueService(ctx.database, ctx.key_values),
        today=lambda: ctx.clock.now().date(),
        maintenance=lambda: ctx.maintenance,
        garmin_synced_at=lambda: KeyValueService(ctx.database, ctx.key_values).get(
            last_sync_key(GARMIN_ID)
        ),
    )


def intervals_planned_calendar(
    ctx: AppContext, intervals: IntervalsCalendar, feed: ActivityFeed
) -> PlannedCalendar:
    """The energy model's plan inputs over the kept Intervals.icu window; a
    day's training for the macro ranges also reads its completed activities."""

    def training_day(day: date) -> list[dict[str, Any]]:
        with ctx.database().reader() as db:
            sessions = feed.sessions(db, day, day)
        return calendar_rules.training_day(intervals.window(), sessions, day)

    return PlannedCalendar(
        planned=lambda _db, day: calendar_rules.planned(intervals.window(), day),
        key_units=lambda _db, s, e: calendar_rules.key_units(intervals.window(), s, e),
        competition_days=lambda _db, s, e: calendar_rules.competition_days(
            intervals.window(), s, e
        ),
        next_race=lambda _db, day: calendar_rules.next_race(intervals.window(), day),
        a_race_days=lambda s, e: calendar_rules.a_race_days(intervals.window(), s, e),
        training_day=training_day,
        workouts=lambda day: calendar_rules.day_workouts(intervals.window(), day),
    )


@dataclass(frozen=True)
class NutritionServices:
    secret_values: Callable[[], tuple[str, ...]]
    food_mirror: Callable[[], FoodDatabaseMirror]
    meal_library_service: Callable[[], NutritionMealLibraryService]
    product_catalog_service: Callable[[], ProductCatalogService]
    # Removes products not used for a chosen number of days, as one run (#3444).
    product_cleanup: Callable[[], ProductCleanupService]
    # Corrects the past meals of a product with its current values, as one run (#4926).
    product_reprice: Callable[[], ProductRepriceService]
    diary_service: Callable[[], NutritionDiaryService]
    # Sends a diary day's totals to the Intervals.icu wellness record (#4867).
    intervals_push: Callable[[], IntervalsNutritionPush]
    # Counts of the adaptive expenditure basis for the diagnostics (#3100).
    energy_basis: Callable[[Any], dict[str, Any]]
    # Garmin day steps of the last week and today's state, counts only (#4457).
    garmin_day_steps: Callable[[Any], dict[str, Any]]
    # Resting and daily expenditure per source and their fit (#3099).
    energy_view: EnergyView
    # Each calendar week's energy availability of the last n closed days (#4914).
    availability_weeks: Callable[[int], dict[str, dict[str, Any] | None]]
    # The weight (kg) and the training calendar of an ISO day, for the macro ranges.
    macro_context: Callable[[str], tuple[Any, Any]]
    # One run re-checking every product (#3299); stopped at shutdown.
    product_refresh: ProductRefreshRunner
    # The athlete's frequent meals and their one-tap relog (#4915).
    frequent_meals: Callable[[], FrequentMealsService]
    # The long sessions of the last weeks with their fuelling (#4912).
    session_fuelling: Callable[[], dict[str, Any]]
    # The meals before long sessions marked good, for the meal plan (#5001).
    proven_meals: Callable[[], dict[str, Any]]
    # The days of loading water around a race, no tissue (#4913).
    water_days: Callable[[Any, date, date], Collection[date]]
    # Meal plan facts for today to today + 7 (#4932, #4994).
    meal_plan: Callable[[], MealPlanService]
    # The shopping list of those days' draft meals and its check marks (#4933).
    shopping_list: Callable[[], ShoppingListService]
    # The week templates: the last 7 eaten days as a skeleton to plan as drafts (#5004).
    week_templates: Callable[[], WeekTemplateService]
    # The race fuelling plans and the race week read (#4913).
    race_plan: Callable[[], RaceFuellingPlanService]
    race_week: Callable[[], dict[str, Any]]
    # The gut tolerance of fuelled sessions (#4925).
    session_tolerance: Callable[[], SessionToleranceService]
    # The athlete's marks of diary days for the energy model (#4922).
    day_marks: Callable[[], DiaryDayMarkService]
    # The cook of a saved pot, and the pots with something left; one pot by id (#5000).
    pot_cook: Callable[[], PotCookService]
    pot_remainders: Callable[[str | None], dict[str, Any]]


# A read of energy inputs ending on the date it names.
type InputsRead = Callable[[], tuple[date, EnergyInputs | None]]


def _once_per_day(read: Callable[[date], Any]) -> Callable[[date], Any]:
    """``read`` with each day's answer kept for the life of the returned
    function, e.g. one copy of many drafts (#5004)."""
    known: dict[date, Any] = {}

    def once(day: date) -> Any:
        if day not in known:
            known[day] = read(day)
        return known[day]

    return once


def _history_inputs(
    read: Callable[[], tuple[date, OwnHistory]],
) -> tuple[date, EnergyInputs | None]:
    """The inputs of a 12-week history read."""
    end, (inputs, _, _) = read()
    return end, inputs


def _current_inputs(
    kept: InputsRead, fresh: InputsRead, end: date
) -> EnergyInputs | None:
    """The kept inputs while they end on ``end``, else a fresh read."""
    kept_end, inputs = kept()
    return inputs if kept_end == end else fresh()[1]


def _water_days(
    calendar: PlannedCalendar,
) -> Callable[[Any, date, date], Collection[date]]:
    """The days of loading water around a race, no tissue (athlete F10, #4913):
    the stored plans' race days and the calendar's A races."""

    def days(db: Any, start: date, end: date) -> Collection[date]:
        first, last = start - LOADING_REACH, end + LOADING_REACH
        races = {
            *race_plan_store.race_days(db, first, last),
            *calendar.a_race_days(first, last),
        }
        return loading_water_days(races, start, end)

    return days


def _race_days(
    ctx: AppContext, calendar: PlannedCalendar, start: date, end: date
) -> Collection[date]:
    """The race days of ``start`` to ``end`` for the meal plan (#4998)."""
    with ctx.database().reader() as db:
        return calendar.competition_days(db, start, end)


def _current_weight_kg(ctx: AppContext, calendar: PlannedCalendar) -> float | None:
    """Körper's current weight (#3640): the weigh-in line's, the profile is no
    fallback; the line leaves out the loading water (#4913)."""
    skinfolds = ctx.athlete.skinfolds()
    with ctx.database().read_snapshot() as db:
        body = read_current_body(
            ctx.canonical_read,
            db,
            ctx.clock.now().date(),
            skinfolds.measurements_on,
            _water_days(calendar),
        )
    return None if body.weight_kg is None else round(body.weight_kg, 1)


def _macro_context(
    ctx: AppContext, planned_calendar: PlannedCalendar, day: str
) -> tuple[Any, Any]:
    """Weight and the training calendar of ``day`` (an ISO date)."""
    try:
        weight = _current_weight_kg(ctx, planned_calendar)
    except AppError, OSError, RuntimeError, ValueError:
        logging.getLogger("intervals_coach").warning("Nutrition body data unavailable")
        weight = None
    try:
        calendar = list(planned_calendar.training_day(date.fromisoformat(day)))
    except AppError, OSError, RuntimeError, ValueError:
        logging.getLogger("intervals_coach").warning(
            "Nutrition training data unavailable"
        )
        calendar = None
    return weight, calendar


def _read_energy_day(
    ctx: AppContext,
    sources: EnergySources,
    planned_calendar: PlannedCalendar,
    end: date,
    day: date | None,
    today: date,
    periods: Callable[[], EnergyInputs | None] | None = None,
    fit_days: int | None = None,
) -> dict[str, Any]:
    """The energy view of the diary ``day``. Today's carries ``tomorrow`` (#4591):
    the next day's expected total and its carbohydrate range. Asked for that day
    itself, only that part answers, from today's read."""
    with ctx.database().reader() as db:
        shown = None if day is None else min(day, today)
        view = read_energy_view(db, sources, end, shown, periods, fit_days, today)
    expected = view.pop("tomorrow_expected_total_kcal", None)
    if not view.get("day_partial"):
        return view
    ahead = today + timedelta(days=1)
    iso = ahead.isoformat()
    weight, calendar = _macro_context(ctx, planned_calendar, iso)
    carbs = macro_ranges(weight, calendar, iso, None).get("carbs_g")
    tomorrow = {
        "day": iso,
        "expected_total_kcal": expected,
        "carbs_g": None if carbs is None else [round(grams) for grams in carbs],
    }
    if day == ahead:
        return {"day_partial": True, **tomorrow}
    return {**view, "tomorrow": tomorrow}


def _draft_rows(
    ctx: AppContext, utc_now: Callable[[], str], start: date, end: date
) -> list[dict[str, Any]]:
    """The drafts of the days for the plan and the shopping list; none while
    "Mahlzeitenvorschläge" is off (#5085): they are kept, but count nowhere."""
    if not meal_drafts_on(ctx.athlete_profile.get()):
        return []
    with ctx.database().reader() as db:
        return NutritionRepository(utc_now).list_by_range(
            db, start.isoformat(), end.isoformat(), planned=True
        )


def _draft_history(ctx: AppContext, since: str) -> list[dict[str, Any]]:
    """The drafts' change history behind plan versus actual (#5006); none while
    "Mahlzeitenvorschläge" is off, so hidden drafts count there neither (#5085)."""
    if not meal_drafts_on(ctx.athlete_profile.get()):
        return []
    with ctx.database().reader() as db:
        return change_history.entity_changes(db, ENTITY_TYPE, since)


def build_nutrition(
    ctx: AppContext,
    *,
    activity_feed: ActivityFeed | None = None,
    planned_calendar: PlannedCalendar | None = None,
) -> NutritionServices:
    """One food database and mirror for the process; the rest fresh per call.

    ``activity_feed`` and ``planned_calendar`` are the energy model's session
    and plan inputs (#4866): by default the Garmin activity list's thin feed
    and the read-only Intervals.icu calendar.
    """
    feed = activity_feed or ActivityFeed()
    calendar = planned_calendar or intervals_planned_calendar(
        ctx, intervals_calendar(ctx), feed
    )
    utc_now = runtime_clock.utc_now
    mirror = FoodDatabaseMirror(ctx.database, utc_now)

    def drafts_on() -> bool:
        return meal_drafts_on(ctx.athlete_profile.get())

    off = OpenFoodFactsClient(opener=ctx.observed_opener("open_food_facts"))
    food_database = FoodDatabaseService(
        off=off,
        mirror=mirror,
        yazio=YazioClient(
            ctx.config,
            # The profile sex Yazio searches send; empty sends none (#1774).
            athlete_sex=lambda: ctx.athlete_profile.get().get("sex", ""),
            opener=ctx.observed_opener("yazio"),
        ),
    )
    products = NutritionProductRepository()
    templates = NutritionTemplateRepository()

    def meal_library_service() -> NutritionMealLibraryService:
        return NutritionMealLibraryService(
            database_manager=ctx.database(),
            utc_now=utc_now,
            local_now=ctx.clock.now,
            food_database=food_database,
            product_repository=products,
            template_repository=templates,
            # The runner below holds the last run's Open Food Facts drift (#4923).
            off_drift=lambda: product_refresh.drift(),
        )

    # One for the process: it remembers the days Intervals.icu rejected (#5175).
    nutrition_push = IntervalsNutritionPush(
        lambda: ctx.database(),
        lambda: ctx.provider_transport.intervals_client(),
        lambda: intervals_configured(ctx),
        lambda: ctx.clock.now(),
        athlete_id=lambda: str(ctx.config().intervals_athlete_id),
    )

    def intervals_push() -> IntervalsNutritionPush:
        return nutrition_push

    def diary_service() -> NutritionDiaryService:
        return NutritionDiaryService(
            database_manager=ctx.database(),
            nutrition_repository=NutritionRepository(utc_now),
            utc_now=utc_now,
            local_now=ctx.clock.now,
            meal_library=meal_library_service(),
            observation_reader=lambda: ctx.canonical_read,
            own_day_totals=own_day_totals,
            on_change=intervals_push().changed,
            day_statuses=day_statuses,
            on_draft=keep_plan_target,
            drafts_on=drafts_on,
        )

    def keep_plan_target(
        db: Any,
        draft: Mapping[str, Any],
        day_target: Callable[[date], Any] = lambda day: meal_plan().day_target(day),
    ) -> None:
        # Inside the draft's transaction: a refused save keeps nothing (#4994).
        day = date.fromisoformat(str(draft["meal_date"]))
        kept = snapshots_with(
            ctx.key_values.get(db, PLAN_TARGETS_KEY),
            str(draft["id"]),
            day,
            day_target(day),
            ctx.clock.now().date(),
        )
        ctx.key_values.set(db, PLAN_TARGETS_KEY, kept)

    def frequent_meals() -> FrequentMealsService:
        # One copy or template apply reads each day's target once (Fable, #5004).
        return FrequentMealsService(
            ctx.database(),
            NutritionRepository(utc_now),
            ctx.clock.now,
            intervals_push().changed,
            on_draft=partial(
                keep_plan_target,
                day_target=_once_per_day(lambda day: meal_plan().day_target(day)),
            ),
            drafts_on=drafts_on,
        )

    def yesterdays_history() -> tuple[date, OwnHistory]:
        end = ctx.clock.now().date() - timedelta(days=1)
        with ctx.database().reader() as db:
            return end, own_history(db, energy_sources(), end)

    # The 12-week history: kept until a commit changes rows, so Verlauf's next
    # read costs nothing (#3630).
    kept_history = kept_until_change(ctx.database, yesterdays_history)

    def own_day_totals(days: list[date]) -> dict[date, float | None]:
        # The period balance's expenditure: each day's own day total, from the
        # windows ending yesterday as the energy view's (#3600).
        # A day before the 12 windows has no own total (#3641), so 6 months
        # are served from the kept history too (Gitar, #3708).
        end = ctx.clock.now().date() - timedelta(days=1)
        kept_end, history = kept_history()
        if kept_end != end:  # a new day before the next commit
            kept_end, history = yesterdays_history()
        inputs, windows, health = history
        first = history_start(end)
        totals = own_totals(inputs, windows, health, [d for d in days if d >= first])
        return {day: totals.get(day) for day in days}

    def energy_sources() -> EnergySources:
        """The stores the adaptive expenditure reads (#3100).

        The resting reference is Katch-McArdle from the skinfold lean mass
        (#3099), else from the latest measured body fat; only without either
        does the reader fall back to Garmin's resting value, labelled. Sessions
        are the Garmin activity list's summaries (#4866).
        """
        read = ctx.canonical_read
        diary = NutritionRepository(utc_now)
        skinfolds = ctx.athlete.skinfolds()

        def saved(
            history: Callable[[Any, date], dict[date, float]],
            db: Any,
            start: date,
            end: date,
        ) -> dict[date, float]:
            # The profile's dated values of the days start to end (#3557).
            return {d: v for d, v in history(db, start).items() if d <= end}

        def resting(db: Any, day: date) -> tuple[float, str] | None:
            since = day - timedelta(days=RESTING_LOOKBACK_DAYS)
            weights = read.observations(db, MetricKind.WEIGHT, start=since, end=day)
            measured = read.observations(db, MetricKind.BODY_FAT, start=since, end=day)
            # The profile's body fat values are skinfolds too (#3557).
            return own_resting(
                current_weight(
                    weights, saved(profile_weight_history, db, since, day), day
                ),
                recent_fat_pct(
                    skinfolds.skinfold_on(db, day),
                    day,
                    saved(profile_body_fat_history, db, since, day),
                ),
                latest_value(measured),
            )

        def body_fat(db: Any, start: date, end: date) -> dict[date, float]:
            """Every skinfold body fat of the lookback (#3617 item 2), over the
            profile's dated skinfold values of the same days (#3557)."""
            since = start - timedelta(days=RESTING_LOOKBACK_DAYS)
            found = saved(profile_body_fat_history, db, since, end)
            found.update(skinfold_body_fats(skinfolds.measurements_on(db, end), since))
            return found

        return EnergySources(
            diary=lambda db, s, e: diary.list_by_range(
                db, s.isoformat(), e.isoformat()
            ),
            daily_health=lambda db, s, e: read_daily_health_by_date(
                read, db, start=s, end=e
            ),
            # App weigh-ins first, Garmin's copies only for other days (#3557).
            weights=lambda db, s, e: weighins(
                read.observations(db, MetricKind.WEIGHT, start=s, end=e),
                saved(profile_weight_history, db, s, e),
            ),
            sessions=lambda db, s, e: list(feed.sessions(db, s, e)),
            resting=resting,
            body_fat=body_fat,
            skinfolds=lambda db, day: skinfolds.measurements_on(db, day),
            # The profile's values are skinfolds (``body_fat``); Garmin's copies
            # fill only the other days (athlete decision, #3557).
            device_body_fat=lambda db, s, e: device_body_fats(
                read.observations(db, MetricKind.BODY_FAT, start=s, end=e),
                saved(profile_body_fat_history, db, s, e),
            ),
            profile=ctx.athlete_profile.get,
            weighin_counts=lambda db, s, e: weighin_counts(
                read.observations(db, MetricKind.WEIGHT, start=s, end=e),
                saved(profile_weight_history, db, s, e),
            ),
            weighin_sources=lambda db, s, e: weighin_sources(
                read.observations(db, MetricKind.WEIGHT, start=s, end=e),
                saved(profile_weight_history, db, s, e),
            ),
            planned=calendar.planned,
            key_units=calendar.key_units,
            competition_days=calendar.competition_days,
            next_race=calendar.next_race,
            water_days=_water_days(calendar),
            day_marks=diary_day_mark_store.in_range,
        )

    def yesterdays_periods(days: int) -> tuple[date, EnergyInputs | None]:
        end = ctx.clock.now().date() - timedelta(days=1)
        with ctx.database().reader() as db:
            return end, read_fit_inputs(db, energy_sources(), end, days)

    # Verlauf's 6 and 12 months cost as much as the rest of the read: each is
    # kept until a commit changes rows, as the 12-week history is (#3630,
    # #3704), and 6 Monate never pays for 12 (#3839).
    kept_periods = {
        key: kept_until_change(
            ctx.database, partial(yesterdays_periods, FIT_PERIODS[key])
        )
        for key in LONG_PERIODS
    }

    def energy_view(
        day_text: str | None = None, period: str | None = None
    ) -> dict[str, Any]:
        # The windows end yesterday: today's intake and Garmin totals are still
        # partial. The source rows show the chosen diary day (#3395), else yesterday.
        today = ctx.clock.now().date()
        day = selected_day(day_text, today)
        end = today - timedelta(days=1)

        # Only Verlauf's 6 and 12 Monate need the longer read, each its own (#3711).
        if period not in LONG_PERIODS:
            return _read_energy_day(ctx, energy_sources(), calendar, end, day, today)
        days = FIT_PERIODS[period]

        def periods() -> EnergyInputs | None:
            kept_end, inputs = kept_periods[period]()
            return inputs if kept_end == end else yesterdays_periods(days)[1]

        return _read_energy_day(
            ctx, energy_sources(), calendar, end, day, today, periods, days
        )

    # The inputs the energy view and Verlauf keep per period, and their fresh read.
    period_reads: dict[str, tuple[InputsRead, InputsRead]] = {
        **{
            key: (kept_periods[key], partial(yesterdays_periods, FIT_PERIODS[key]))
            for key in LONG_PERIODS
        },
        **dict.fromkeys(
            set(FIT_PERIODS) - LONG_PERIODS,
            (
                partial(_history_inputs, kept_history),
                partial(_history_inputs, yesterdays_history),
            ),
        ),
    }

    def day_statuses(days: list[date]) -> dict[date, dict[str, Any]]:
        # From the kept inputs of the shortest Verlauf period that holds the
        # days (#4922); a day outside them, such as today, is absent.
        end = ctx.clock.now().date() - timedelta(days=1)
        span = (end - min(days)).days + 1 if days else 0
        key = next((k for k, n in FIT_PERIODS.items() if n >= span), "365d")
        inputs = _current_inputs(*period_reads[key], end)
        if inputs is None:
            return {}
        return {
            day: day_status(inputs.days[day], inputs.rmr_kcal)
            for day in days
            if day in inputs.days
        }

    def weekly_availability(days: int) -> dict[str, dict[str, Any] | None]:
        # From the kept inputs: no read of its own unless a day has passed.
        end = ctx.clock.now().date() - timedelta(days=1)
        inputs = _current_inputs(*period_reads[f"{days}d"], end)
        if inputs is None:
            return {}
        return availability_weeks(inputs, end - timedelta(days=days - 1), end)

    def race_week() -> dict[str, Any]:
        with ctx.database().reader() as db:
            return read_race_week(
                db,
                energy_sources(),
                calendar.next_race,
                session_fuelling,
                lambda: meal_library_service().list_templates(),
                ctx.clock.now().date(),
            )

    def session_fuelling() -> dict[str, Any]:
        templates = meal_library_service().list_templates()
        with ctx.database().reader() as db:
            return read_session_fuelling(
                db, energy_sources(), ctx.clock.now().date(), templates
            )

    def proven_meals() -> dict[str, Any]:
        templates = meal_library_service().list_templates()
        with ctx.database().reader() as db:
            return read_proven_meals(
                db, energy_sources(), ctx.clock.now().date(), templates
            )

    def pot_remainders(template_id: str | None = None) -> dict[str, Any]:
        templates = meal_library_service().list_templates()
        with ctx.database().reader() as db:
            return read_pot_remainders(
                db,
                ctx.clock.now().date(),
                templates,
                NutritionRepository(utc_now),
                template_id,
                drafts_on(),
            )

    def plan_energy() -> dict[str, Any]:
        # Today's view with today to today + 7's expected totals (#4932).
        today = ctx.clock.now().date()
        with ctx.database().reader() as db:
            return read_energy_view(
                db,
                energy_sources(),
                today - timedelta(days=1),
                today,
                today=today,
                plan=True,
            )

    def shopping_list() -> ShoppingListService:
        state = KeyValueService(ctx.database, ctx.key_values)

        def saved(ids: Sequence[str]) -> dict[str, dict[str, Any]]:
            with ctx.database().reader() as db:
                found = {pid: products.get_any(db, pid) for pid in ids}
            return {pid: product for pid, product in found.items() if product}

        return ShoppingListService(
            lambda: ctx.clock.now().date(),
            partial(_draft_rows, ctx, utc_now),
            saved,
            lambda: state.get(SHOPPING_KEY),
            lambda value: state.set(SHOPPING_KEY, value),
            lambda: pot_remainders()["pots"],
        )

    def week_templates() -> WeekTemplateService:
        state = KeyValueService(ctx.database, ctx.key_values)
        return WeekTemplateService(
            ctx.database(),
            NutritionRepository(utc_now),
            frequent_meals(),
            ctx.clock.now,
            lambda: state.get(WEEK_TEMPLATES_KEY),
            lambda value: state.set(WEEK_TEMPLATES_KEY, value),
        )

    def meal_plan() -> MealPlanService:
        def entries(
            start: date, end: date, planned: bool = False
        ) -> list[dict[str, Any]]:
            with ctx.database().reader() as db:
                return NutritionRepository(utc_now).list_by_range(
                    db, start.isoformat(), end.isoformat(), planned=planned
                )

        def used_foods() -> set[str]:
            with ctx.database().reader() as db:
                return products.used_ids(db, NutritionRepository.product_usage(db))

        def used_among(ids: Iterable[str]) -> set[str]:
            with ctx.database().reader() as db:
                return products.used_among(db, ids)

        def marked_foods() -> list[dict[str, Any]]:
            with ctx.database().reader() as db:
                return products.marked(db)

        today = ctx.clock.now().date
        return MealPlanService(
            PlanReads(
                today=today,
                now=ctx.clock.now,
                weight_kg=partial(_current_weight_kg, ctx, calendar),
                energy_goal=lambda: ctx.athlete_profile.get().get("energy_goal"),
                workouts=calendar.workouts,
                training=lambda day: _macro_context(ctx, calendar, day.isoformat())[1],
                energy_view=plan_energy,
                entries=entries,
                drafts=partial(_draft_rows, ctx, utc_now),
                templates=lambda: meal_library_service().list_templates(),
                product=lambda *args: (
                    meal_library_service().product_catalog.calculate_product(*args)
                ),
                template=lambda template_id: meal_library_service().get_template(
                    template_id
                ),
                planned_targets=lambda: KeyValueService(
                    ctx.database, ctx.key_values
                ).get(PLAN_TARGETS_KEY),
                race_days=partial(_race_days, ctx, calendar),
                profile=ctx.athlete_profile.get,
                food_hints=lambda ids: (
                    meal_library_service().product_catalog.group_hints(ids)
                ),
                used_foods=used_foods,
                used_among=used_among,
                marked=marked_foods,
                history=partial(_draft_history, ctx),
                food=lambda food_id, amount, unit: (
                    # A read tool: no fetch, no write (#4993).
                    meal_library_service().food_database.calculate(
                        [{"food_id": food_id, "amount": amount, "unit": unit}],
                        offline=True,
                    )
                ),
            )
        )

    def product_reprice() -> ProductRepriceService:
        return ProductRepriceService(
            ctx.database(),
            meal_library_service().component_calculator,
            utc_now,
            intervals_push().changed,
        )

    def refresh_product(product_id: str) -> dict[str, Any]:
        """A refresh, then its saturated fat into the past meals (#5093)."""
        result = meal_library_service().refresh_database_food(product_id)
        return {**result, **product_reprice().fill_saturated_fat(product_id)}

    product_refresh = ProductRefreshRunner(
        # Every product, not the first 1000 the list shows.
        lambda: meal_library_service().product_catalog.list_all_products(
            limit=None, counted=False
        ),
        refresh_product,
        lambda: ctx.maintenance,
        utc_now,
        source_timeouts=lambda: off.consecutive_timeouts,
    )

    return NutritionServices(
        # Runtime-only provider tokens for the log redactor.
        secret_values=food_database.yazio_secret_values,
        food_mirror=lambda: mirror,
        meal_library_service=meal_library_service,
        product_catalog_service=lambda: meal_library_service().product_catalog,
        product_cleanup=lambda: ProductCleanupService(
            ctx.database(), lambda: ctx.clock.now().date(), utc_now
        ),
        product_reprice=product_reprice,
        diary_service=diary_service,
        intervals_push=intervals_push,
        energy_basis=lambda db: (
            energy_basis(db, energy_sources(), ctx.clock.now().date())
            # Rounded values of the source that prices the diary goal (#4542).
            | {
                "energy_goal_check": read_energy_goal_check(
                    db, energy_sources(), ctx.clock.now().date()
                )
            }
        ),
        garmin_day_steps=lambda db: garmin_day_steps(
            db, energy_sources(), ctx.clock.now().date()
        ),
        energy_view=energy_view,
        availability_weeks=weekly_availability,
        macro_context=partial(_macro_context, ctx, calendar),
        product_refresh=product_refresh,
        frequent_meals=frequent_meals,
        session_fuelling=session_fuelling,
        proven_meals=proven_meals,
        water_days=_water_days(calendar),
        meal_plan=meal_plan,
        shopping_list=shopping_list,
        week_templates=week_templates,
        race_plan=lambda: RaceFuellingPlanService(
            ctx.database(), utc_now, lambda: ctx.clock.now().date()
        ),
        race_week=race_week,
        session_tolerance=lambda: SessionToleranceService(ctx.database(), utc_now),
        pot_cook=lambda: PotCookService(
            ctx.database(),
            utc_now,
            lambda: ctx.clock.now().date(),
            lambda db, template_id: meal_library_service().get_template_in_transaction(
                db, template_id
            ),
        ),
        pot_remainders=pot_remainders,
        day_marks=lambda: DiaryDayMarkService(
            ctx.database(),
            utc_now,
            lambda: ctx.clock.now().date(),
            NutritionRepository.count_on,
        ),
    )
