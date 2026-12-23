"""Authenticated GET routes for athlete-facing read projections."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.athlete.profile import ProfileService
from backend.http_api.route_table import Access, Route, RouteRequest

SKINFOLDS_PATH = "/api/body/skinfolds"


class AthleteGetRoutes:
    """Dispatch authenticated athlete reads through their state owners."""

    def __init__(
        self,
        profile_service: Callable[[], ProfileService],
        skinfold_service: Callable[[], Any] | None = None,
        energy_view: Callable[..., dict[str, Any]] | None = None,
        body_history: Callable[[int | None], dict[str, Any]] | None = None,
    ) -> None:
        self._body_history = body_history
        self._skinfold_service = skinfold_service
        self._energy_view = energy_view
        self._profile_service = profile_service

    def routes(self) -> list[Route]:
        routes = [Route("GET", "/api/profile", Access.SESSION, self._profile)]
        if self._skinfold_service is not None:
            routes.append(Route("GET", SKINFOLDS_PATH, Access.SESSION, self._skinfolds))
        if self._body_history is not None:
            routes.append(
                Route(
                    "GET",
                    "/api/body/history",
                    Access.SESSION,
                    self._body_history_read,
                    heavy=True,
                )
            )
        if self._energy_view is not None:
            routes.append(
                Route(
                    "GET",
                    "/api/body/energy",
                    Access.SESSION,
                    self._energy,
                    heavy=True,
                )
            )
        return routes

    def _profile(self, handler: Any, _request: RouteRequest) -> None:
        """The athlete's profile.

        Request: no query, no body.

        Response: 200 with `profile` (every profile field as a string).

        Errors: none beyond the common ones.
        """
        handler.send_json(200, {"profile": self._profile_service().get()})

    def _skinfolds(self, handler: Any, _request: RouteRequest) -> None:
        """The athlete's 3-site skinfold measurements, newest first.

        Request: no query, no body.

        Response: 200 with `measurements` (at most 20, each with `date`, `sex`
        `male` or `female` as the sites tell, `folds_mm` as `{site, label, mm,
        readings}` in protocol order, `mm` the median of the site's `readings`, and
        `body_fat_pct` by Jackson-Pollock and Siri, null without a birth year in
        the profile; `age_outside_fit` true when the age lies outside the
        equation's fitted range), `birth_year_known`, `sites` (the sites per sex)
        and `repeatability` (#3556: `repeat_sites` with two or more readings,
        `needed_sites` and `sd_pct`, one measurement's body fat SD in percentage
        points, null until enough sites have repeats).

        Errors: none beyond the common ones.
        """
        if self._skinfold_service is not None:
            handler.send_json(200, self._skinfold_service().read())

    def _body_history_read(self, handler: Any, request: RouteRequest) -> None:
        """The weight and body fat history of the Körper tab (#4866).

        Request: optional query `days` (`91`, `182` or `365`); no body.

        Response: 200 with `version`, `default_window`, `preferred_providers`
        (`weight_kg`, `body_fat_pct`), `composition` (Garmin's newest value of
        each body-composition kind with `value`, `unit`, `date` and `source`)
        and `windows`: without `days` (or with 91) `28d` and `91d`, else the
        one window `182d` or `365d`; each with `start`, `end`, `days` and
        `metrics` `weight_kg` and `body_fat_pct`, one series each with
        `source`, `source_provider` (null for the athlete's own entries),
        `unit`, `edge_means`, `weekly` and `points` per day (`date`, `value`
        null on a day without one, else with `observed_at`, `synced_at` and
        `source_label`).

        Errors: 400 "Der Zeitraum ist ungültig.".
        """
        if self._body_history is None:
            return
        values = request.query.get("days") or []
        try:
            days = int(values[0]) if values else None
        except ValueError:
            days = -1
        handler.send_json(200, self._body_history(days))

    def _energy(self, handler: Any, request: RouteRequest) -> None:
        """Resting and daily expenditure per source for one diary day.

        Request: optional query `date` (ISO day, tomorrow or earlier; default
        yesterday); no body. Today's read carries `tomorrow` (#4591): `day`,
        `expected_total_kcal` (as below, for tomorrow's planned units, with the
        usual steps and digestion and nothing counted so far) and `carbs_g` (the
        day's carbohydrate range, `[low, high]`; null without a weight). With
        tomorrow as `date` only that part answers, with `day_partial` true, from
        today's read.

        Response: 200 with `end` (yesterday, where the windows end), `day` (the
        day the source rows show) and `day_partial` (true for today, whose values
        are still partial; today `device` takes the newest full day's resting
        kcal of the 7 days before as `resting_kcal`, named by `resting_from`, or
        has none with `resting_missing` `no_recent_resting`), `expected_total_kcal`
        (today only, else null: the outlined source's total with the latest
        window's mean steps and digestion and the sport so far plus today's
        planned units not yet done, costed from their planned duration (strength
        without one: the 28 days' mean strength duration, #5128); a done
        session takes the unit of its sport nearest its duration, #5110; null while a part is
        unknown),
        `energy_availability` (the 7-day mean of the intake less the sessions'
        net exercise energy per kg fat-free mass, `kcal_per_kg_ffm` over `days`
        complete days, `below` the floor of 30; null under 5 days or without a
        fat-free mass), `loss_rate` (the 28-day weight line's fall in
        `pct_per_week` of body mass, `fast` above 1; null when it is not
        falling), `windows` (the 12
        weekly 4-week window ends,
        oldest first), `rows` (`katch_mcardle`, `cunningham`, `device` (the
        wearable's estimate) and `own`, each with `resting_kcal`, `total_kcal`
        and their nominal 95 % `*_band_kcal`; the first three show `day`: its
        resting rate, its everyday and sport (0 without a session) and its
        digestion (null without logged meals, then no total; today a part whose
        input has not arrived counts 0 so far and is named in `pending_parts`,
        an unknown part stays null, #3494); `own` stays on its
        latest 28-day window, named by `window_days`; the first three also with
        `errors_kcal` per window and `mean_error_kcal` over the shared windows
        (`window_basis` lists each window oldest first: `end`, `days`,
        `complete_days`, `flagged_days`, `weighins`, `adaptive_tdee_kcal` with
        its band or `insufficient`, `stable`, the stores' `deficit_kcal` with
        its band, and per source `total_kcal` and the signed `error_kcal`,
        whose absolute values `errors_kcal` holds, #4558), and `split` (`resting_kcal`, `neat_kcal`, `sport_kcal`, `tef_kcal`, and
        `shared` with `neat`, `sport`, `tef` true for each part every row
        computes alike; null until
        known); null without a basis; `own` also has `resting_implausible`, true
        when its residual band lies entirely below the resting reference band,
        with its resting value and band then null; where its residual exceeds
        the resting reference, its `resting_kcal` and band are the reference's
        and `split` adds `resting_source` (`katch_mcardle` or `device`),
        `unmeasured_kcal` and `unmeasured_band_kcal`, #3550), `best` (the source whose lead over the next
        exceeds the adaptive TDEE's mean band over at least 4 shared windows,
        else null), `outlined` (`best`, else the source with the lowest
        `mean_error_kcal`: the one source the diary outlines, `goal` prices and
        Verlauf names for every period, #3613), `fit` (`shared_windows`, `windows`, `min_windows`,
        `reference_band_kcal`), `fit_scale` (Verlauf's periods `28d`, `91d`,
        `182d` and `365d`, #3704: `days`, `own_days`, `span_start`, `span_end`, `own_kcal`,
        `own_band_kcal`, `sources`, `weeks`, `weeks_with_data`, `deficit`, the
        deficit card of that period with the fields below, null when its weigh-ins
        do not suffice, `goal_aim_kcal`, the kcal per day the period's balance is
        compared with, even without a deficit card: with the goal `lose` the
        effective mean of today's week for `28d`, else the set `goal_kcal`, null
        without a goal, and `goal_days`, for `28d` with the goal `lose` the
        effective deficit of each day of today's week by date, else null; #4580),
        `strength` (the day's strength sessions with `rpe`, local first, the
        `met` it set and `kcal`, #3530), `day_sports` (the day's sessions by start
        with `sport`, its German `label`, `start` as `HH:MM` or null, `duration_min`,
        net `kcal` or null and the `method` that priced it; with every session priced
        their kcal add up to the Sport value, #4946), `flagged` (meals marked as estimated: `days` in
        the latest window, `unflagged` from the latest window without any
        flagged day or null, `corrected` with the learned per-entry correction
        or null, `bias_pct` and `bias_band_pct` or null), `basis` (`days`, `complete_days`,
        `flagged_days`, `weighins`, `insufficient` (`intake_days`, `weighins`,
        `weight_span`, `logged_span` when the logged days span too little,
        #3667, or null), `windows_with_estimate`,
        `rmr_source`, and `neat` with `days`, `steps_per_day`,
        `session_steps_per_day`, `floors_per_day`, `step_length_m` and
        `step_length_source` (`walks` or `height`) of the shown day, whose steps,
        floors and sessions price the source rows' NEAT, or null without steps;
        the windows take each day's own NEAT, #3395, #3618), `body` (the formula
        rows' body fat: `source`
        `skinfold`, `device` or `profile` in this order, its `label`, `date` (null
        for the profile), `body_fat_pct` and `lean_mass_kg`, or null; a skinfold or
        device value counts from 90 days before up to a day after `end`) and
        `skinfold_missing` (why the formula rows are empty: `no_skinfold`,
        `skinfold_too_old`, `no_birth_year`, `no_weight` or `invalid`; null with a
        body), and `goal` (#3547; null without the profile's `energy_goal`):
        `goal`, `goal_kcal` (as set, 0 for `hold`), `effective_kcal` (the day's own
        deficit: with the goal `lose` the week's schedule, else `goal_kcal`),
        `reason` (`kind` `key_session_tomorrow` with its `unit` `name` and
        `sport`, `competition` with `in_days`, `balance`, `availability` or
        `none`), `week` (the Monday-based week of `day`, null unless the goal is
        `lose`: `days` with `date`, `deficit_kcal`, `protected`, `reason` and
        `below_30` (the deficit puts that day under 30 kcal per kg fat-free mass
        of energy availability; null without a fat-free mass);
        `capped`, true when a day's cap, 1.5 times `goal_kcal` or the energy
        availability floor, held its deficit down so the week's deficit shrank;
        `mean_kcal`, the effective mean; #4580), `source` (`outlined`; null without its
        total), `basis` (#5109: `expected` today, `so_far` today without an
        `expected_total_kcal`, else `day`), `total_kcal` (with `expected` the
        `expected_total_kcal`, else that row's `total_kcal` of `day`), `target_kcal`
        (the total minus the day's deficit or plus the surplus), `eaten_kcal` (the
        day's logged kcal) and `remaining_kcal` (target minus eaten, negative
        above it; null without a total), and `deficit` (#3548; the latest
        window's energy per day from the body stores, null when its weigh-ins
        do not suffice; logged meals are not needed, #3603): `days`, `deficit_kcal` (negative for a surplus) with its 95 %
        `band_kcal`, `method` (`measured` when measurements weigh in the fat
        share, else `prior`), `fat_share` (`share_pct`, `prior_pct` and
        `measured_pct`, the measurements' weight, #3555), `span_days`,
        `weight_start_kg`, `weight_end_kg` (the means of the weigh-ins in the
        first and last 7 days, 14 for 3 and 6 months, with `edge_weighins`
        their counts; the line's ends, and `edge_weighins` null, where the
        edges do not come apart; #3739),
        `weight_change_kg` (their change, which the fat change is a share of,
        #3618), `kcal_per_kg` (per kg of weight change at the blended share,
        #3618), `fat_pct_start` (the first
        measurement used, else null), `fat_pct_end` (the last one, else the
        latest skinfold or null), `fat_date_start` and `fat_date_end` (their
        days; only readings of the period are compared, so a first reading
        before the period gives null `fat_pct_start` and `fat_date_start`, and
        `fat_last_only` is true when the last one lies before it too, #4037),
        `weight_last_kg` (the window's last weigh-in), `weight_date_start` and
        `weight_date_end` (the edges' mean days, else the first and last
        weigh-in, #3704, #3739), `fat_change_kg`, `fat_share_pct` (of the
        weight change, null below 0.05 kg), `stored_kcal` (over the span),
        `uncertainty` (`fat_share`, `weight_scatter`, or `unstable` when
        overlapping windows contradict each other, #3614), `total_kcal` (the window's
        expenditure, null without enough logged meals) with
        `expenditure_missing` (then its reason, such as `intake_days`, else
        null), `device_total_kcal` and `goal` (`goal`, `goal_kcal`, `effective_kcal`
        (the aim: with the goal `lose` the effective mean of today's week for the
        28 days, whichever day is shown, the set `goal_kcal` for longer periods
        and for other goals; #4580) and
        `status` `in` within 150 kcal per day of the aim either way, else
        `under` or `over`, and `distance` `near` (within 150), `mid` (within
        350) or `far` (#3606); null without a goal), `projection` (#4593; the
        28-day weight line run to the next A competition: `kg` with `band_kg`,
        its 95 % band, `date` and `competition`; only for 4 weeks with an energy
        goal, null without an A competition within 84 days or enough data),
        `estimated_intake` (#3604;
        null with enough logged days or without a store): `kcal` with its 95 %
        `band_kcal` (the calibrated Katch-McArdle expenditure less the stored
        energy, both null when `missing` names why: `calibration`,
        `calibration_age` (over 63 days), `weight_change` (over 4 %),
        `activity_change` (over 30 %), `body` or `activity`), and the last
        calibrating window's `calibration_end` with `calibration_age_days`, and `wellness` (#3530; where Garmin's summary of `day` stands,
        null when it is finished or names no end): `as_of` (`HH:MM`, its wellness
        end) and `behind` (true when a session of the day ends after it, so the
        summary's steps and active kcal leave it out; today every row's everyday
        is then the summary's so far without the sessions that start after its end,
        #4457; while it ends inside one, the formula rows' everyday leaves that
        session's share up to its end and Garmin's stays pending, #5153), and
        `day_steps` (#5160; the day's `steps` and `floors` from its Garmin
        summary, sessions included, each only when reported, null with neither).
        `fit_scale` holds `28d` and
        `91d`; `period=182d` or `period=365d` adds that period (6 or 12 months)
        with its own read, which no other request pays for (#3711).

        Errors: 400 "Das Datum fehlt oder ist ungültig."; 400 "Der Tag liegt in
        der Zukunft.".
        """
        if self._energy_view is not None:
            days = request.query.get("date") or []
            periods = request.query.get("period") or []
            handler.send_json(
                200,
                self._energy_view(
                    days[0] if days else None, periods[0] if periods else None
                ),
            )
