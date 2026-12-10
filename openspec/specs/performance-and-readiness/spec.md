# performance-and-readiness Specification

## Purpose

Describe the deterministic local energy model and the body projections it needs: session cost from the Garmin activity list, planned sessions and race days from the read-only Intervals.icu calendar, the key-session and hard-day rules, body history and the versioned method cards (M11 to M13). Provider values and derived values retain their evidence limits; these requirements do not claim medical or physiological validation. Load, readiness, recovery baselines, thresholds and training reports left with the training features (#4866). Intervals.icu is never written; scenarios that name stored Intervals.icu data describe rows of a database restored from a release before 2.0.0, which are not read.

## Requirements

### Requirement: Session cost comes from the Garmin activity list
The system SHALL price each completed session from the `garmin_activities` rows alone (athlete decision F1, 2026-12-09, #4866): a ride from average power times duration (work-based), a run or walk from pace and the activity's total elevation gain as one coarse grade over the whole distance, a strength session from the watch RPE (`workout_rpe`, 1 to 10). Garmin's activity calories SHALL NOT feed any term, and a ride recorded only on Wahoo is not counted.

#### Scenario: Ride
- **WHEN** a ride row has average power and a duration
- **THEN** its work is average power times duration, its gross cost the work over a gross efficiency of 0.20, and its net cost that minus the resting rate over the duration

#### Scenario: Run on a hilly route
- **WHEN** a run row has a distance and a total ascent
- **THEN** the grade is ascent divided by distance, clamped to plus or minus 0.45, and the cost is mass times distance times the Minetti cost at that grade; a foot session without a distance is unknown

#### Scenario: Strength
- **WHEN** a strength row has a watch RPE
- **THEN** its MET follows that RPE and it is priced over its elapsed time

#### Scenario: No fallback
- **WHEN** a session has none of the needed inputs
- **THEN** its cost is unknown with its reason; Garmin's activity kcal is neither a fallback nor a term

Evidence: `backend/nutrition/energy_inputs.py`, `backend/performance/activity_energy.py`; `tests/test_energy_inputs.py:EnergyInputsReaderTests.test_the_garmin_list_prices_a_ride_a_hilly_run_and_strength`, `tests/test_energy_inputs.py:EnergyInputsReaderTests.test_run_grade_is_its_total_ascent_over_its_distance`, `tests/test_energy_inputs.py:EnergyInputsReaderTests.test_a_strength_sessions_watch_rpe_sets_its_met`, `tests/test_energy_inputs.py:EnergyInputsReaderTests.test_a_strength_session_is_priced_over_its_elapsed_time`.

### Requirement: Planned sessions and race days come from a read-only Intervals.icu calendar
The system SHALL read the athlete's Intervals.icu calendar from today to today plus 8 days with GET requests only (athlete decision F2), map workouts to planned units and RACE A, B and C entries to competition days, leave every other event out, keep only the event name as plain text, and treat all event text as untrusted data.

#### Scenario: Window and mapping
- **WHEN** the calendar is read
- **THEN** only the events of the local days today to today plus 8 count; a WORKOUT becomes a planned unit with sport, duration and intensity, a RACE_A, RACE_B or RACE_C a competition day with its priority, and notes and descriptions are dropped

#### Scenario: Copy, refresh and failure
- **WHEN** a request needs the window
- **THEN** it reads the stored copy only; a read starts one background refresh under the maintenance gate when the last attempt is 15 minutes old or older than the last Garmin refresh; a failed refresh keeps the last good copy marked stale, and a first failure stores an empty stale window

#### Scenario: Not configured
- **WHEN** no Intervals.icu API key and athlete id are saved
- **THEN** the window is empty and nothing is read

Evidence: `backend/nutrition/training_calendar.py:IntervalsCalendar`, `backend/providers/intervals_calendar.py:map_events`; `tests/test_training_calendar.py:EventMappingTests.test_workouts_and_races_are_kept_and_notes_left_out`, `tests/test_training_calendar.py:EventMappingTests.test_only_the_window_counts_and_text_is_plain_data`, `tests/test_training_calendar.py:IntervalsCalendarTests.test_the_first_read_answers_empty_and_fills_the_kept_window`, `tests/test_training_calendar.py:IntervalsCalendarTests.test_the_copy_is_read_again_after_15_minutes_or_a_garmin_refresh`, `tests/test_training_calendar.py:IntervalsCalendarTests.test_a_failed_read_keeps_the_last_good_copy_as_stale`, `tests/test_training_calendar.py:IntervalsCalendarTests.test_without_intervals_the_window_is_empty_and_nothing_is_read`.

### Requirement: Key sessions and hard days follow fixed rules
The system SHALL treat a run of at least 90 minutes, planned or done, as a long run (athlete decisions F2, F4); a planned workout of at least 85 % intensity or a long run as a key session; and a day as hard when it holds a key session, a completed activity with at least 10 minutes in heart-rate zones 4 and 5, or a long run. The system SHALL NOT plan a deficit for the day before a key session or a race.

#### Scenario: Key session
- **WHEN** a planned workout has an intensity of 85 % or more, or is a run of 90 minutes or more
- **THEN** it is a key session and the previous day takes no deficit, with the reason `key_session_tomorrow`

#### Scenario: Hard day
- **WHEN** a completed activity has 600 seconds or more in zones 4 and 5, or is a run of 90 minutes or more
- **THEN** the day is hard for the macro ranges; a day uses its completed activities and its planned workouts of a sport no completed activity has

#### Scenario: Race day
- **WHEN** a competition day of the calendar window follows within two days
- **THEN** the days before it take no deficit, with the reason `competition`

Evidence: `backend/nutrition/training_calendar.py:is_key_workout`, `backend/nutrition/training_calendar.py:is_hard_activity`, `backend/nutrition/training_calendar.py:training_day`; `tests/test_training_calendar.py:RuleTests.test_a_key_session_is_hard_or_a_long_run`, `tests/test_training_calendar.py:RuleTests.test_a_hard_activity_has_ten_minutes_in_zones_4_and_5_or_is_a_long_run`, `tests/test_training_calendar.py:RuleTests.test_a_training_day_is_done_and_planned_of_other_sports`, `tests/test_training_calendar.py:RuleTests.test_the_day_before_a_key_session_and_a_race_take_no_deficit`.

### Requirement: Body history and daily health
The system SHALL retain dated weight and body-fat histories and daily energy and count measurements with valid units, source freshness and gaps. Supported daily energy SHALL distinguish total and active components. Provider projections SHALL keep unsupported optional values unknown instead of assuming zero or inventing a derived measurement.

#### Scenario: Same-day body measurements
- **WHEN** multiple valid provider weigh-ins occur on a day
- **THEN** supported timestamp ordering selects the daily measurement while weight and body-fat unit handling remains independent.

#### Scenario: Body history reads canonical inputs only
- **WHEN** the body history is composed for the Körper view or the state bootstrap
- **THEN** Garmin weight and body fat come from the canonical Garmin observations; Garmin values present only in the stored view are not shown.

#### Scenario: Body history windows and series
- **WHEN** `body` is composed
- **THEN** it has `version` 1, `default_window` `91d` and the windows `28d` and `91d`, each with `weight_kg` and `body_fat_pct` as lists of series; a series has daily `points` and `weekly` rows over fixed 7-day buckets from the window start (the bucket's latest value to two decimals, `count`, `dates`); per day the last Garmin reading inside its bounds counts, a timed reading after an untimed one (a time without a zone is read as UTC), weight within 30 to 300 kg and body fat within 2 to 70 % to two decimals, and a future day never counts.

#### Scenario: Daily-total averages end yesterday
- **WHEN** `steps_7d`, `floors_7d` and `calories_7d` are composed
- **THEN** they average the seven days ending yesterday and today's running total is not part of them; steps and floors are whole numbers and energy has two decimals.

Evidence: `backend/performance/body.py:body_history`, `backend/performance/canonical_body.py:read_body_inputs`, `backend/performance/daily_health.py:read_daily_health_by_date`.

### Requirement: Körper owns the current weight and body fat
The system SHALL take the current weight and body fat only from the body records (Körper's entries and skinfolds, and the providers' measurements), never from a value stored in the athlete profile (athlete decision, #3640). The profile's stored values and their change history stay data: their history counts as dated weigh-ins and skinfold readings (#3557). Every calculation SHALL use the energy view's rules for both.

#### Scenario: Only the profile holds a value
- **WHEN** the profile still stores a weight or body fat and no body record exists
- **THEN** the current value is missing with its existing reason; the profile value is neither the value nor an alternative.

#### Scenario: A body record exists
- **WHEN** Körper or a provider holds a weight or body fat
- **THEN** that record is the current value under its source rule, whatever the profile stores.

#### Scenario: A calculation reads the current weight and body fat
- **WHEN** the reference ranges or the energy model read them
- **THEN** the weight is the weigh-in line of the read day under the weigh-in source rule, labelled "aktuell", and the body fat is the newest skinfold, else an entered value, else a device's, each within 90 days, with its source label and day.

#### Scenario: Only Wahoo's stored profile weight exists
- **WHEN** the only weight is Wahoo's stored profile weight
- **THEN** the current weight is missing; Wahoo's stored weight never counts as a weigh-in (#3557).

#### Scenario: The body view shows Garmin's scale values
- **WHEN** Garmin's weigh-ins of the last 91 days carry body water, bone or muscle mass, visceral fat, metabolic age, physique rating or BMI
- **THEN** the body history's `composition` and the context's `body_composition` give each kind's newest Garmin value with its unit, day and source, and Körperwerte shows one read-only row per value after the fat-free mass; a kind without a value has no entry and no row, and none of these values is written to Garmin or Wahoo (#4799).

Evidence: `backend/athlete/body_records.py:read_current_body`, `backend/athlete/body_records.py:body_fat_on`, `backend/performance/body.py:body_composition`; `tests/test_body_records.py::CurrentBodyTests`, `tests/test_energy_inputs.py::BodyFatFallbackTests`.

### Requirement: Versioned method evidence cards
Every local energy or body-composition method with a physiological interpretation SHALL have a versioned evidence card in `docs/performance-methods/`. Each card SHALL record construct, formula, sources, population, protocol, exclusion and stop rules, deviations, classification, claim list and review state. Every numeric rule SHALL be tagged `source` or `product assumption` with a rationale. No numeric evidence confidence SHALL be invented.

#### Scenario: Card is incomplete
- **WHEN** a card lacks a required section, has a numeric rule without a valid tag or rationale, or cites an evidence ID missing from the register
- **THEN** the repository card check fails.

#### Scenario: Registered methods
- **WHEN** the offered methods are listed
- **THEN** they are `activity-energy` v9 (M11, own activity energy net of resting metabolism, model estimate), `adaptive-expenditure` v26 (M12, adaptive daily expenditure from intake and the weight trend, model estimate) and `body-composition-resting` v5 (M13, skinfold body fat and resting energy from lean mass, model estimate), each with review blocked until the athlete records a release; the training methods M1 to M10 and M14 to M16 left with the training features.

Evidence: `docs/performance-methods/README.md`, the cards M11 to M13; `tests/test_performance_method_cards.py`.
