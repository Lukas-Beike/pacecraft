# session-fuelling Specification

## Purpose
Recommend drinking and carbohydrates for long planned run and ride units from
the athlete's own stored sweat losses, the forecast and the shared fuelling
rules, with the basis visible and local data only.

## Requirements

### Requirement: SF1 Personal sweat rate
The sweat rate SHALL be the median of Garmin's sweat-loss estimate per elapsed hour of the stored sessions of the last 365 days with the same sport and setting (indoor or outdoor). Outdoors, only sessions whose stored activity-weather temperature lies within 5 °C of the forecast day mean SHALL count when at least 3 exist; otherwise all count and the basis says so.

#### Scenario: Similar sessions
- **WHEN** six outdoor rides lie within 5 °C of the forecast and others are hotter
- **THEN** the median of those six is the sweat rate, labelled with their count and temperature range.

#### Scenario: Too few similar sessions or indoors
- **WHEN** fewer than 3 sessions match the forecast, there is no forecast, or the unit is indoors
- **THEN** all sessions of the sport and setting count, without a temperature band.

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/nutrition/fuelling.py:sweat_rate`
- `backend/nutrition/session_fuelling.py:sweat_samples`
- `backend/weather/activity_weather_store.py:session_temperatures`
- `tests/test_activity_weather.py::StageTests::test_start_position_is_fetched_rounded_and_stored`
- `tests/test_nutrition_fuelling.py` (sweat rate)
- `tests/test_nutrition_session_fuelling.py` (samples and settings)

### Requirement: SF2 Drinking and carbohydrates per long unit
For a planned run or ride of at least 60 minutes the recommendation SHALL be the expected loss minus 2 % of body weight per hour and in total, never above the sweat rate, with 0.5–0.7 g sodium per litre from 2 h (Sawka et al. 2007; McDermott et al. 2017); without own data the starting range 0.4–0.8 L/h; carbohydrates by the race-plan steps. Reading it SHALL fetch and store nothing.

#### Scenario: Long ride with weight
- **WHEN** a 2:45 h ride is planned, the sweat rate is 0.9 L/h and the weight 70 kg
- **THEN** the card shows 0.39 L per hour, 1.07 L in total with the sodium range, and 60–120 g/h with the 90 g/h flag.

#### Scenario: Missing inputs
- **WHEN** no weight is resolved, or no session has a sweat loss
- **THEN** only the upper bound "bis" the sweat rate, or the starting range labelled "Startwert ohne eigene Daten", is shown; another sport or under 60 min shows no block.

#### Scenario: Loss within 2 % of body weight
- **WHEN** a 80 min run at a sweat rate of 1 L/h loses 1.3 L and 2 % of the weight is more
- **THEN** the card shows "Pro Stunde: nicht nötig" and "Verlust: 1,33 l · unter 2 % des Gewichts" instead of "0 l"; the rule decides this on the two-decimal total the card shows, so 0.04 L still shows its amounts and 0.004 L reads as "nicht nötig"; an hourly share that rounds to nothing is left out (#3012).

#### Scenario: Card block
- **WHEN** the athlete opens a planned run or ride of at least an hour, today or later
- **THEN** a "Verpflegung" block below the steps shows drinking and carbohydrates with their basis as badges; a failed read offers "Erneut laden".

#### Scenario: One read after the view's own reads
- **WHEN** the same unit is rendered more than once in a session, such as the wide calendar opening it on the Coach view at start
- **THEN** its fuelling is read once per calendar data; a read started while the view still loads goes out only after the view's own reads have finished, and one replaced by a newer render or another session is dropped unsent (#2991).

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/http_api/nutrition.py:NutritionGetRoutes._fuelling`
- `backend/nutrition/fuelling.py:drinking`
- `backend/nutrition/session_fuelling.py:read_session_fuelling`
- `e2e/calendar-detail-pane.spec.js` (long planned unit)
- `e2e/coach-layout.spec.js` (desktop Coach view reads the fuelling once, after its own reads)
- `public/plan-views.js:plannedFuellingBlock`
- `public/plan-views.js:plannedFuellingRead`
- `tests/competition-overview.test.cjs` (long planned units; one read per query after the view's reads)
- `tests/test_activity_detail_contract.py` (summary sweat loss)
- `tests/test_nutrition_api_and_sync.py` (session fuelling route)
- `tests/test_nutrition_session_fuelling.py` (read and invalid queries)

### Requirement: SF3 Intake around a session counts by its time
The intake report of a performed session SHALL count every logged entry with a known time by that time, whatever its meal type: before from four hours ahead of the start (edge included) up to the start, during from the start to the end (both included), after up to two hours past the end. An entry inside another session's window SHALL belong to that session; an entry without a known time SHALL count in none. A session-slot entry attached to the session SHALL keep counting as before or during.

#### Scenario: A snack before a run
- **WHEN** a snack is logged at 11:50 and the run starts at 12:31
- **THEN** the report's `before` lists it with `minutes_before` 41; a lunch logged 19 minutes after the run's end is in `after`.

#### Scenario: Two sessions on one day
- **WHEN** a ride ends at 12:25 and a run starts at 17:30
- **THEN** an entry at 11:00 counts during the ride only, one at 14:00 is listed after the ride and before the run, marked `shared` in both.

#### Scenario: Performed session card
- **WHEN** the athlete opens the calendar card of a performed run or ride of at least an hour
- **THEN** its "Verpflegung" block reads the advice and the intake of this session from `/api/nutrition/session-fuelling`, the same facts the Coach reads, and shows the recommended and the drunk litres per hour, the recommended and the eaten grams per hour, and the logged entries behind them (`items`, before, during, after), each with its grams and volume; an unknown value reads "–", never 0 (#4607).

Evidence: the surviving tests of the code this requirement names (the Coach dialogue tests went with the turn, #4404).
- `backend/nutrition/session_fuelling.py:timed_intake`
- `backend/nutrition/session_fuelling.py:session_intake`
- `e2e/calendar-detail-pane.spec.js` (performed long ride)
- `public/plan-views.js:performedFuellingBlock`
- `tests/competition-overview.test.cjs` (performed long session)
- `tests/test_nutrition_api_and_sync.py` (intake of a past session)
- `tests/test_nutrition_session_fuelling.py::SessionIntakeTests::test_the_report_lists_the_entries_behind_its_sums`
- `tests/test_nutrition_session_fuelling.py::SessionIntakeTests::test_a_snack_before_a_run_is_intake_before_it`
- `tests/test_nutrition_session_fuelling.py::SessionIntakeTests::test_every_window_edge_belongs_to_exactly_one_side`
- `tests/test_nutrition_session_fuelling.py::SessionIntakeTests::test_two_sessions_on_one_day_each_take_the_entries_around_them`
